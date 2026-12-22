// 验证会话草稿按身份隔离、持久化和清除，检查迟到的提交不会覆盖新输入。
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { test } from 'node:test'
import { ref, effectScope } from 'vue'
import ts from 'typescript'

// 将测试模块源码编码为可导入地址。
const url = source => `data:text/javascript;base64,${Buffer.from(source).toString('base64')}`
// 将 TypeScript 源码转换为测试运行所需的 ES 模块。
const compile = source => ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ES2022, target: ts.ScriptTarget.ES2022 } }).outputText
const librarySource = compile(await readFile(new URL('../src/lib/conversationDrafts.ts', import.meta.url), 'utf8'))
const composableSource = compile(await readFile(new URL('../src/composables/useConversationDraft.ts', import.meta.url), 'utf8'))
const file = { id: 'file', name: '资料.pdf', size_bytes: 1234, status: 'ready' }
// 用内存映射实现本次测试独立的会话存储。
function storage(t) {
  const rows = new Map()
  // 按当前存储顺序读取指定位置的键。
  globalThis.sessionStorage = { /* 报告当前模拟存储中的条目数。 */ get length() { return rows.size }, key: i => [...rows.keys()][i] ?? null,
    // 读取指定键，缺失时与浏览器存储一样返回空值。
    getItem: key => rows.get(key) ?? null, /* 在模拟会话存储中保存草稿内容。 */ setItem: (key, value) => rows.set(key, value), /* 移除当前键关联的草稿。 */ removeItem: key => rows.delete(key) }
  // 测试结束后删除模拟的浏览器存储。
  t.after(() => { delete globalThis.sessionStorage })
  return rows
}
// 用独立模块地址重新载入草稿库，以验证跨模块恢复。
async function library() { const id = url(librarySource + `\n// ${crypto.randomUUID()}`); return { id, lib: await import(id) } }

test('飞书 CLI 来源只保存临时引用和技能显示名，不保存命令或授权信息', async t => {
  storage(t)
  const { lib } = await library()
  const key = lib.draftKey('org', 'member', 'chat')
  const source = { id: 'preview', service: '飞书', expires: '2099-02-01', cliSkill: '飞书日历' }
  lib.writeConversationDraft(key, { text: '任务', attachments: [], source: { ...source, argv: ['test'], account_label: '成员' } })
  assert.deepEqual((await library()).lib.readConversationDraft(key).source, source)
})

// 验证草稿按组织、成员与会话隔离，重载后可恢复。
test('drafts isolate organization, member and conversation, and survive a fresh module load', async t => {
  storage(t)
  const { lib } = await library()
  const key = lib.draftKey('org', 'member', 'chat')
  lib.writeConversationDraft(key, { text: '长需求', attachments: [file] })
  assert.deepEqual(lib.readConversationDraft(lib.draftKey('other', 'member', 'chat')), { text: '', attachments: [] })
  assert.deepEqual(lib.readConversationDraft(lib.draftKey('org', 'other', 'chat')), { text: '', attachments: [] })
  assert.deepEqual(lib.readConversationDraft(lib.draftKey('org', 'member', 'other')), { text: '', attachments: [] })
  const restored = (await library()).lib.readConversationDraft(key)
  assert.deepEqual(restored, { text: '长需求', attachments: [file] })
  restored.attachments[0].name = 'changed'
  assert.equal(lib.readConversationDraft(key).attachments[0].name, file.name)
})

test('Feishu suggestions are scoped to a single draft or reply and cannot replace a read source', async t => {
  storage(t)
  const { lib } = await library()
  const key = lib.draftKey('org', 'member', 'chat')
  const draft = { text: '草稿', attachments: [], feishuWrite: { action: 'send_self', binding_id: 'first' } }
  lib.writeConversationDraft(key, draft)
  assert.deepEqual((await library()).lib.readConversationDraft(key), draft)
  for (const invalid of ['send_self', { action: 'send_other', binding_id: 'first' }, { action: 'send_self' },
    { action: 'send_self', binding_id: '' }]) {
    lib.writeConversationDraft(key, { ...draft, feishuWrite: invalid })
    assert.equal(lib.readConversationDraft(key).feishuWrite, undefined)
  }
  lib.writeConversationDraft(key, { ...draft, source: { id: 'one', service: '飞书', expires: 'later' } })
  assert.equal(lib.readConversationDraft(key).feishuWrite, undefined)
  const hint = { action: 'append_record', binding_id: 'first' }
  lib.rememberReplyWrite(key, 'one', { ...hint, content: '不应保留', target: '不应保留' })
  assert.deepEqual(lib.replyWrite(key, 'one'), hint)
  assert.deepEqual(JSON.parse(sessionStorage.getItem(key + ':reply:one')), hint)
  sessionStorage.setItem(key + ':reply:legacy', 'send_self')
  assert.equal(lib.replyWrite(key, 'legacy'), undefined)
  assert.equal(lib.replyWrite(key, 'two'), undefined)
  assert.equal(lib.replyWrite(lib.draftKey('org', 'other', 'chat'), 'one'), undefined)
  lib.clearConversationDrafts()
  assert.equal(lib.replyWrite(key, 'one'), undefined)
})

test('GitHub drafts preserve the single repository and approved actions but discard provider data', async t => {
  storage(t)
  const { lib } = await library()
  const key = lib.draftKey('org', 'member', 'chat')
  const connector = { service: 'github', binding_id: 'binding', resource_ids: ['42'], actions: ['list_open_prs', 'get_pr_summary'] }
  const source = { service: 'GitHub', repository: 'team/project', connector }
  const draft = { text: '查看 PR', attachments: [], source, workspace: { id: 'space', name: '团队' } }
  lib.writeConversationDraft(key, { ...draft, source: { ...source, connector: { ...connector, response: 'external text' } } })
  assert.deepEqual((await library()).lib.readConversationDraft(key), draft)
  assert.equal(lib.readConversationDraft(lib.draftKey('org', 'other', 'chat')).source, undefined)
  for (const change of [{ actions: ['push'] }, { resource_ids: ['1', '2'] }, { actions: [] }, { binding_id: '' }]) {
    lib.writeConversationDraft(key, { ...draft, source: { ...source, connector: { ...connector, ...change } } })
    assert.equal(lib.readConversationDraft(key).source, undefined)
  }
})

test('a workspace-only homepage draft and an explicitly referenced entry survive a reload', async t => {
  const rows = storage(t), { lib } = await library()
  const key = lib.draftKey('org', 'person', '')
  const workspace = { id: 'space', name: '风机复核' }
  lib.writeConversationDraft(key, { workspace, text: '', attachments: [] })
  assert.deepEqual((await library()).lib.readConversationDraft(key).workspace, workspace)
  const linked = { ...file, workspace_source_id: 'space', workspace_entry_id: 'entry', workspace_source_name: '风机复核' }
  lib.writeConversationDraft(key, { text: '复核', attachments: [linked] })
  assert.deepEqual((await library()).lib.readConversationDraft(key), { text: '复核', attachments: [linked] })
  rows.set('haigong:workspace-import:test', JSON.stringify({batch:'private-batch'}))
  lib.clearConversationDrafts()
  assert.equal(rows.size, 0)
})

test('code drafts restore table dimensions, pending file edits and uploaded IDs after a fresh module load', async t => {
  storage(t)
  const { lib } = await library()
  const key = lib.draftKey('org', 'member', 'chat')
  const draft = { text: '汇总后生成图表', attachments: [{ ...file, name: 'data.csv' }], capability: {
    label: '沙箱编程', selection: { kind: 'tool', key: 'sandbox_code' }, codeMode: 'requested',
    codeChecks: [{ name: 'summary.xlsx', rows: '0', columns: '2' }, { name: 'chart.p' }],
  } }
  lib.writeConversationDraft(key, draft)
  assert.deepEqual((await library()).lib.readConversationDraft(key), draft)
})

test('failed first-message drafts are discoverable after reload only in the matching membership', async t => {
  storage(t)
  const { lib } = await library()
  lib.writeConversationDraft(lib.draftKey('org', 'member', 'chat'), { text: '保留的输入\n第二行', attachments: [] })
  lib.setFirstSubmissionFailed('org', 'member', 'chat', true)
  const restored = (await library()).lib
  assert.deepEqual(restored.firstSubmissionDrafts('org', 'member'), [{ id: 'chat', label: '保留的输入' }])
  assert.deepEqual(restored.firstSubmissionDrafts('org', 'other'), [])
  restored.setFirstSubmissionFailed('org', 'member', 'chat', false)
  assert.deepEqual((await library()).lib.firstSubmissionDrafts('org', 'member'), [])
  assert.equal(restored.readConversationDraft(restored.draftKey('org', 'member', 'chat')).text, '保留的输入\n第二行')
})

test('20,000 Unicode code points survive storage and reload, and oversized stored drafts end at a whole character', async t => {
  const rows = storage(t), { lib } = await library()
  const key = lib.draftKey('org', 'member', 'chat')
  const text = '测' + '𠀀'.repeat(19_998) + '终'
  lib.writeConversationDraft(key, { text, attachments: [] })
  assert.equal(JSON.parse(rows.get(key)).text, text)
  const restored = (await library()).lib
  assert.equal(restored.readConversationDraft(key).text, text)
  rows.set(key, JSON.stringify({ text: '测'.repeat(19_999) + '𠀀超' }))
  assert.equal(restored.readConversationDraft(key).text, '测'.repeat(19_999) + '𠀀')
})

// 验证退出或撤权会清除内存和浏览器草稿，并拒绝旧编辑器写入。
test('logout/revocation clears browser and memory drafts and rejects writes from old editors', async t => {
  const rows = storage(t), { lib } = await library()
  const key = lib.draftKey('org', 'member', 'chat'), generation = lib.draftGeneration()
  rows.set('unrelated-setting', 'keep')
  lib.writeConversationDraft(key, { text: 'private', attachments: [file] }, generation)
  lib.clearConversationDrafts()
  lib.writeConversationDraft(key, { text: 'late callback', attachments: [file] }, generation)
  assert.deepEqual(lib.readConversationDraft(key), { text: '', attachments: [] })
  assert.equal(rows.get('unrelated-setting'), 'keep')
  assert.equal(rows.size, 1)
})

// 验证存储数据损坏或无法写入时仍可编辑和恢复草稿。
test('corrupt browser data and unavailable storage do not prevent editing or draft recovery', async t => {
  const rows = storage(t), { lib } = await library(), key = lib.draftKey('org', 'member', 'chat')
  rows.set(key, '{bad json')
  assert.equal(lib.readConversationDraft(key).text, '')
  rows.set(key, JSON.stringify({ text: 'valid', attachments: [{ id: 'bad' }, file] }))
  assert.deepEqual(lib.readConversationDraft(key).attachments, [file])
  // 模拟浏览器存储已满时的写入异常。
  globalThis.sessionStorage.setItem = () => { throw new Error('full') }
  lib.writeConversationDraft(key, { text: 'still editable', attachments: [file] })
  assert.equal(lib.readConversationDraft(key).text, 'still editable')
})

// 验证请求完成后只消费自己提交的草稿，保留在途编辑且不恢复已撤权数据。
test('expert request completion consumes only its own draft, preserving edits and revoked data', async t => {
  storage(t)
  const { id, lib } = await library()
  const auth = url('export const useAuth=()=>({user:{org:{id:"org"},membership_id:"member"},can:()=>true})')
  const source = composableSource.replace("from 'vue'", `from '${import.meta.resolve('vue')}'`)
    .replace("from '../stores/auth'", `from '${auth}'`).replace("from '../lib/conversationDrafts'", `from '${id}'`)
  const { useConversationDraft } = await import(url(source))
  const scope = effectScope(); /* 停止测试创建的响应式作用域。 */ t.after(() => scope.stop())
  const text = ref('first request'), attachments = ref([file])
  // 在受控作用域内创建会话草稿以检查修订控制。
  const draft = scope.run(() => useConversationDraft('chat', text, attachments))
  const revision = draft.revision()
  text.value = 'next request'
  draft.consume(revision)
  assert.equal(text.value, 'next request')
  assert.equal(lib.readConversationDraft(lib.draftKey('org', 'member', 'chat')).text, 'next request')
  draft.consume(draft.revision())
  assert.equal(text.value, '')
  assert.deepEqual(attachments.value, [])
  text.value = 'private'
  lib.clearConversationDrafts()
  text.value = 'late edit'
  assert.equal(lib.readConversationDraft(lib.draftKey('org', 'member', 'chat')).text, '')
})

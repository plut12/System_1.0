// 验证导入专家提交附件、失败重试及上传中状态，并保护提交后的新草稿。
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { test } from 'node:test'
import ts from 'typescript'

// 将组件测试源码编码为独立模块地址。
const url = source => `data:text/javascript;base64,${Buffer.from(source).toString('base64')}`

// 创建可切换成功或失败响应的专家会话测试环境。
async function expert(t, fail = false) {
  const calls = [], submissions = []
  globalThis.__expertAttachmentTest = {
    workspace: { markSubmitted: id => submissions.push(id), markSubmissionFailed: () => {} },
    props: { conversation: { id: 'chat', model_config_id: 'model', agent_key: 'workbuddy' },
      options: { agent_name: '审稿专家', agent_enabled: true, can_create: true,
        models: [{ id: 'model', name: '模型', provider: 'api' }] },
      initialDraft: '请审阅附件', initialAttachments: [{ id: 'paper', name: 'paper.pdf', status: 'ready' }] },
    // 记录任务创建参数，按场景返回已排队运行或连接错误。
    start: async (...args) => { calls.push(args); if (fail) throw new Error('连接失败'); return { id: 'run', status: 'queued' } },
  }
  // 删除注入的专家附件测试接口。
  t.after(() => { delete globalThis.__expertAttachmentTest })
  const vue = url(`export { ref,computed,nextTick } from '${import.meta.resolve('vue')}'; export const inject=()=>globalThis.__expertAttachmentTest.workspace; export const onMounted=()=>{}; export const onUnmounted=()=>{}`)
  const draftLibrary = url(ts.transpileModule(await readFile(new URL('../src/lib/conversationDrafts.ts', import.meta.url), 'utf8'), { compilerOptions: { module: ts.ModuleKind.ES2022, target: ts.ScriptTarget.ES2022 } }).outputText)
  const auth = url("export const useAuth=()=>({can:()=>true,user:{org:{id:'org'},membership_id:'member'}})")
  const draftComposable = url(ts.transpileModule(await readFile(new URL('../src/composables/useConversationDraft.ts', import.meta.url), 'utf8'), { compilerOptions: { module: ts.ModuleKind.ES2022, target: ts.ScriptTarget.ES2022 } }).outputText
    .replace("from 'vue'", `from '${import.meta.resolve('vue')}'`)
    .replace("from '../stores/auth'", `from '${auth}'`)
    .replace("from '../lib/conversationDrafts'", `from '${draftLibrary}'`))
  const modules = {
    '../../stores/auth': auth,
    '../../lib/conversationDrafts': draftLibrary,
    '../../api/executionPermissions': url('export const permissionFields=()=>({}); export const waitForPermissionRead=async()=>{}'),
    '../../composables/useConversationDraft': draftComposable,
    vue, 'vue-router': url('export const useRouter=()=>({}); export const useRoute=()=>({})'),
    'naive-ui': url('export const useMessage=()=>({error:()=>{}})'),
    '../../api/tasks': url('export const startTask=(...args)=>globalThis.__expertAttachmentTest.start(...args); export const cancelTask=async()=>({})'),
    '../../api/client': url('export const api=async()=>({items:[],total:0})'),
    '../../api/agents': url('export const agentCatalog=async()=>({items:[]}); export const manuscriptOptions=async()=>({})'),
    '../../stores/conversations': url('export const useConversations=()=>({load:async()=>{}})'),
    '../../stores/conversationActivity': url('export const useConversationActivity=()=>({confirmView:()=>{},refresh:async()=>{}})'),
    '../../stores/memory': url('export const useMemoryDraft=()=>({})'),
    '../../composables/useDocumentPreview': url(`import {ref} from '${import.meta.resolve('vue')}'; export const useDocumentPreview=()=>({documents:ref([]),availableDocuments:ref([]),activeKey:ref(null),opened:ref(false),acceptRun:()=>{},previewFile:()=>{},addDocument:()=>{},closeDocument:()=>{}})`),
  }
  const sfc = await readFile(new URL('../src/views/agents/ImportedExpertConversationView.vue', import.meta.url), 'utf8')
  const script = `const defineProps=()=>globalThis.__expertAttachmentTest.props; const defineEmits=()=>()=>{};\n`
    + sfc.match(/<script setup lang="ts">([\s\S]*?)<\/script>/)[1]
    + '\nexport const controls={run,draft,attachments,externalSource,loading,error,uploading,sending};'
  let code = ts.transpileModule(script, { compilerOptions: { module: ts.ModuleKind.ES2022, target: ts.ScriptTarget.ES2022 } }).outputText
  for (const [name, target] of Object.entries(modules)) code = code.replaceAll(`from '${name}'`, `from '${target}'`)
  const { controls } = await import(url(code + `\n// fixture ${crypto.randomUUID()}`))
  controls.loading.value = false
  return { ui: controls, calls, submissions }
}

// 验证导入专家提交移交附件标识，且只在创建成功后清空。
test('imported expert submits handed-off attachment IDs and clears them only after task creation', async t => {
  const { ui, calls, submissions } = await expert(t)
  await ui.run()
  assert.deepEqual(submissions, ['chat'])
  assert.equal(calls.length, 1)
  assert.deepEqual([calls[0][0], calls[0][1], calls[0][3]], ['chat', '请审阅附件', ['paper']])
  assert.equal(ui.draft.value, '')
  assert.deepEqual(ui.attachments.value, [])
  assert.equal(ui.error.value, '')
})

// 验证失败后保留附件，显式重试沿用与相同载荷绑定的标识。
test('failure preserves attachments and retries use IDs bound to the same payload', async t => {
  const { ui, calls, submissions } = await expert(t, true)
  await ui.run()
  assert.deepEqual(submissions, [])
  assert.equal(ui.attachments.value[0].id, 'paper')
  assert.equal(ui.draft.value, '请审阅附件')
  assert.match(ui.error.value, /连接失败/)
  await ui.run()
  assert.equal(calls[0][2], calls[1][2])
  ui.attachments.value = [{ id: 'replacement', name: 'new.pdf', status: 'ready' }]
  await ui.run()
  assert.notEqual(calls[1][2], calls[2][2])
  assert.deepEqual(calls[2][3], ['replacement'])
})

// 验证上传未完成时禁止提交，并为缺少要求的请求提示原因。
test('an unfinished upload prevents task submission and empty requirements get a useful error', async t => {
  const { ui, calls } = await expert(t)
  ui.uploading.value = true
  await ui.run()
  assert.equal(calls.length, 0)
  ui.uploading.value = false
  ui.draft.value = ''
  await ui.run()
  assert.equal(calls.length, 0)
  assert.match(ui.error.value, /如何处理附件/)
  assert.equal(ui.attachments.value.length, 1)
})
// 验证迟到的创建响应不会清除等待期间输入的新草稿。
test('late task creation preserves the next expert draft typed while submitting', async t => {
  const { ui } = await expert(t)
  let release
  // 暂缓任务创建直到测试修改了当前草稿。
  globalThis.__expertAttachmentTest.start = () => new Promise(resolve => { release = resolve })
  const pending = ui.run()
  await Promise.resolve()
  ui.draft.value = '下一条：请补充评估样本量'
  release({ id: 'run', status: 'queued' })
  await pending
  assert.equal(ui.draft.value, '下一条：请补充评估样本量')
  assert.equal(ui.attachments.value[0].id, 'paper')
})

const source = { id: 'source', service: '测点台账', expires: '2099-12-31T23:59:59Z' }

test('expert only submits the GitHub scope and retains it on failure', async t => {
  const { ui, calls } = await expert(t, true)
  ui.attachments.value = []
  const connector = { service: 'github', binding_id: 'account', actions: ['list_open_prs'], resource_ids: ['123'] }
  ui.externalSource.value = { service: 'GitHub', repository: 'owner/repo', connector }
  ui.draft.value = '查询 PR'
  await ui.run()
  assert.deepEqual(calls[0].at(-1), connector)
  assert.equal(ui.externalSource.value.repository, 'owner/repo')
  await ui.run()
  assert.equal(calls[0][2], calls[1][2])
})

test('expert source stays selected when attachments conflict or the source expires', async t => {
  const { ui, calls } = await expert(t)
  ui.externalSource.value = source
  await ui.run()
  assert.equal(ui.attachments.value[0].id, 'paper')
  assert.equal(ui.externalSource.value.id, source.id)
  assert.match(ui.error.value, /移除附件/)
  ui.attachments.value = []
  ui.externalSource.value = { ...source, expires: '2000-01-01T00:00:00Z' }
  await ui.run()
  assert.match(ui.error.value, /过期/)
  assert.equal(ui.externalSource.value.id, source.id)
  assert.equal(calls.length, 0)
})

test('a late task receipt does not clear a different expert source or new draft', async t => {
  const { ui } = await expert(t)
  ui.attachments.value = []
  ui.externalSource.value = source
  let finish, payload
  globalThis.__expertAttachmentTest.start = (...args) => new Promise(resolve => { finish = resolve; payload = args })
  const pending = ui.run()
  ui.externalSource.value = { ...source, id: 'next' }
  ui.draft.value = '检查下一份台账'
  await Promise.resolve()
  assert.equal(payload.at(-1), source.id)
  finish({ id: 'run', status: 'queued' })
  await pending
  assert.equal(ui.externalSource.value.id, 'next')
  assert.equal(ui.draft.value, '检查下一份台账')
})

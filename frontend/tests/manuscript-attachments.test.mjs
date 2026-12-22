// 验证文稿专家收到附件后明确提示限制，并在重试、切换专家和迟到响应时保留草稿。
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { test } from 'node:test'
import ts from 'typescript'

// 将文稿组件测试源码编码为独立模块。
const url = source => `data:text/javascript;base64,${Buffer.from(source).toString('base64')}`
const file = { id: 'paper', name: 'reference.pdf', status: 'ready' }

// 构造可控制附件及创建响应时机的文稿专家测试环境。
async function manuscript(t, { attachments = [file], deferred = false, workspace } = {}) {
  const calls = [], warnings = [], emitted = []
  let release, unmount
  const fixture = {
    props: { conversation: { id: 'chat', model_config_id: 'model', agent_key: 'manuscript', project_workspace_id: workspace, workspace_revision: 3 },
      initialDraft: '请根据材料撰写汇报', initialAttachments: attachments },
    // 记录专家切换等组件事件。
    emit: (...args) => emitted.push(args),
    // 收集用户可见的警告文本。
    warning: message => warnings.push(message),
    // 保存组件卸载钩子以测试资源清理。
    unmount: callback => { unmount = callback },
    // 记录真实提交的生成载荷，并按场景推迟返回。
    generate: async body => {
      calls.push({ method: 'generate', body })
      if (deferred) /* 保存可延迟完成的生成请求。 */ await new Promise(resolve => { release = resolve })
      return { run_id: 'run', status: 'queued', event_sequence: 1 }
    },
    // 记录重试目标并返回具有新事件序号的排队运行。
    retry: async id => { calls.push({ method: 'retry', id }); return { run_id: id, status: 'queued', event_sequence: 2 } },
  }
  globalThis.__manuscriptAttachmentTest = fixture
  // 卸载组件并清除注入的文稿测试接口。
  t.after(() => { unmount?.(); delete globalThis.__manuscriptAttachmentTest })
  const draftLibrary = url(ts.transpileModule(await readFile(new URL('../src/lib/conversationDrafts.ts', import.meta.url), 'utf8'), { compilerOptions: { module: ts.ModuleKind.ES2022, target: ts.ScriptTarget.ES2022 } }).outputText)
  const draftComposable = url(ts.transpileModule(await readFile(new URL('../src/composables/useConversationDraft.ts', import.meta.url), 'utf8'), { compilerOptions: { module: ts.ModuleKind.ES2022, target: ts.ScriptTarget.ES2022 } }).outputText
    .replace("from 'vue'", `from '${import.meta.resolve('vue')}'`)
    .replace("from '../stores/auth'", `from '${url('export const useAuth=()=>({can:()=>true})')}'`)
    .replace("from '../lib/conversationDrafts'", `from '${draftLibrary}'`))
  const modules = {
    '../../composables/useConversationDraft': draftComposable,
    vue: url(`export { computed, nextTick, ref } from '${import.meta.resolve('vue')}'; export const inject=()=>undefined; export const onMounted=()=>{}; export const onUnmounted=callback=>globalThis.__manuscriptAttachmentTest.unmount(callback)`),
    'vue-router': url('export const useRoute=()=>({query:{}}); export const useRouter=()=>({})'),
    'naive-ui': url('export const useMessage=()=>({warning:message=>globalThis.__manuscriptAttachmentTest.warning(message),error:()=>{}})'),
    '../../api/client': url('export const api=async()=>({}); export const formatTime=value=>value'),
    '../../api/agents': url(`export const generateManuscript=body=>globalThis.__manuscriptAttachmentTest.generate(body);
      export const retryManuscript=id=>globalThis.__manuscriptAttachmentTest.retry(id);
      export const agentCatalog=async()=>({items:[]}), manuscriptHistory=async()=>({items:[],total:0}), manuscriptOptions=async()=>({});
      export const manuscriptDetail=async id=>({run_id:id,status:'queued',event_sequence:1}), stopManuscript=async()=>({});
      export const readAgentEvents=()=>new Promise(()=>{});`),
    '../../stores/conversations': url('export const useConversations=()=>({items:[],load:async()=>{}})'),
    '../../stores/conversationActivity': url('export const useConversationActivity=()=>({refresh:async()=>{},confirmView:()=>{}})'),
  }
  const source = await readFile(new URL('../src/views/agents/ManuscriptConversationView.vue', import.meta.url), 'utf8')
  const script = 'const defineProps=()=>globalThis.__manuscriptAttachmentTest.props; const defineEmits=()=>globalThis.__manuscriptAttachmentTest.emit;\n'
    + source.match(/<script setup lang="ts">([\s\S]*?)<\/script>/)[1]
    + '\nexport const controls={draft,attachments,loading,sending,error,options,config,runs,modelSaving,runAgent,changeAgent,retry,restart,get notice(){return attachmentNotice.value}};'
  let code = ts.transpileModule(script, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 } }).outputText
  for (const [name, target] of Object.entries(modules)) code = code.replaceAll(`from '${name}'`, `from '${target}'`)
  const { controls: ui } = await import(url(code + `\n// ${t.name}`))
  ui.loading.value = false
  ui.options.value = { agent_enabled: true, can_create: true, export_ready: true, models: [{ id: 'model', name: '模型', provider: 'api' }] }
  // 允许测试显式交付此前挂起的创建结果。
  return { ui, calls, warnings, emitted, release: () => release() }
}

// 验证文稿专家不能悄然丢弃移交的附件后启动运行。
test('handed-off manuscript attachments cannot be silently omitted from a new run', async t => {
  const { ui, calls, warnings } = await manuscript(t)
  const draft = ui.draft.value
  await ui.runAgent()
  assert.equal(calls.length, 0)
  assert.equal(ui.sending.value, false)
  assert.equal(ui.draft.value, draft)
  assert.deepEqual(ui.attachments.value, [file])
  assert.match(ui.notice, /附件/)
  assert.match(warnings[0], /移除附件|切换/)
  assert.equal(ui.error.value, '', 'attachment guidance must not leave a stale configuration error')
})

test('the manuscript expert sends only material selected in its own project and consumes it on acceptance', async t => {
  const selected = { ...file, workspace_source_id: 'space-a', workspace_entry_id: 'entry' }
  const { ui, calls } = await manuscript(t, { attachments: [selected], workspace: 'space-a' })
  assert.equal(ui.notice, '')
  await ui.runAgent()
  assert.deepEqual(calls[0].body.workspace_file_ids, ['paper'])
  assert.equal(calls[0].body.expected_workspace_revision, 3)
  assert.deepEqual(ui.attachments.value, [])
})

test('moving a conversation retains a previous project attachment and asks for a current project reference', async t => {
  const selected = { ...file, workspace_source_id: 'space-a' }
  const { ui, calls } = await manuscript(t, { attachments: [selected], workspace: 'space-b' })
  await ui.runAgent()
  assert.equal(calls.length, 0)
  assert.deepEqual(ui.attachments.value, [selected])
})

// 验证移除不支持附件后可执行文本任务，保留已有参考正文。
test('removing unsupported attachments restores text execution without losing supplied reference text', async t => {
  const { ui, calls } = await manuscript(t)
  await ui.runAgent()
  ui.config.value.reference_text = '用户粘贴的参考资料'
  ui.attachments.value = []
  assert.equal(ui.notice, '')
  await ui.runAgent()
  assert.equal(calls.length, 1)
  assert.equal(calls[0].method, 'generate')
  assert.equal(calls[0].body.reference_text, '用户粘贴的参考资料')
  assert.equal(calls[0].body.requirements, '请根据材料撰写汇报')
  assert.equal(ui.draft.value, '')
  assert.equal(ui.error.value, '')
})

// 验证切换专家时保留受阻的草稿及附件。
test('switching to another expert preserves the blocked draft and attachments', async t => {
  const { ui, calls, emitted } = await manuscript(t)
  await ui.runAgent()
  ui.changeAgent('paper-review-paper-review')
  assert.equal(calls.length, 0)
  assert.deepEqual(emitted, [['agent-change', 'paper-review-paper-review', '请根据材料撰写汇报', 'model', [file], undefined]])
})

// 验证仅有移交附件而没有要求时仍提示无法执行的原因。
test('empty requirements with handed-off attachments still explain why the new run is blocked', async t => {
  const { ui, calls, warnings } = await manuscript(t)
  ui.draft.value = ''
  await ui.runAgent()
  assert.equal(calls.length, 0)
  assert.equal(warnings.length, 1)
  assert.deepEqual(ui.attachments.value, [file])
})

// 验证初始加载及创建期间禁止提交，重复点击不重复创建。
test('initial loading and an in-flight create prevent submission and duplicate clicks', async t => {
  const { ui, calls, release } = await manuscript(t, { attachments: [], deferred: true })
  ui.loading.value = true
  await ui.runAgent()
  assert.equal(calls.length, 0)
  ui.loading.value = false
  const first = ui.runAgent()
  assert.equal(ui.sending.value, true)
  await ui.runAgent()
  assert.equal(calls.length, 1)
  release()
  await first
  assert.equal(ui.sending.value, false)
})

// 验证重试已有任务时保留未发送的草稿和附件。
test('retrying an existing task preserves the unsent draft and attachments', async t => {
  const { ui, calls } = await manuscript(t)
  await ui.retry({ run_id: 'saved-task', status: 'failed' })
  assert.deepEqual(calls, [{ method: 'retry', id: 'saved-task' }])
  assert.equal(ui.draft.value, '请根据材料撰写汇报')
  assert.deepEqual(ui.attachments.value, [file])
})

// 验证显式重启旧任务使用其已保存要求，并保留未提交附件。
test('explicitly restarting an old task uses its saved brief and preserves the unsent attachments', async t => {
  const { ui, calls } = await manuscript(t)
  await ui.restart({ run_id: 'saved-task', status: 'failed', restart_required: true,
    brief: { requirements: '重新生成原任务', reference_text: '原任务资料', title: '原任务标题' } })
  assert.equal(calls.length, 1)
  assert.equal(calls[0].body.requirements, '重新生成原任务')
  assert.equal(calls[0].body.reference_text, '原任务资料')
  assert.equal(ui.draft.value, '请根据材料撰写汇报')
  assert.deepEqual(ui.attachments.value, [file])
})
// 验证迟到的文稿创建结果不会抹去用户新输入的追问。
test('late manuscript creation does not erase a newly typed follow-up', async t => {
  const { ui, release } = await manuscript(t, { attachments: [], deferred: true })
  const pending = ui.runAgent()
  ui.draft.value = '下一条：调整摘要长度'
  release()
  await pending
  assert.equal(ui.draft.value, '下一条：调整摘要长度')
})

// 验证工作台恢复任务时保留分页历史和草稿，处理重复提交、迟到响应与会话切换。
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { test } from 'node:test'
import ts from 'typescript'

// 将工作区测试源码编码为可独立导入的模块。
const url = source => `data:text/javascript;base64,${Buffer.from(source).toString('base64')}`
// 将工作区组件依赖转译成 ES 模块。
const transpile = source => ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 } }).outputText
// 创建可由测试指定成功或失败时机的请求。
const deferred = () => { let resolve, reject; /* 保存请求的完成与拒绝函数。 */ const promise = new Promise((yes, no) => { resolve = yes; reject = no }); return { promise, resolve, reject } }
// 构造可覆盖状态、修订和事件序号的任务快照。
const task = (extra = {}) => ({ id: 'task', conversation_id: 'chat', status: 'completed', stage: 'done', revision: 2, event_sequence: 3,
  last_error_code: null, last_error_message: null, state: { tasks: [], artifacts: [], final: '已完成' }, ...extra })
// 构造带顺序时间及附件的测试消息。
const message = (id, n, extra = {}) => ({ id, role: 'assistant', content: id, status: 'complete', attachments: [], created_at: new Date(n * 1000).toISOString(), ...extra })

/** 运行实际的工作台初始化脚本及任务、权限 API 模块，仅替换外部输入输出。 */
async function workspace(t) {
  const env = {
    route: { params: { id: 'chat' }, fullPath: '/chat/chat', query: {} }, calls: [], toasts: [], timers: new Map(), watchers: [], authGeneration: 1,
    pages: { 1: [message('task', 4, { run: { task_run_id: 'task' } }), message('newer', 5)], 2: [message('older', 1), message('old', 2)] }, total: 4,
    conversation: { id: 'chat', title: '测试会话', model_config_id: 'model', selected_model: null, selected_skill: null, chat_mode: 'plan' },
    // 模拟新会话创建并返回稳定标识。
    create: async () => ({ id: 'new-chat' }), /* 模拟任务创建成功并返回执行中状态。 */ start: async () => task({ status: 'running', state: { tasks: [], artifacts: [] } }),
    // 模拟取消成功，返回更新后的修订和事件序号。
    cancel: async () => task({ status: 'cancelled', revision: 4, event_sequence: 5 }),
    // 记录请求路径及载荷，再返回场景配置的接口结果。
    async api(path, options) {
      this.calls.push({ path, options, body: options?.body ? JSON.parse(options.body) : undefined })
      if (path.endsWith('/task-runs')) return this.start(path, options)
      if (path.endsWith('/cancel')) return this.cancel(path, options)
      if (this.read) return this.read(path, options)
      const page = /messages\?page=(\d+)/.exec(path)
      return structuredClone(page ? { items: this.pages[page[1]] || [], total: this.total } : this.conversation)
    },
  }
  globalThis.__workspaceTest = env
  const reference = `const env = globalThis.__workspaceTest; // ${t.name}\n`
  const vue = url(reference + `export { computed, nextTick, ref } from '${import.meta.resolve('vue')}'; export const provide = () => {}; export const watch = (...args) => env.watchers.push(args); export const onMounted = () => {}; export const onUnmounted = () => {}`)
  const client = url(reference + 'export const api = (...args) => env.api(...args); export class ApiError extends Error {}; export const currentAuthGeneration = () => env.authGeneration')
  const permissions = url(transpile(await readFile(new URL('../src/api/executionPermissions.ts', import.meta.url), 'utf8')).replace("from './client'", `from '${client}'`))
  const tasks = url(transpile(await readFile(new URL('../src/api/tasks.ts', import.meta.url), 'utf8')).replace("from './client'", `from '${client}'`).replace("from './executionPermissions'", `from '${permissions}'`))
  const preview = url(reference + `import {ref} from '${import.meta.resolve('vue')}'; export const useDocumentPreview = () => ({ documents: ref([]), availableDocuments: ref([]), activeKey: ref(''), opened: ref(false), acceptRun: () => {}, previewFile: () => {}, addDocument: () => {}, closeDocument: () => {} })`)
  const modules = {
    vue, '../api/client': client, '../api/tasks': tasks, '../api/executionPermissions': permissions, '../composables/useDocumentPreview': preview,
    '../composables/useConversationActions': url('export const useConversationActions = () => ({})'),
    'vue-router': url(reference + "export const useRoute = () => env.route; export const useRouter = () => ({ push: async path => { env.route.fullPath = path; env.route.params.id = path.split('/').at(-1); env.watchers.find(args => args[2]?.immediate)?.[1]() } })"),
    'naive-ui': url(reference + "export const useMessage = () => ({ error: text => env.toasts.push(text), warning: text => env.toasts.push(text), success: () => {} })"),
    'lucide-vue-next': url('export const FolderOpen={}, FileText={}, ListChecks={}, Bot={}'),
    '../stores/auth': url('export const useAuth = () => ({can: () => true})'),
    '../stores/conversations': url(reference + 'export const useConversations = () => ({ items: [], create: (...args) => env.create(...args), load: async () => {} })'),
    '../stores/conversationActivity': url('export const useConversationActivity = () => ({ refresh: async () => {}, confirmView: () => {} })'),
    '../stores/memory': url('export const useMemoryDraft = () => ({draft: null})'),
    '../api/conversation': url(reference + 'export const streamConversation = async (id,body) => { env.calls.push({path:"/runs",body}); }'),
    '../api/turnCapabilities': url(transpile(await readFile(new URL('../src/api/turnCapabilities.ts', import.meta.url), 'utf8'))),
    '../lib/execution': url('export const mergeChatStatus = value => value'),
    '../lib/conversationDrafts': url(transpile(await readFile(new URL('../src/lib/conversationDrafts.ts', import.meta.url), 'utf8'))),
    '../lib/codeTasks': url(transpile(await readFile(new URL('../src/lib/codeTasks.ts', import.meta.url), 'utf8'))),
    '../lib/toolShortcuts': url(transpile(await readFile(new URL('../src/lib/toolShortcuts.ts', import.meta.url), 'utf8'))),
    '../lib/textLength': url(transpile(await readFile(new URL('../src/lib/textLength.ts', import.meta.url), 'utf8'))),
  }
  const catalog = url(transpile(await readFile(new URL('../src/lib/connectorCatalog.ts', import.meta.url), 'utf8')))
  const integrations = url(reference + "export const listConnectorCatalog = () => env.api('/integrations/catalog')")
  modules['../lib/feishuInput'] = url(transpile(await readFile(new URL('../src/lib/feishuInput.ts', import.meta.url), 'utf8'))
    .replace("from '../api/client'", `from '${client}'`)
    .replace("from '../api/integrations'", `from '${integrations}'`)
    .replace("from './connectorCatalog'", `from '${catalog}'`)
    .replace("from './conversationDrafts'", `from '${modules['../lib/conversationDrafts']}'`))
  const sfc = await readFile(new URL('../src/views/WorkspaceView.vue', import.meta.url), 'utf8')
  let code = transpile(sfc.match(/<script setup lang="ts">([\s\S]*?)<\/script>/)[1]
    + '\nexport const controls = { messages, draft, attachments, modelId, selectedSkill, loading, sending, busy, error, messagePage, total, submittedPlan, fallbackPlan, activeFallbackPlan, load, taskChanged, models, send, sendPlanned, stopGeneration, cancelLocal, turnChoice, chooseCapability, codeChoice, save, reusePlanFiles }')
  for (const [name, replacement] of Object.entries(modules)) code = code.replaceAll(`from '${name}'`, `from '${replacement}'`)
  const timers = `const env = globalThis.__workspaceTest; let nextTimer = 0; const setTimeout = callback => { env.timers.set(++nextTimer, callback); return nextTimer }; const clearTimeout = id => env.timers.delete(id); const requestAnimationFrame = () => 1; const cancelAnimationFrame = () => {};\n`
  const { controls: ui } = await import(url(timers + code + `\n// ${t.name}`))
  const permission = await import(permissions)
  delete globalThis.__workspaceTest
  ui.modelId.value = 'model'
  // 取出并清空当前批次的定时任务，再依次执行回调。
  env.flushTimers = async () => { const callbacks = [...env.timers.values()]; env.timers.clear(); /* 执行本批已取出的定时回调。 */ callbacks.forEach(callback => callback()); for (let i = 0; i < 8; i++) await Promise.resolve() }
  // 模拟路由切换并触发已登记的会话监听。
  env.navigate = async id => {
    env.route.params.id = id; env.route.fullPath = `/chat/${id}`
    // 找到在初始化时立即执行的路由监听。
    env.watchers.find(args => args[2]?.immediate)[1]()
    for (let i = 0; i < 8; i++) await Promise.resolve()
  }
  return { ui, env, permission, feishu: await import(modules['../lib/feishuInput']) }
}

function feishuCatalog() {
  const service = {
    id: 'feishu', name: '飞书', kind: 'feishu', auth_mode: 'cli', cli_ready: true,
    connection: { id: 'binding', status: 'connected' }, approved_model_ids: ['model'],
    actions: ['lark-shared', 'lark-calendar', 'read_calendar'].map(key => ({ key, effect: 'read' })),
    cli_skills: [{ key: 'lark-shared' }, { key: 'lark-calendar', title: '日历' }],
  }
  const examples = [{ action: 'read_document', draft: '总结文档' }, { action: 'read_calendar', draft: '查看日历' }]
  return { items: [service], templates: [{ id: 'feishu', availability: 'available', examples }] }
}

test('飞书试用只从已获批的目录示例填入草稿，保留示例原始序号', async t => {
  const { feishu: { selectFeishuInput } } = await workspace(t)
  const catalog = feishuCatalog()
  const select = query => selectFeishuInput(catalog, query)
  assert.deepEqual(select({}), { text: '查看日历', feishuInput: { binding_id: 'binding', skill: 'lark-shared' } })
  assert.equal(select({ example: '0' }), undefined)
  assert.equal(select({ example: '1', action: 'read_document' }), undefined)
  assert.equal(select({ example: ['1', '1'] }), undefined)
  assert.equal(select({ example: '1', action: 'read_calendar', draft: '外部文字' }).text, '查看日历')
  const service = catalog.items[0]
  service.actions = service.actions.filter(a => a.key !== 'lark-shared')
  assert.equal(select({}).feishuInput.skill, 'lark-calendar')
  service.connection.status = 'expired'
  assert.equal(select({}), undefined)
})

test('飞书草稿提交前复核账号、技能与模型，切换草稿后不再创建来源', async t => {
  const { feishu, env } = await workspace(t)
  const catalog = feishuCatalog()
  const service = catalog.items[0]
  const { feishuInput } = feishu.selectFeishuInput(catalog, {})
  env.read = async path => {
    assert.equal(path, '/integrations/catalog')
    return catalog
  }
  const bind = () => feishu.bindFeishuInput(feishuInput, 'model', () => true)
  service.connection.id = 'changed'
  await assert.rejects(bind(), /连接已变化/)
  service.connection.id = 'binding'
  service.approved_model_ids = ['different-model']
  await assert.rejects(bind(), /请切换/)
  service.approved_model_ids = ['model']
  assert.equal(await feishu.bindFeishuInput(feishuInput, 'model', () => false), undefined)
  service.actions = []
  await assert.rejects(bind(), /技能已不可用/)
  assert.equal(env.calls.filter(c => c.path === '/integrations/feishu/read').length, 0)
})

test('Ask preserves the chosen directory entry while cross-project attachments remain explicit files', async t => {
  const { ui, env } = await workspace(t)
  env.conversation.chat_mode = 'ask'
  env.conversation.project_workspace_id = 'A'
  env.conversation.workspace_revision = 4
  env.pages = { 1: [] }; env.total = 0
  await ui.load()
  ui.models.value = [{id:'model', is_available:true}]
  ui.draft.value = '核实读数'
  ui.attachments.value = [
    {id:'first',name:'报告.pdf',status:'ready',size_bytes:3,workspace_source_id:'A',workspace_entry_id:'entry-a'},
    {id:'second',name:'实测.txt',status:'ready',size_bytes:3,workspace_source_id:'B',workspace_entry_id:'entry-b'},
    {id:'third',name:'其他.txt',status:'ready',size_bytes:3}
  ]
  await ui.send()
  const body = env.calls.find(c => c.path === '/runs')?.body
  assert.equal(body.expected_workspace_revision,4)
  assert.deepEqual(body.attachment_ids,['first','second','third'])
  assert.deepEqual(body.attachment_entry_ids,{first:'entry-a'})
})

test('moving a conversation changes the identity of an unacknowledged Plan submission', async t => {
  const { ui, env } = await workspace(t)
  env.pages = { 1: [] }; env.total = 0
  env.start = async () => { throw new Error('连接中断') }
  env.conversation.project_workspace_id='A'; env.conversation.workspace_revision=2
  await ui.load()
  ui.draft.value='计算'
  await ui.sendPlanned()
  env.conversation.project_workspace_id='B'; env.conversation.workspace_revision=3
  await ui.load()
  await ui.sendPlanned()
  const [a,b]=env.calls.filter(c=>c.path.endsWith('/task-runs')).map(c=>c.body)
  assert.equal(a.expected_workspace_revision,2)
  assert.equal(b.expected_workspace_revision,3)
  assert.notEqual(a.client_request_id,b.client_request_id)
})

// 验证首次收到终态任务快照时保留已加载的两页历史。
test('first terminal task snapshot preserves two loaded pages without scheduling a reset', async t => {
  const { ui, env } = await workspace(t)
  await ui.load(); await ui.load(false)
  assert.equal(ui.messages.value.length, 4)
  ui.taskChanged(task())
  assert.equal(env.timers.size, 0)
  assert.equal(ui.messagePage.value, 2)
  assert.equal(ui.messages.value.length, 4)
})

// 验证完成、重试、迟到卡片响应与静默刷新均保留历史并对移位分页去重。
test('task completion, retry, stale card responses and quiet refresh preserve history and deduplicate shifted pages', async t => {
  const { ui, env } = await workspace(t)
  await ui.load(); await ui.load(false)
  ui.taskChanged(task({ status: 'running', revision: 3, event_sequence: 4 }))
  await env.flushTimers()
  // 定位任务消息，核对更新后的运行状态。
  assert.equal(ui.messages.value.find(row => row.id === 'task').status, 'streaming')
  assert.equal(ui.messagePage.value, 2)
  assert.equal(ui.messages.value.length, 4)
  ui.taskChanged(task({ revision: 4, event_sequence: 5 }))
  ui.taskChanged(task({ status: 'failed', revision: 2, event_sequence: 3 }))
  env.pages[1] = [env.pages[1][1], message('newest', 6)]
  env.total = 5
  await env.flushTimers()
  // 再次定位同一任务，核对后续刷新没有覆盖新结果。
  assert.equal(ui.messages.value.find(row => row.id === 'task').status, 'complete')
  assert.equal(ui.messages.value.length, 5)
  assert.equal(ui.messagePage.value, 2)
  env.pages[3] = [message('older', 1), message('old', 2)]
  await ui.load(false)
  assert.equal(ui.messages.value.length, 5, 'offset shifts must not duplicate already loaded rows')
})

// 验证校正初始旧状态后，迟到历史响应不能回滚重叠的卡片更新。
test('initial stale status is corrected and overlapping card updates cannot be rolled back by an old history response', async t => {
  const { ui, env } = await workspace(t)
  await ui.load(); await ui.load(false)
  const response = deferred()
  // 推迟消息响应并按请求返回会话详情，复现乱序更新。
  env.read = path => path.includes('/messages') ? response.promise : structuredClone(env.conversation)
  const refresh = ui.load(true, true)
  ui.taskChanged(task({ status: 'running', revision: 3, event_sequence: 4 }))
  ui.taskChanged(task({ id: 'other', status: 'completed' }))
  assert.equal(env.timers.size, 1)
  response.resolve({ items: [message('task', 4, { status: 'failed', run: { task_run_id: 'task' } })], total: 4 })
  await refresh
  // 从合并的历史中定位任务以检查最终状态。
  assert.equal(ui.messages.value.find(row => row.id === 'task').status, 'streaming')
  assert.equal(ui.messages.value.length, 4)
  assert.equal(ui.messagePage.value, 2)
})

// 验证任务刷新会等待已在途的旧分页，不使该分页失效。
test('task refresh waits for an in-flight older page instead of invalidating it', async t => {
  const { ui, env } = await workspace(t)
  await ui.load()
  const older = deferred()
  // 单独推迟第二页，供测试在其进行时触发刷新。
  env.read = path => path.includes('page=2') ? older.promise : path.includes('/messages') ? { items: env.pages[1], total: 4 } : env.conversation
  const paging = ui.load(false)
  ui.taskChanged(task({ status: 'running', revision: 3, event_sequence: 4 }))
  await env.flushTimers()
  older.resolve({ items: env.pages[2], total: 4 })
  await paging
  await env.flushTimers()
  assert.equal(ui.messages.value.length, 4)
  assert.equal(ui.messagePage.value, 2)
})

// 验证按微秒保持历史顺序，且助手快照不会写到关联的用户消息。
test('task history retains microsecond ordering and never applies assistant snapshots to its linked user message', async t => {
  const { ui, env } = await workspace(t)
  env.pages[1] = [
    message('z-user', 1, { role: 'user', content: '原始问题', created_at: '2026-11-16T10:00:00.123456+00:00', run: { task_run_id: 'a-task' } }),
    message('a-task', 1, { created_at: '2026-11-16T10:00:00.123457+00:00', run: { task_run_id: 'a-task' } }),
  ]
  await ui.load(); await ui.load(false)
  ui.taskChanged(task({ id: 'a-task' }))
  await ui.load(true, true)
  // 提取消息标识以检查排序。
  const ids = ui.messages.value.map(row => row.id)
  assert.ok(ids.indexOf('z-user') < ids.indexOf('a-task'), 'one microsecond must outrank reverse UUID order')
  // 按标识取回原用户消息。
  let user = ui.messages.value.find(row => row.id === 'z-user')
  assert.equal(user.content, '原始问题')
  assert.equal(user.status, 'complete')
  ui.taskChanged(task({ id: 'a-task', status: 'running', revision: 3, event_sequence: 4 }))
  await env.flushTimers()
  // 重新定位用户消息以核实其角色和内容。
  user = ui.messages.value.find(row => row.id === 'z-user')
  assert.equal(user.content, '原始问题')
  assert.equal(user.status, 'complete')
  // 定位助手任务消息以核对快照应用目标。
  assert.equal(ui.messages.value.find(row => row.id === 'a-task').status, 'streaming')
})

// 验证创建响应丢失后只补查，保留草稿，并在显式重试时复用请求标识。
test('lost creation response only reconciles reads, preserves draft and reuses the same request ID on explicit retry', async t => {
  const { ui, env, permission } = await workspace(t)
  env.pages = { 1: [] }; env.total = 0
  permission.rememberPermission('chat', { permission_revision: 7 })
  // 模拟服务端创建响应未送达浏览器。
  env.start = async () => { throw new Error('响应丢失') }
  ui.draft.value = '制定施工计划'
  await ui.sendPlanned()
  // 取得首个创建请求以保留其幂等标识。
  const first = env.calls.find(call => call.path.endsWith('/task-runs'))
  assert.equal(ui.draft.value, '制定施工计划')
  // 仅统计任务创建请求。
  assert.equal(env.calls.filter(call => call.path.endsWith('/task-runs')).length, 1)
  // 筛出历史补查请求以核对恢复操作。
  assert.equal(env.calls.filter(call => call.path.includes('/messages')).length, 1, 'uncertain creation checks durable history')
  // 模拟显式重试后收到已运行的任务。
  env.start = async () => task({ status: 'running' })
  await ui.sendPlanned()
  // 提取所有任务创建请求以比较幂等标识。
  const posts = env.calls.filter(call => call.path.endsWith('/task-runs'))
  assert.equal(posts.length, 2)
  assert.deepEqual(posts[1].body, first.body)
  assert.equal(first.body.expected_permission_revision, 7)
  assert.equal(ui.draft.value, '')
  assert.equal(ui.fallbackPlan.value.id, 'task')
})

// 验证计划附件重试保留草稿，更换文件后分配新的请求标识。
test('Plan attachment retry preserves the draft and changes identity when files change', async t => {
  const { ui, env } = await workspace(t)
  env.pages = { 1: [] }; env.total = 0
  // 模拟带附件创建任务时丢失响应。
  env.start = async () => { throw new Error('响应丢失') }
  ui.draft.value = '依据附件制定计划'
  // 按标识生成有稳定名称及大小的测试附件。
  const files = ['甲', '乙'].map(id => ({ id, name: id + '.pdf', size_bytes: 32 }))
  ui.attachments.value = files
  await ui.sendPlanned()
  assert.deepEqual(ui.attachments.value, files)
  assert.equal(ui.draft.value, '依据附件制定计划')
  await ui.sendPlanned()
  ui.attachments.value = [files[1]]
  // 模拟重新提交附件后任务开始运行。
  env.start = async () => task({ status: 'running' })
  await ui.sendPlanned()
  // 筛出首次、重试与更换附件后的创建请求。
  const [first, retry, changed] = env.calls.filter(call => call.path.endsWith('/task-runs')).map(call => call.body)
  assert.deepEqual(first.attachment_ids, ['甲', '乙'])
  assert.deepEqual(retry, first)
  assert.deepEqual(changed.attachment_ids, ['乙'])
  assert.notEqual(changed.client_request_id, first.client_request_id)
  assert.deepEqual(ui.attachments.value, [])
  assert.equal(ui.draft.value, '')
})

// 验证修改正文、模型、技能、权限版本或账号后均分配新请求标识。
test('changed content, model, skill, permission revision or account gets a distinct request identity', async t => {
  const { ui, env, permission } = await workspace(t)
  env.pages = { 1: [] }; env.total = 0
  // 持续模拟响应丢失，以保留不同设置下的重试记录。
  env.start = async () => { throw new Error('响应丢失') }
  ui.draft.value = '计划'
  await ui.sendPlanned()
  ui.draft.value = '新计划'; await ui.sendPlanned()
  ui.modelId.value = 'model-2'; await ui.sendPlanned()
  ui.selectedSkill.value = { id: 'skill', version: 1 }; await ui.sendPlanned()
  permission.rememberPermission('chat', { permission_revision: 2 }); await ui.sendPlanned()
  env.authGeneration++; await ui.sendPlanned()
  // 仅选择真正发往任务创建入口的调用。
  const ids = env.calls.filter(call => call.path.endsWith('/task-runs')).map(call => call.body.client_request_id)
  assert.equal(new Set(ids).size, 6)
})

// 验证权限模式正在保存时不发送创建请求，并保留草稿。
test('pending permission saves block the POST and preserve the draft', async t => {
  const { ui, env, permission } = await workspace(t)
  permission.permissionPending('chat', true)
  ui.draft.value = '计划'
  await ui.sendPlanned()
  // 只统计实际发送的任务创建请求。
  assert.equal(env.calls.filter(call => call.path.endsWith('/task-runs')).length, 0)
  assert.equal(ui.draft.value, '计划')
  assert.match(env.toasts[0], /权限设置/)
})

// 验证创建成功但历史读取失败时仍可显示进度、显式停止，双击仅创建一次。
test('successful creation survives history failure with a progress card and explicit stop; double clicks create once', async t => {
  const { ui, env } = await workspace(t)
  const accepted = deferred()
  // 暂缓创建结果以模拟用户重复点击。
  env.start = () => accepted.promise
  // 模拟任务已接受但历史暂时无法读取。
  env.read = async () => { throw new Error('历史暂不可读') }
  ui.draft.value = '计划'
  const submit = ui.sendPlanned()
  await ui.sendPlanned()
  // 只核对任务创建请求次数。
  assert.equal(env.calls.filter(call => call.path.endsWith('/task-runs')).length, 1)
  accepted.resolve(task({ status: 'running', revision: 3, event_sequence: 4 }))
  await submit
  assert.equal(ui.fallbackPlan.value.id, 'task')
  assert.equal(ui.activeFallbackPlan.value.id, 'task')
  assert.equal(ui.busy.value, true)
  assert.equal(ui.draft.value, '')
  await ui.stopGeneration()
  // 只核对针对该运行显式发出的取消请求。
  assert.equal(env.calls.filter(call => call.path === '/task-runs/task/cancel').length, 1)
  assert.equal(ui.fallbackPlan.value.status, 'cancelled')
  assert.equal(ui.activeFallbackPlan.value, null)
})

// 验证离开会话后隔离迟到的创建与历史响应，返回时保留未确认请求标识。
test('navigation isolates late create and history responses and preserves the uncertain identity on return', async t => {
  const { ui, env } = await workspace(t)
  env.pages = { 1: [] }; env.total = 0
  const accepted = deferred()
  // 暂缓创建响应直到用户导航到其他会话。
  env.start = () => accepted.promise
  ui.draft.value = '原会话计划'
  const submit = ui.sendPlanned()
  // 提取导航前首次创建请求的标识。
  const firstId = env.calls.find(call => call.path.endsWith('/task-runs')).body.client_request_id
  await env.navigate('other')
  ui.draft.value = '另一会话草稿'
  accepted.resolve(task({ status: 'running' }))
  await submit
  assert.equal(ui.draft.value, '另一会话草稿')
  assert.equal(ui.submittedPlan.value, null)
  assert.equal(ui.fallbackPlan.value, null)
  await env.navigate('chat')
  ui.draft.value = '原会话计划'
  // 模拟返回原会话后收到运行中结果。
  env.start = async () => task({ status: 'running' })
  await ui.sendPlanned()
  // 统计导航与恢复期间发出的任务创建请求。
  assert.equal(env.calls.filter(call => call.path.endsWith('/task-runs')).at(-1).body.client_request_id, firstId)
  const oldHistory = deferred()
  // 单独推迟旧会话的历史读取，模拟用户离开后才返回。
  env.read = path => path.includes('/messages') ? oldHistory.promise : env.conversation
  const refresh = ui.load(true, true)
  ui.cancelLocal(); env.route.params.id = 'third'; ui.messages.value = [message('third-message', 1)]
  oldHistory.resolve({ items: [message('old-response', 1)], total: 1 })
  await refresh
  // 按消息标识核对新会话的实际内容。
  assert.deepEqual(ui.messages.value.map(row => row.id), ['third-message'])
})

// 验证新会话中的计划提交失败后仍保存移交的草稿。
test('new-conversation Plan failures retain the handed-off draft', async t => {
  const { ui, env } = await workspace(t)
  env.route.params.id = undefined; env.route.fullPath = '/'
  env.pages = { 1: [] }; env.total = 0
  // 模拟新会话首次创建计划时响应丢失。
  env.start = async () => { throw new Error('响应丢失') }
  ui.draft.value = '新会话计划'
  await ui.sendPlanned()
  assert.equal(env.route.params.id, 'new-chat')
  assert.equal(ui.draft.value, '新会话计划')
  // 筛出计划创建请求以核对实际发出的次数。
  assert.equal(env.calls.filter(call => call.path.endsWith('/task-runs')).length, 1)
})

const codeChoice = { label: '沙箱编程', selection: { kind: 'tool', key: 'sandbox_code' }, codeMode: 'requested' }
const codeFiles = [{ id: 'one', name: '海试.csv', size_bytes: 60, status: 'ready' }, { id: 'two', name: '人员.xlsx', size_bytes: 890, status: 'ready' }]
test('reusing code attachments does not replay unknown executions or inherit previous approval', async t => {
  const { ui, env } = await workspace(t)
  env.pages = { 1: [] }; env.total = 0; env.conversation.chat_mode = 'ask'
  await ui.load()
  const user = message('user', 1, { role: 'user', run: { task_run_id: 'task' }, attachments: codeFiles })
  ui.taskChanged(task({ code: { unknown: true, mode: 'propose' }, status: 'failed' }))
  await ui.reusePlanFiles(user)
  assert.equal(ui.draft.value, '')
  assert.match(env.toasts.at(-1), /核查/)
  const checks = [{ name: 'summary.xlsx', rows: 0, columns: 2 }, { name: 'chart.png' }]
  ui.taskChanged(task({ revision: 4, code: { unknown: false, mode: 'propose', approval: 'task', checks } }))
  await ui.reusePlanFiles(user)
  assert.equal(ui.codeChoice.value.codeMode, 'propose')
  assert.equal(ui.codeChoice.value.approval, undefined)
  assert.deepEqual(ui.codeChoice.value.codeChecks, checks)
  ui.codeChoice.value.codeChecks[0].rows = 3
  assert.equal(checks[0].rows, 0)
  assert.deepEqual(ui.attachments.value, codeFiles)
  assert.equal(env.calls.some(c => c.path.endsWith('/task-runs') || c.path === '/runs'), false)
})
test('first Ask submission in code mode retains both attachments and the request ID on failure, with no generic tool or SSE fallback', async t => {
  const { ui, env } = await workspace(t)
  env.route.params.id = undefined; env.route.fullPath = '/'
  env.pages = { 1: [] }; env.total = 0
  env.conversation.id = 'new-chat'; env.conversation.chat_mode = 'ask'
  env.start = async () => { throw new Error('响应丢失') }
  ui.models.value = [{ id: 'model', is_available: true }]
  ui.draft.value = '关联表格并生成趋势图'
  ui.attachments.value = codeFiles
  ui.chooseCapability(codeChoice)
  await ui.save()
  assert.equal(env.route.params.id, 'new-chat')
  assert.equal(ui.draft.value, '关联表格并生成趋势图')
  assert.deepEqual(ui.attachments.value, codeFiles)
  assert.equal(ui.codeChoice.value?.codeMode, 'requested')
  await ui.save()
  ui.codeChoice.value.codeMode = 'propose'
  env.start = async () => task({ conversation_id: 'new-chat', status: 'running' })
  await ui.save()
  const posts = env.calls.filter(c => c.path.endsWith('/task-runs')).map(c => c.body)
  assert.equal(posts.length, 3, JSON.stringify(env.toasts))
  const [first, retry, changed] = posts
  assert.equal(first.code_mode, 'requested')
  assert.equal(first.code_checks, undefined)
  assert.deepEqual(first.attachment_ids, ['one', 'two'])
  assert.equal(first.selection, undefined)
  assert.deepEqual(first, retry)
  assert.equal(changed.code_mode, 'propose')
  assert.notEqual(first.client_request_id, changed.client_request_id)
  assert.equal(env.calls.some(c => c.path === '/runs'), false)
  assert.equal(ui.turnChoice.value, undefined)
})

test('first code submission preserves explicit file checks, blocks duplicates and changes identity only for effective edits', async t => {
  const { ui, env } = await workspace(t)
  env.route.params.id = undefined; env.route.fullPath = '/'
  env.pages = { 1: [] }; env.total = 0
  env.conversation.id = 'new-chat'; env.conversation.chat_mode = 'ask'
  env.start = async () => { throw new Error('响应丢失') }
  ui.models.value = [{ id: 'model', is_available: true }]
  ui.draft.value = '生成汇总和趋势图'
  ui.attachments.value = codeFiles
  ui.chooseCapability({ ...codeChoice, codeChecks: [{ name: 'summary.xlsx', rows: '1', columns: '1' }, { name: 'SUMMARY.xlsx' }] })
  await ui.save()
  assert.match(env.toasts.at(-1), /同名/)
  assert.equal(env.route.params.id, undefined)
  ui.codeChoice.value.codeChecks[1].name = 'chart.png'
  await ui.save()
  assert.equal(env.route.params.id, 'new-chat')
  assert.equal(ui.codeChoice.value.codeChecks.length, 2)
  ui.codeChoice.value.codeChecks[0].rows = '01'
  await ui.save()
  ui.codeChoice.value.codeChecks[0].rows = '0'
  await ui.save()
  const [first, retry, changed] = env.calls.filter(c => c.path.endsWith('/task-runs')).map(c => c.body)
  assert.deepEqual(first.code_checks, [{ name: 'summary.xlsx', rows: 1, columns: 1 }, { name: 'chart.png' }])
  assert.deepEqual(first, retry)
  assert.equal(changed.code_checks[0].rows, 0)
  assert.notEqual(first.client_request_id, changed.client_request_id)
})

test('a code draft with an incompatible attachment or moved to a project never posts any run', async t => {
  const { ui, env } = await workspace(t)
  env.pages = { 1: [] }; env.total = 0
  await ui.load()
  ui.models.value = [{ id: 'model', is_available: true }]
  ui.draft.value = '生成统计结果'
  ui.chooseCapability(codeChoice)
  ui.attachments.value = [{ ...codeFiles[0], name: '材料.pdf' }]
  await ui.save()
  assert.match(env.toasts.at(-1), /仅支持 CSV/)
  ui.attachments.value = codeFiles
  env.conversation.project_workspace_id = 'A'
  await ui.load()
  await ui.save()
  assert.match(env.toasts.at(-1), /个人会话/)
  assert.equal(env.calls.some(c => c.path.endsWith('/task-runs') || c.path === '/runs'), false)
})

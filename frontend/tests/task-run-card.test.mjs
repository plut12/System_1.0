// 验证任务卡片在轮询、重试和停止时保留用户输入，并仅按服务端结果更新状态。
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { test } from 'node:test'
import ts from 'typescript'

// 将组件测试源码编码成独立模块地址。
const url = source => `data:text/javascript;base64,${Buffer.from(source).toString('base64')}`
// 将卡片依赖的 TypeScript 转译为 ES 模块。
const transpile = source => ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 } }).outputText
// 构造含修订、事件序号和失败阶段的任务运行。
const fixture = extra => ({ id: 'run', revision: 3, event_sequence: 7, status: 'failed', stage: 'deciding', rounds: 6, round_limit: 32,
  last_error_code: 'TASK_CONTEXT_TOO_LARGE', last_error_message: '任务执行未完成', can_retry: true, retry_mode: 'compact',
  actions: [], events: [], state: { tasks: [{ id: 'draft', title: '形成调研报告', status: 'running' }], artifacts: [],
    runtime: { version: 2, phase: 'executing', current_task_id: 'draft' } }, ...extra })

// 构造可控制接口响应、定时器及事件的任务卡片测试环境。
async function card(t) {
  const calls = [], emitted = [], errors = [], scheduled = []
  globalThis.__taskCardProps = { runId: 'run' }
  // 记录任务卡片向父组件发出的事件。
  globalThis.__taskCardEmit = (...args) => emitted.push(args)
  // 收集卡片展示的错误消息。
  globalThis.__taskCardError = message => errors.push(message)
  // 保留待执行的定时回调，供测试显式触发轮询。
  globalThis.__taskCardTimer = callback => { scheduled.push(callback); return scheduled.length }
  // 将模拟接口保持待定，以便反转响应顺序或模拟失败。
  globalThis.__taskCardApi = (method, ...args) => new Promise((resolve, reject) => calls.push({ method, args, resolve, reject }))
  // 删除本用例注入的卡片测试接口。
  t.after(() => { for (const key of ['Props', 'Emit', 'Error', 'Timer', 'Api']) delete globalThis[`__taskCard${key}`] })
  const sfc = await readFile(new URL('../src/components/TaskRunCard.vue', import.meta.url), 'utf8')
  const source = sfc.match(/<script setup lang="ts">([\s\S]*?)<\/script>/)[1]
    .replace(/defineProps<[^\n]+>\(\)/, 'globalThis.__taskCardProps')
    .replace(/defineEmits<[^\n]+>\(\)/, 'globalThis.__taskCardEmit')
    + '\nconst setTimeout = globalThis.__taskCardTimer, clearTimeout = () => {}, requestAnimationFrame = () => {}'
    + '\nexport const controls = { run, failure, phase, currentTask, terminal, saving, note, answers, customAnswers, accept, control, respond, load, csvCanApprove, retryDeviceDelivery, ApiError, codeCanApprove, scope, displayedArtifacts, steps }'
  const execution = url(transpile(await readFile(new URL('../src/lib/execution.ts', import.meta.url), 'utf8')))
  const codeTasks = url(transpile(await readFile(new URL('../src/lib/codeTasks.ts', import.meta.url), 'utf8')))
  const feishuConnector = url(transpile(await readFile(new URL('../src/lib/feishuConnector.ts', import.meta.url), 'utf8')))
  const vue = url(`export { computed, nextTick, ref } from '${import.meta.resolve('vue')}'; export const watch = () => {}; export const onUnmounted = () => {}; export const inject = () => undefined`)
  const naive = url('export const useMessage = () => ({error: message => globalThis.__taskCardError(message)})')
  // 生成调用统一测试接口的具名模块导出。
  const api = url(['cancelTask', 'getTask', 'reconcileSandbox', 'respondTask', 'retryTask', 'retrySandboxDelivery'].map(name => `export const ${name} = (...args) => globalThis.__taskCardApi('${name}', ...args)`).join(';'))
  const client = url("export class ApiError extends Error {}; export const api = (...args) => globalThis.__taskCardApi('api', ...args)")
  const code = transpile(source).replace("from '../api/client'", `from '${client}'`).replace("from 'vue'", `from '${vue}'`).replace("from 'naive-ui'", `from '${naive}'`)
    .replace("from '../stores/auth'", `from '${url('export const useAuth = () => ({can: () => false})')}'`)
    .replace("from '../api/tasks'", `from '${api}'`).replace("from '../lib/execution'", `from '${execution}'`)
    .replace("from '../api/integrations'", `from '${url("export const listIntegrations = () => globalThis.__taskCardApi('listIntegrations')")}'`)
    .replace("from '../lib/codeTasks'", `from '${codeTasks}'`)
    .replace("from '../lib/feishuConnector'", `from '${feishuConnector}'`)
  // 每个用例使用独立的组件状态，复用真实脚本与异步控制逻辑。
  const { controls: ui } = await import(url(code + `\n// ${t.name}`))
  return { ui, calls, emitted, errors, scheduled }
}

// 验证紧凑重试在服务端成功前保留已保存的失败，重复点击不伪造进度。
test('compact retry keeps the saved failure until the API succeeds and duplicate clicks cannot create progress', async t => {
  const { ui, calls, errors, scheduled } = await card(t)
  const failed = fixture()
  ui.accept(failed)
  assert.equal(ui.terminal.value, true)
  assert.equal(ui.currentTask.value, '形成调研报告')
  assert.match(ui.failure.value.message, /上下文预算/)
  const attempt = ui.control(true)
  await ui.control(true)
  assert.equal(calls.length, 1)
  assert.equal(calls[0].method, 'retryTask')
  assert.deepEqual(calls[0].args, ['run'])
  assert.equal(ui.saving.value, true)
  assert.equal(ui.run.value.status, 'failed', 'a click alone must not mark the task as running')
  calls[0].reject(new Error('暂时无法恢复'))
  await attempt
  assert.equal(ui.run.value.status, 'failed')
  assert.deepEqual(errors, ['暂时无法恢复'])
  assert.equal(scheduled.length, 0)
  const retry = ui.control(true)
  calls[1].resolve(fixture({ status: 'running', revision: 4, event_sequence: 8, last_error_code: null, last_error_message: null }))
  await retry
  assert.equal(ui.run.value.status, 'running')
  assert.equal(ui.failure.value, undefined)
  assert.equal(ui.terminal.value, false)
  assert.equal(ui.phase.value, 'executing')
  assert.equal(scheduled.length, 1, 'resume polling only after the server accepts recovery')
})

// 验证常规轮询可更新阶段、保留审批回答并舍弃迟到的失败。
test('ordinary progress polling updates the phase without clearing approval answers and rejects stale failures', async t => {
  const { ui } = await card(t)
  const running = fixture({ status: 'running', last_error_code: null, last_error_message: null })
  ui.accept(running)
  ui.note.value = '保留我的调整意见'
  ui.answers.value = { scope: '沿海区域' }
  ui.customAnswers.value = { detail: '保留自由回答' }
  ui.accept({ ...running, event_sequence: 8, state: { ...running.state, runtime: { ...running.state.runtime, phase: 'reviewing' } } })
  assert.equal(ui.phase.value, 'reviewing')
  assert.equal(ui.note.value, '保留我的调整意见')
  assert.deepEqual(ui.answers.value, { scope: '沿海区域' })
  assert.deepEqual(ui.customAnswers.value, { detail: '保留自由回答' })
  ui.accept(fixture({ revision: 2, event_sequence: 6 }))
  assert.equal(ui.run.value.status, 'running')
  assert.equal(ui.phase.value, 'reviewing')
  assert.equal(ui.failure.value, undefined)
  ui.accept({ ...running, revision: 4, event_sequence: 9 })
  assert.equal(ui.note.value, '')
  assert.deepEqual(ui.answers.value, {})
})

// 验证停止使用显式取消接口，运行必须收到服务端结果才结束。
test('stopping still uses the explicit cancel endpoint and only a server result ends the run', async t => {
  const { ui, calls } = await card(t)
  const running = fixture({ status: 'running', last_error_code: null, last_error_message: null })
  ui.accept(running)
  const cancel = ui.control()
  assert.equal(calls[0].method, 'cancelTask')
  assert.equal(ui.terminal.value, false)
  calls[0].resolve({ ...running, status: 'cancelled', revision: 4, event_sequence: 8 })
  await cancel
  assert.equal(ui.terminal.value, true)
  assert.equal(ui.run.value.status, 'cancelled')
  assert.equal(ui.failure.value, undefined)
})

function csvApproval(digest, revision = 3) {
  return fixture({ status: 'waiting_tool', revision, state: { tasks: [], artifacts: [], pending: {
    name: 'csv_statistics', confirmation_digest: digest, allowed_decisions: ['allow_once', 'deny'],
    arguments: { name: '海试.csv', source_kind: 'attachment', delivery_mode: 'server_only' },
  } } })
}

function codeApproval(step = false) {
  const sha256 = 'c'.repeat(64)
  const code = { mode: 'requested', approval: step ? 'step' : 'pending', runs: 0, elapsed_ms: 0,
    unknown: false, max_runs: 8, max_seconds: 240, versions: step ? [{ version: 2, sha256, bytes: 24, added: 1, removed: 0 }] : [] }
  const pending = { name: step ? 'run_python' : 'sandbox_code', confirmation_digest: 'd'.repeat(64),
    allowed_decisions: step ? ['allow_once', 'deny'] : ['allow_code_task', 'allow_code_step', 'deny'],
    arguments: { model: 'test', model_visibility: '仅结构', inputs: [{ name: '海试.csv', alias: 'input_1.csv', size_bytes: 9, sha256 }],
      outputs: ['XLSX', 'PNG'], max_outputs: 5, network: 'none', max_runs: 8, max_seconds: 240, step_seconds: 60, expires_minutes: 15,
      ...(step ? { version: 2, sha256 } : {}) } }
  return fixture({ status: 'waiting_tool', code, state: { tasks: [], artifacts: [], pending } })
}

test('code approval sends only the chosen grant and digest, never a generic tool grant or stale approval', async t => {
  const { ui, calls } = await card(t)
  const request = codeApproval()
  ui.accept(request)
  assert.equal(ui.codeCanApprove('allow_code_task'), true)
  assert.equal(ui.codeCanApprove('allow_code_step'), true)
  await ui.respond('allow_once')
  await ui.respond('allow_run')
  assert.equal(calls.length, 0)
  const submit = ui.respond('allow_code_task')
  assert.deepEqual(calls[0].args[1], { revision: 3, decision: 'allow_code_task', confirmation_digest: 'd'.repeat(64), text: '', answers: {} })
  calls[0].reject(Object.assign(new ui.ApiError('权限已变更'), { status: 409 }))
  await new Promise(resolve => setImmediate(resolve))
  calls[1].resolve(request)
  await submit
  assert.equal(ui.codeCanApprove('allow_code_step'), false)
  ui.accept({ ...request, revision: 4 })
  const step = ui.respond('allow_code_step')
  assert.equal(calls[2].args[1].decision, 'allow_code_step')
  calls[2].resolve({ ...codeApproval(true), revision: 5 })
  await step
  assert.equal(ui.codeCanApprove('allow_once'), true)
  assert.equal(ui.codeCanApprove('allow_code_task'), false)
})

test('each code execution must match a visible version and a complete scope before approval', async t => {
  const { ui, calls } = await card(t)
  const request = codeApproval(true)
  ui.accept(request)
  assert.equal(ui.scope.value.version, 2)
  for (const change of [{ network: 'public' }, { model_visibility: '' }, { version: 1 }, { sha256: 'b'.repeat(64) }]) {
    const bad = structuredClone(request)
    Object.assign(bad.state.pending.arguments, change)
    ui.accept(bad)
    await ui.respond('allow_once')
    assert.equal(calls.length, 0)
  }
  const deny = ui.respond('deny')
  assert.equal(calls[0].args[1].decision, 'deny')
  calls[0].resolve(fixture({ status: 'cancelled' }))
  await deny
})

test('an approval can only grant the explicit file requirements bound to the task', async t => {
  const { ui } = await card(t)
  const request = codeApproval()
  request.code.checks = [{ name: 'summary.xlsx', rows: 1, columns: 1 }, { name: 'chart.png' }]
  ui.accept(request)
  assert.equal(ui.codeCanApprove('allow_code_task'), false)
  const valid = structuredClone(request)
  valid.state.pending.arguments.checks = structuredClone(request.code.checks)
  ui.accept(valid)
  assert.deepEqual(ui.scope.value.checks, request.code.checks)
  assert.equal(ui.codeCanApprove('allow_code_task'), true)
  const mismatch = structuredClone(valid)
  mismatch.state.pending.arguments.checks[0].rows = 0
  ui.accept(mismatch)
  assert.equal(ui.codeCanApprove('allow_code_step'), false)
  const failed = structuredClone(valid)
  failed.status = 'running'
  failed.actions.push({ id: 'v1', name: 'run_python', status: 'failed', arguments: { version: 1 }, result: {
    code: 'CODE_EXPECTATION_MISMATCH', inspected: [
      { slot: 'summary.xlsx', metrics: { rows: 0, columns: 1, sample: 'private-marker' } },
      { slot: 'unrequested.csv', metrics: { rows: 12 } },
    ],
  } })
  ui.accept(failed)
  assert.match(ui.steps.value[0].description, /summary.xlsx 实测 0 行数据，1 列/)
  assert.doesNotMatch(JSON.stringify(ui.steps.value), /private-marker|unrequested/)
})

test('a clarification only submits the answer, and execution requires another explicit script decision', async t => {
  const { ui, calls } = await card(t)
  const question = codeApproval()
  question.status = 'waiting_input'
  question.state.pending = { questions: [{ id: 'clarify', text: '按什么口径统计？', options: [], multiple: false }] }
  ui.accept(question)
  await ui.respond('answer')
  await ui.respond('allow_code_task')
  assert.equal(calls.length, 0)
  ui.customAnswers.value.clarify = '按月汇总'
  const answer = ui.respond('answer')
  assert.deepEqual(calls[0].args[1], { revision: 3, decision: 'answer', text: '', answers: { clarify: '按月汇总' } })
  calls[0].resolve({ ...codeApproval(), revision: 4 })
  await answer
  assert.equal(calls.length, 1)
  ui.accept({ ...codeApproval(true), revision: 5 })
  const approve = ui.respond('allow_once')
  assert.deepEqual(calls[1].args[1], { revision: 5, decision: 'allow_once', text: '', answers: {}, confirmation_digest: 'd'.repeat(64) })
  calls[1].resolve(fixture({ status: 'queued', revision: 6 }))
  await approve
})

test('code tasks never expose intermediate artifacts or raw action bodies and cannot rerun unknown outcomes', async t => {
  const { ui, calls, emitted } = await card(t)
  const request = codeApproval(true)
  request.state.artifacts = [{ id: 'tmp' }, { id: 'xlsx' }, { id: 'png' }]
  request.state.final_file_ids = ['xlsx', 'png']
  request.actions.push({ id: 'exec', name: 'run_python', status: 'completed',
    arguments: { source: 'private-marker' }, result: { version: 2, output: 'private-marker' } })
  ui.accept(request)
  assert.deepEqual(ui.displayedArtifacts.value, [])
  assert.ok(!JSON.stringify(ui.steps.value).includes('private-marker'))
  assert.match(ui.steps.value[0].description, /v2/)
  ui.accept({ ...request, status: 'failed', sandbox_reconcile: true, code: { ...request.code, unknown: true } })
  await ui.control(true)
  assert.equal(calls.length, 0)
  const check = ui.control('reconcile')
  assert.equal(calls[0].method, 'reconcileSandbox')
  calls[0].resolve({ ...request, status: 'failed', sandbox_reconcile: false })
  await check
  assert.equal(emitted.at(-1)[1].code.unknown, false)
  assert.deepEqual(ui.displayedArtifacts.value, [])
  ui.accept({ ...request, status: 'completed', revision: 4 })
  assert.deepEqual(ui.displayedArtifacts.value.map(file => file.id), ['xlsx', 'png'])
})

test('飞书 CLI 只允许单次授权，参数变化后刷新，未核对账号或命令时只能拒绝', async t => {
  const { ui, calls } = await card(t)
  const argv = ['calendar', '+agenda']
  const scope = { account_label: '测试成员', skill: 'lark-calendar', effect: 'read' }
  const pending = (args = argv, override = {}, revision = 3) => fixture({ status: 'waiting_tool', revision,
    state: { tasks: [], artifacts: [], pending: { name: 'lark_cli', arguments: { argv: args },
      authorization: { restricted: true, arguments_sha256: 'a'.repeat(64), scope, ...override } } } })
  for (const invalid of [
    pending([]), pending(['x', 1]), pending(argv, { scope: { ...scope, account_label: '' } }),
    pending(argv, { arguments_sha256: 'incorrect' }), pending(argv, { restricted: false }),
    pending(argv, { scope: { ...scope, skill: '' } }), pending(argv, { scope: { ...scope, effect: 'invalid' } }),
  ]) {
    ui.accept(invalid)
    await ui.respond('allow_once')
  }
  ui.accept(pending())
  await ui.respond('allow_run')
  assert.equal(calls.length, 0)
  const submit = ui.respond('allow_once')
  assert.deepEqual(calls[0].args[1], { revision: 3, decision: 'allow_once', confirmation_digest: 'a'.repeat(64), text: '', answers: {} })
  calls[0].reject(Object.assign(new ui.ApiError('需要重新核对操作'), { status: 409 }))
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(calls[1].method, 'getTask')
  calls[1].resolve(pending())
  await submit
  await ui.respond('allow_once')
  assert.equal(calls.length, 2)
  ui.accept(pending(['calendar', '+create'], { arguments_sha256: 'b'.repeat(64), scope: { ...scope, effect: 'write' } }, 4))
  const deny = ui.respond('deny')
  assert.equal(calls[2].args[1].decision, 'deny')
  assert.equal(calls[2].args[1].confirmation_digest, 'b'.repeat(64))
  calls[2].resolve(fixture({ status: 'cancelled', revision: 5 }))
  await deny
})

test('飞书缺少发送授权时不能直接批准，补权限或刷新也不自动发送', async t => {
  const { ui, calls } = await card(t)
  const scope = { skill: 'lark-im', account_label: '演示', effect: 'write', risk: 'write' }
  const pending = { name: 'lark_cli', authorization: { restricted: true, arguments_sha256: 'c'.repeat(64), scope },
    allowed_decisions: ['allow_once', 'deny'], arguments: { argv: ['im', '+messages-send', '--user-id', 'me', '--text', '示例'] } }
  const current = grant => fixture({ status: 'waiting_tool', state: {
    tasks: [], artifacts: [], pending: { ...pending, send_grant: grant } } })
  ui.accept(current({ connection_id: 'current', scopes: ['im:message.send_as_user'] }))
  await ui.respond('allow_once')
  assert.equal(calls.length, 0)
  ui.accept(current(undefined))
  assert.equal(calls.length, 0)
  const confirmation = ui.respond('allow_once')
  assert.equal(calls[0].method, 'respondTask')
  calls[0].resolve(fixture({ status: 'queued', revision: 4 }))
  await confirmation
})

test('飞书检索只批准当前参数，禁止沿用或整轮授权', async t => {
  const { ui, calls } = await card(t)
  const digest = 'e'.repeat(64)
  const pending = { name: 'web_search', arguments: { source: 'github', query: 'AI', days: 7, limit: 5 },
    confirmation_digest: digest, allowed_decisions: ['allow_once', 'deny'],
    authorization: { restricted: true, arguments_sha256: digest,
      scope: { kind: 'feishu_search', source: 'github', date_window: ['2026-12-08', '2026-12-14'] } } }
  const request = value => fixture({ status: 'waiting_tool', revision: 3, state: { tasks: [], artifacts: [], pending: value } })
  for (const bad of [{ confirmation_digest: 'f'.repeat(64) }, { arguments: { ...pending.arguments, source: 'crossref' } },
    { authorization: { ...pending.authorization, restricted: false } }, { allowed_decisions: ['allow_run'] }]) {
    ui.accept(request({ ...pending, ...bad }))
    await ui.respond('allow_once')
  }
  ui.accept(request(pending))
  await ui.respond('allow_run')
  assert.equal(calls.length, 0)
  const approve = ui.respond('allow_once')
  assert.equal(calls[0].args[1].confirmation_digest, digest)
  calls[0].resolve(fixture({ status: 'queued', revision: 4 }))
  await approve
})

test('CSV approves only the visible digest once, and refreshes a changed scope before accepting another approval', async t => {
  const { ui, calls, errors } = await card(t)
  const first = 'a'.repeat(64), second = 'b'.repeat(64)
  ui.accept(csvApproval(undefined))
  await ui.respond('allow_once')
  assert.equal(calls.length, 0)
  ui.accept(csvApproval(first))
  await ui.respond('allow_run')
  assert.equal(calls.length, 0)
  const submit = ui.respond('allow_once')
  assert.deepEqual(calls[0].args[1], { revision: 3, decision: 'allow_once', confirmation_digest: first, text: '', answers: {} })
  calls[0].reject(Object.assign(new ui.ApiError('请重新核对范围'), { status: 409, code: 'SANDBOX_CONFIRMATION_CHANGED' }))
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(ui.csvCanApprove.value, false)
  assert.equal(calls[1].method, 'getTask')
  calls[1].resolve(csvApproval(second, 4))
  await submit
  assert.equal(calls.length, 2, 'refresh must not retry approval')
  assert.deepEqual(errors, ['请重新核对范围'])
  assert.equal(ui.csvCanApprove.value, true)
  const deny = ui.respond('deny')
  assert.equal(calls[2].args[1].confirmation_digest, second)
  calls[2].resolve(fixture({ status: 'cancelled', revision: 5 }))
  await deny
})

test('completed CSV polls for actual device or cleanup receipts, and stops polling when both settle', async t => {
  const { ui, calls, scheduled } = await card(t)
  const completed = fixture({ status: 'completed', sandbox: { generation: 1, phase: 'published',
    delivery_status: 'pending', cleanup_status: 'cleaned' } })
  const first = ui.load()
  calls[0].resolve(completed)
  await first
  assert.equal(scheduled.length, 1)
  const next = scheduled[0]()
  calls[1].resolve({ ...completed, sandbox: { ...completed.sandbox, delivery_status: 'conflict', actual_path: '统计摘要-副本.csv' } })
  await next
  assert.equal(ui.run.value.sandbox.actual_path, '统计摘要-副本.csv')
  assert.equal(scheduled.length, 1)
})

test('device retry requeues only the original job and published CSV digest, while uncertain delivery is read-only', async t => {
  const { ui, calls, scheduled } = await card(t)
  const sha256 = 'c'.repeat(64)
  const completed = fixture({ status: 'completed', state: { tasks: [], final_file_ids: ['output'],
    artifacts: [{ id: 'output', sha256 }] }, actions: [{ id: 'output', name: 'csv_statistics', status: 'completed' }],
    sandbox: { phase: 'published', delivery_status: 'failed', cleanup_status: 'cleaned',
      can_retry_delivery: true, delivery_job_id: 'original-job' } })
  for (const run of [
    { ...completed, sandbox: { ...completed.sandbox, error_code: 'DELIVERY_UNCERTAIN' } },
    { ...completed, sandbox: { ...completed.sandbox, can_retry_delivery: false } },
    { ...completed, state: { ...completed.state, final_file_ids: [] } },
    { ...completed, state: { ...completed.state, artifacts: [{ id: 'other', sha256 }] } },
  ]) {
    ui.accept(run)
    await ui.retryDeviceDelivery()
  }
  assert.equal(calls.length, 0)
  ui.accept(completed)
  const oldRead = ui.load()
  const click = ui.retryDeviceDelivery()
  await ui.retryDeviceDelivery()
  assert.equal(calls.length, 2)
  assert.equal(calls[1].method, 'retrySandboxDelivery')
  assert.deepEqual(calls[1].args, ['run', 'original-job', sha256])
  assert.equal(ui.run.value.sandbox.delivery_status, 'failed')
  calls[1].resolve({ ...completed, sandbox: { ...completed.sandbox, delivery_status: 'pending', can_retry_delivery: false } })
  await click
  calls[0].resolve(completed)
  await oldRead
  assert.equal(ui.run.value.status, 'completed')
  assert.equal(ui.run.value.sandbox.delivery_status, 'pending')
  assert.equal(scheduled.length, 1)
})

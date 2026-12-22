// 将不同运行状态和事件输入展示逻辑，核对进度、工具证据、用量与失败提示。
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { test } from 'node:test'
import ts from 'typescript'

const source = await readFile(new URL('../src/lib/execution.ts', import.meta.url), 'utf8')
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 } })
const { executionState, mergeChatStatus, chatStatusLabel, chatExecutionSteps, taskExecutionSteps, taskCurrentLabel,
  taskPhase, taskCurrentTask, taskContextSummary, taskFailure, taskRetryLabel, taskModelSummary, agentExecutionSteps } =
  await import(`data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`)
// 构造可覆盖字段的流式助手消息。
const message = extra => ({ id: 'a', role: 'assistant', status: 'streaming', content: '', attachments: [], ...extra })
// 构造含动作、事件及产物列表的任务运行。
const task = extra => ({ id: 'run', status: 'running', actions: [], events: [], state: { artifacts: [] }, ...extra })

test('GitHub results show trusted repository PR links and preserve incomplete pagination', () => {
  const pr = { number: 9, url: 'https://github.com/team/infra/pull/9', title: '优化部署', author: 'dev' }
  const summary = { repository: 'team/infra', ...pr, additions: 15, deletions: 6, changed_files: 2 }
  const items = [pr, { ...pr, url: 'https://other.invalid/' }, { ...pr, number: 10 }]
  const [list, detail] = taskExecutionSteps(task({ actions: [
    { id: 'a', name: 'github_list_open_prs', status: 'completed', result: { items, repository: 'team/infra', page: 1, has_more: true } },
    { id: 'b', name: 'github_get_pr_summary', status: 'completed', result: summary },
  ] }))
  assert.match(list.description, /还有更多/)
  assert.deepEqual(list.sources, [{ href: pr.url, title: '#9 优化部署', note: 'dev' }])
  assert.match(detail.sources[0].note, /2 个文件，\+15 \/ −6/)
})

// 验证搜索耗尽后可转入基于已有来源的写作。
test('exhausted search run offers writing from existing sources', () => {
  assert.equal(taskRetryLabel(task({ can_retry: true, retry_mode: 'synthesize' })), '基于已检索资料继续写作')
})

// 验证收到正文后及时替换检索或等待提示。
test('received content immediately replaces retrieval or waiting status', () => {
  const row = message({ content: '首段回答', run: { phase: { key: 'retrieval', message: '正在检索' }, first_content_ms: 250 } })
  assert.equal(chatStatusLabel(row), '正在输出回答')
  assert.equal(chatExecutionSteps(row).at(-1).state, 'running')
  assert.equal(chatStatusLabel({ ...row, status: 'cancelled' }), '已停止生成')
  assert.equal(chatStatusLabel(message({ run: { phase: { key: 'memory', message: '上下文已准备' } } })), '等待模型响应')
})

// 验证原子合并运行元数据，保留先前已收到的证据。
test('status metadata merges atomically and does not lose previous evidence', () => {
  const memory = { memory_ids: [], summary_version: null }, rag = { evidence_count: 0 }, skill = { name: '审校' }
  const run = mergeChatStatus({ model_name: 'selected', first_content_ms: 10 }, { type: 'status', phase: 'memory', message: '上下文已准备', memory, rag, skill })
  assert.equal(run.model_name, 'selected'); assert.equal(run.memory, memory); assert.equal(run.rag, rag); assert.equal(run.skill, skill)
  const next = mergeChatStatus(run, { type: 'status', phase: 'retrieval', message: '检索中' })
  assert.equal(next.memory, memory); assert.equal(next.first_content_ms, 10); assert.equal(next.retrieval_status, '检索中')
})

// 验证上下文与工具证据缺失时不会凭空显示执行步骤。
test('absent context and tool evidence does not fabricate execution steps', () => {
  // 提取步骤标识，核对只展示有依据的阶段。
  assert.deepEqual(chatExecutionSteps(message({})).map(step => step.id), ['received', 'answer'])
  assert.deepEqual(taskExecutionSteps(task({})), [])
  const rows = chatExecutionSteps(message({ run: { phase: { key: 'retrieval', message: '检索中' } } }))
  // 定位检索步骤以检查对应证据。
  assert.equal(rows.find(step => step.id === 'retrieval').state, 'running')
  assert.equal(rows.at(-1).state, 'pending')
})

// 验证取消或失败后清除执行指示，且不会暗示成功。
test('cancelled and failed runs cannot keep stale executing indicators or imply success', () => {
  assert.equal(executionState('running', 'cancelled'), 'cancelled')
  assert.equal(executionState('running', 'failed'), 'failed')
  assert.equal(executionState('running', 'completed'), 'pending')
  assert.equal(executionState('completed', 'failed'), 'completed')
  assert.equal(executionState('denied', 'completed'), 'denied')
  assert.equal(chatExecutionSteps(message({ status: 'cancelled' })).at(-1).state, 'cancelled')
})

// 验证按动作标识显示工具详情，只关联本次运行中存在的产物。
test('tool details use action IDs and only link artifacts present in the run', () => {
  const file = { id: 'file-real', name: '交付.md', status: 'ready', size_bytes: 20 }
  const action = { id: 'action-stable', name: 'save_markdown', kind: 'tool', status: 'completed', summary: '保存报告', arguments: { title: '报告' }, result: { content: '结果', file } }
  const run = task({ actions: [action], state: { artifacts: [file] } })
  const step = taskExecutionSteps(run)[0]
  assert.equal(step.id, action.id); assert.equal(step.file, file); assert.equal(step.content, '结果'); assert.equal(step.input.title, '报告')
  assert.equal(taskExecutionSteps({ ...run, state: { artifacts: [] } })[0].file, undefined)
})

// 验证工具待授权优先于旧进度，页面显示待审批动作。
test('waiting for tool permission takes priority over old progress and shows pending approval', () => {
  const run = task({ status: 'waiting_tool', actions: [{ id: 'permission', name: 'web_search', status: 'pending', result: {} }], events: [{ message: '旧步骤已完成' }] })
  assert.equal(taskCurrentLabel(run), '工具待许可')
  assert.equal(taskExecutionSteps(run)[0].state, 'waiting')
})

// 验证当前摘要采用最近的活动动作，避免显示旧事件。
test('current action summary follows the newest active action, not the newest old event', () => {
  const run = task({ actions: [{ id: 'old', name: 'read_file', status: 'completed', result: {} }, { id: 'new', name: 'reflect', status: 'running', result: {} }], events: [{ message: '历史状态' }] })
  assert.equal(taskCurrentLabel(run), '独立反思检查')
  assert.equal(taskCurrentLabel({ ...run, status: 'failed' }), '执行未完成')
})

// 验证专家执行阶段统一处理终态，同时保留服务端细节。
test('agent phases share terminal normalization and preserve server detail evidence', () => {
  const details = { history: [{ phase: 'export', message: '正在导出' }] }
  const steps = agentExecutionSteps({ status: 'cancelled', steps: [{ name: 'draft', label: '起草文稿', status: 'completed', details: {} }, { name: 'export', label: '导出文稿', status: 'running', details }] })
  assert.equal(steps[0].state, 'completed'); assert.equal(steps[1].state, 'cancelled'); assert.equal(steps[1].output, details)
})

// 验证新版阶段优先于决策提示，当前任务及动作均有实际依据。
test('v2 phases take precedence over deciding and show the actual current task without inventing an action', () => {
  const run = task({ stage: 'deciding', protocol_version: 2, state: { artifacts: [],
    runtime: { version: 2, phase: 'executing', current_task_id: 'second' },
    tasks: [{ id: 'first', title: '已完成资料检索', status: 'completed' }, { id: 'second', title: '撰写方案', status: 'running' }] },
    events: [{ message: '正在根据目标、计划和已执行结果选择下一步' }] })
  const original = structuredClone(run)
  assert.equal(taskPhase(run), 'executing')
  assert.equal(taskCurrentTask(run), '撰写方案')
  assert.equal(taskCurrentLabel(run), '执行阶段 · 撰写方案')
  assert.deepEqual(taskExecutionSteps(run), [], 'a runtime phase is not evidence of a real action')
  assert.deepEqual(run, original, 'presentation must not change persisted state')
  run.state.runtime.phase = 'reviewing'
  assert.equal(taskCurrentLabel(run), '审阅阶段 · 撰写方案')
  run.state.runtime = { version: 2, phase: 'planning' }
  run.state.tasks = []
  assert.equal(taskCurrentLabel(run), '规划阶段 · 正在制定或调整任务清单')
})

// 验证旧协议按已确认计划显示进度，缺少标识时不误选无关任务。
test('legacy decisions use confirmed plan state while missing task IDs cannot select an unrelated task', () => {
  const run = task({ stage: 'deciding', state: { artifacts: [], plan_version: 2, approved_version: 2,
    tasks: [{ id: 'pending', title: '不能猜测此项正在执行', status: 'pending' }] } })
  assert.equal(taskPhase(run), 'executing')
  assert.equal(taskCurrentTask(run), undefined)
  assert.equal(taskCurrentLabel(run), '执行阶段 · 正在协调任务执行')
  assert.equal(taskPhase({ ...run, state: { ...run.state, approved_version: 1 } }), 'planning')
  assert.equal(taskPhase({ ...run, stage: 'reflect' }), 'reviewing')
  assert.equal(taskPhase({ ...run, stage: 'unknown' }), undefined)
  const runtime = { version: 2, phase: 'executing', current_task_id: 'removed' }
  assert.equal(taskCurrentTask({ ...run, state: { ...run.state, runtime, tasks: [{ id: 'other', title: '另一项', status: 'running' }] } }), undefined)
  assert.equal(taskCurrentTask({ ...run, state: { ...run.state, runtime: { version: 2, phase: 'reviewing' }, tasks: [{ id: 'old', title: '旧清单项', status: 'running' }] } }), undefined)
  assert.equal(taskCurrentLabel({ ...run, status: 'failed' }), '执行未完成')
  assert.equal(taskCurrentLabel({ ...run, status: 'waiting_plan' }), '计划待确认')
})

// 验证上下文故障显示具体原因、错误码与可公开预算字段。
test('context failures show a useful reason, exact error code and public budget metadata only', () => {
  const context = { budget_tokens: 12000, estimated_tokens: 18500, compacted: true, omitted_observations: 6, omitted_sources: 3 }
  const run = task({ status: 'failed', last_error_code: 'TASK_CONTEXT_TOO_LARGE', last_error_message: '任务执行未完成',
    retry_mode: 'compact', state: { artifacts: [], runtime: { version: 2, phase: 'executing', context },
      raw_response: 'PRIVATE MODEL RESPONSE', reasoning: 'PRIVATE REASONING' } })
  const details = taskFailure(run)
  assert.match(details.message, /超出了应用的上下文预算检查/)
  assert.equal(details.code, 'TASK_CONTEXT_TOO_LARGE')
  assert.equal(details.context, '上下文估算 18,500 / 预算 12,000 tokens · 已整理上下文 · 本次未带入 6 条观察记录、3 条来源')
  assert.ok(!JSON.stringify(details).includes('PRIVATE'))
  assert.equal(taskRetryLabel(run), '整理已有资料后重试')
  assert.equal(taskFailure({ ...run, status: 'running' }), undefined)
})

// 验证保守估算不会显示为实测词元数，优先展示后端给出的原因。
test('conservative input estimates do not claim actual model token usage and controlled backend reasons win', () => {
  const context = { budget_tokens: 12000, estimated_tokens: 11500, compacted: true,
    omitted_observations: 2, omitted_sources: 0, estimation: 'conservative_utf8_bytes' }
  const summary = taskContextSummary(context)
  assert.match(summary, /保守估算/)
  assert.ok(!summary.includes('tokens'))
  assert.match(summary, /UTF-8字节上界，非实际令牌数/)
  const run = task({ status: 'failed', last_error_code: 'TASK_CONTEXT_TOO_LARGE', last_error_message: '必要要求仍超过输入容量，需要调整范围。' })
  assert.equal(taskFailure(run).message, run.last_error_message)
})

// 验证实测词元与估算值分别展示，并保留可公开的失败阶段。
test('measured tokens and safe failure stages are separate from estimates', () => {
  assert.equal(taskModelSummary({ input_tokens: 2134, output_tokens: 268, first_content_ms: 1456, latency_ms: 10300 }),
    '实际输入 2,134 tokens · 输出 268 tokens · 首段 1.5 秒 · 用时 10.3 秒')
  assert.equal(taskModelSummary({ input_tokens: NaN, output_tokens: -1 }), undefined)
  assert.equal(taskModelSummary(undefined), undefined)
  const details = taskFailure(task({ status: 'failed', last_error_code: 'TASK_STORAGE_FAILED',
    last_error_message: '文件上传失败，已保留正文。', last_error_details: { stage: 'artifact_upload', raw: 'PRIVATE' } }))
  assert.equal(details.diagnostic, '失败阶段：文件上传')
  assert.ok(!JSON.stringify(details).includes('PRIVATE'))
})

// 验证输出失败显示真实阶段上限，并区分流式中断。
test('output failures show the actual phase cap and distinguish interrupted responses', () => {
  const run = task({ status: 'failed', last_error_code: 'AGENT_OUTPUT_TRUNCATED',
    last_error_message: '模型输出达到长度限制，请提高最大输出。',
    last_error_details: { model_phase: 'reviewing', max_output_tokens: 4096,
      output_tokens: 4096, finish_reason: 'length', raw_response: 'PRIVATE' } })
  const result = taskFailure(run)
  assert.match(result.message, /本阶段长度上限/)
  assert.ok(!result.message.includes('提高最大输出'))
  assert.match(result.diagnostic, /收尾协调/)
  assert.match(result.diagnostic, /本次输出上限：4096 tokens/)
  assert.match(result.diagnostic, /实际输出：4096 tokens/)
  assert.match(result.diagnostic, /结束原因：length/)
  assert.ok(!JSON.stringify(result).includes('PRIVATE'))
  const incomplete = taskFailure({ ...run, last_error_code: 'AGENT_RESPONSE_INCOMPLETE', last_error_details: {} })
  assert.match(incomplete.message, /响应在完成前中断/)
  assert.equal(incomplete.diagnostic, undefined)
})

// 验证旧运行缺少预算等数据时仍可展示故障并重试。
test('legacy failure and retry behavior remain usable without runtime or budget data', () => {
  const run = task({ status: 'failed', last_error_code: 'MODEL_RATE_LIMITED', last_error_message: '模型服务正在限流，请稍后重试。', retry_mode: 'retry' })
  assert.deepEqual(taskFailure(run), { code: 'MODEL_RATE_LIMITED', message: '模型服务正在限流，请稍后重试。', context: undefined })
  assert.equal(taskRetryLabel(run), '从检查点重试')
  assert.equal(taskRetryLabel({ ...run, retry_mode: 'finish' }), '基于现有资料继续收尾')
  assert.equal(taskContextSummary(undefined), undefined)
  assert.equal(taskContextSummary({ budget_tokens: 0, estimated_tokens: 10 }), undefined)
  assert.equal(taskContextSummary({ budget_tokens: 12000, estimated_tokens: NaN }), undefined)
  assert.equal(taskContextSummary({ budget_tokens: 12000, estimated_tokens: 0, compacted: false, omitted_observations: 0, omitted_sources: 0 }), '上下文估算 0 / 预算 12,000 tokens')
})

// 验证章节及组装动作保留真实结果，且工具名称便于阅读。
test('document section and assembly actions retain real results with readable tool names', () => {
  const run = task({ actions: [
    { id: 'section', name: 'write_document_section', kind: 'tool', status: 'completed', result: { section: 1 } },
    { id: 'assemble', name: 'assemble_document', kind: 'tool', status: 'running', result: {} },
  ] })
  // 提取步骤标题和状态以核对文稿动作的展示。
  assert.deepEqual(taskExecutionSteps(run).map(step => [step.title, step.state]), [['撰写文档章节', 'completed'], ['合并完整文稿', 'running']])
  assert.equal(taskCurrentLabel(run), '合并完整文稿')
})

// 验证规划事件按实际动作关联到相应阶段，正确展示用户决策、重试和执行结果。
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { test } from 'node:test'
import ts from 'typescript'

// 将任务时间线依赖的模块转译为可独立导入的地址。
const moduleUrl = async file => {
  const source = await readFile(new URL(file, import.meta.url), 'utf8')
  const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 } })
  return `data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`
}
const executionUrl = await moduleUrl('../src/lib/execution.ts')
const source = await readFile(new URL('../src/lib/task-events.ts', import.meta.url), 'utf8')
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 } })
const compiled = outputText.replace("'./execution'", JSON.stringify(executionUrl))
const { taskEventTrace } = await import(`data:text/javascript;base64,${Buffer.from(compiled).toString('base64')}`)
// 用给定事件、动作与产物构造运行快照。
const run = (events, actions = [], artifacts = []) => ({ events, actions, state: { artifacts } })

// 验证研究关闭与复用结果如实描述实际工作。
test('research closure and reused results describe the actual work', () => {
  const rows = taskEventTrace(run([
    { sequence: 1, type: 'research_closed', message: '已有资料进入写作' },
    { sequence: 2, type: 'action_finished', action_id: 'cached', name: 'web_search', status: 'completed' },
  ], [{ id: 'cached', kind: 'tool', name: 'web_search', status: 'completed', result: { cache_hit: true, items: [{ title: 'Paper' }] } }]))
  assert.equal(rows[0].label, '检索已结束')
  assert.match(rows[1].message, /复用已保存的 1 条结果，未再次联网/)
})

// 验证旧版的选择与启动提示分属不同阶段，无文案的完成也可见。
test('old selection and start summaries get distinct phases and message-less completion remains visible', () => {
  const file = { id: 'file-1', name: '规划初稿.md', status: 'ready' }
  const task = run([
    { sequence: 16, type: 'tool', stage: 'permission', message: '根据资料起草规划并保存。' },
    { sequence: 17, type: 'user_response', decision: 'allow_run', message: '已收到补充或确认，继续任务' },
    { sequence: 18, type: 'action_started', action_id: 'save', name: 'save_markdown', message: '根据资料起草规划并保存。' },
    { sequence: 19, type: 'action_finished', action_id: 'save', name: 'save_markdown', status: 'completed' },
  ], [{ id: 'save', kind: 'tool', name: 'save_markdown', status: 'completed', result: { file } }], [file])
  const original = structuredClone(task)
  const rows = taskEventTrace(task)
  // 提取轨迹标签核对各阶段的显示。
  assert.deepEqual(rows.map(row => row.label), ['已选择', '许可已授予', '开始执行', '执行完成'])
  assert.equal(rows[0].waiting, true)
  assert.equal(rows[1].message, '本任务允许使用保存 Markdown')
  assert.equal(rows[2].message, '保存 Markdown')
  assert.equal(rows[3].message, '保存 Markdown：规划初稿.md')
  assert.deepEqual(task, original, 'formatting must preserve persisted event data')
})

// 验证交错的决策提示可追溯，同时能从主时间线折叠。
test('interleaved decision prompts remain auditable but can be folded out of the main timeline', () => {
  const prompt = '正在根据目标、计划和已执行结果选择下一步'
  const rows = taskEventTrace(run([
    { sequence: 15, type: 'status', message: prompt },
    { sequence: 16, type: 'tool', message: '保存规划' },
    { sequence: 20, type: 'status', stage: 'deciding', message: prompt },
    { sequence: 21, type: 'update_tasks', message: '起草完成' },
    { sequence: 22, type: 'status', message: prompt },
    { sequence: 23, type: 'delegate', message: '独立审阅' },
    { sequence: 24, type: 'action_started', name: 'reviewer', message: '独立审阅' },
    { sequence: 25, type: 'action_finished', name: 'reviewer', status: 'completed' },
  ]))
  // 筛出属于决策过程的事件。
  assert.deepEqual(rows.filter(row => row.deciding).map(row => row.sequence), [15, 20, 22])
  // 筛出实际工作进展事件。
  assert.deepEqual(rows.filter(row => !row.deciding).map(row => row.sequence), [16, 21, 23, 24, 25])
  // 定位指定序号的第一条交错事件。
  assert.equal(rows.find(row => row.sequence === 24).message, '审阅子代理')
  // 定位相邻的第二条交错事件。
  assert.equal(rows.find(row => row.sequence === 25).label, '执行完成')
})

// 验证计划审批、提问回复、授权范围与拒绝均对应用户实际决定。
test('plan, answers, permission scope and denial show the actual user decision', () => {
  const events = [
    { type: 'user_response', decision: 'answer' }, { type: 'user_response', decision: 'approve' },
    { type: 'user_response', decision: 'revise' }, { type: 'tool', name: 'web_search', stage: 'permission', message: '检索资料' },
    { type: 'user_response', decision: 'allow_once' }, { type: 'user_response', decision: 'allow_run' },
    { type: 'user_response', decision: 'deny' },
  ].map(/* 为输入事件分配连续序号。 */ (event, index) => ({ sequence: index + 1, ...event }))
  const rows = taskEventTrace(run(events))
  assert.equal(rows[0].label, '信息已补充'); assert.equal(rows[1].label, '计划已确认'); assert.equal(rows[2].label, '调整计划')
  assert.equal(rows[4].message, '仅允许本次使用公开资料检索')
  assert.equal(rows[5].message, '本任务允许使用公开资料检索')
  assert.equal(rows[6].label, '已拒绝'); assert.equal(rows[6].tone, 'warning')
})

// 验证失败尝试不借用后续成功结果，未知完成也不暗示成功。
test('failed attempts cannot borrow a later successful result and unknown completion does not imply success', () => {
  const file = { id: 'file', name: '重试成功.md' }
  const rows = taskEventTrace(run([
    { sequence: 1, type: 'action_finished', action_id: 'save', name: 'save_markdown', status: 'failed' },
    { sequence: 2, type: 'action_finished', action_id: 'save', name: 'save_markdown', status: 'completed' },
    { sequence: 3, type: 'action_finished', name: 'read_file' },
    { sequence: 4, type: 'cancelled', message: '任务已停止' },
  ], [{ id: 'save', status: 'completed', name: 'save_markdown', result: { file } }], [file]))
  assert.equal(rows[0].label, '执行失败'); assert.equal(rows[0].tone, 'danger'); assert.ok(!rows[0].message.includes(file.name))
  assert.ok(rows[1].message.includes(file.name))
  assert.equal(rows[2].label, '执行结束'); assert.equal(rows[2].tone, 'neutral')
  assert.equal(rows[3].label, '已停止')
})

// 验证反思未通过与执行失败分别呈现，搜索展示实际结果数量。
test('reflection failure is distinguished from execution failure and searches show real result counts', () => {
  const rows = taskEventTrace(run([
    { sequence: 1, type: 'action_finished', action_id: 'check', status: 'completed' },
    { sequence: 2, type: 'action_finished', action_id: 'search', status: 'completed' },
  ], [
    { id: 'check', name: 'reflect', status: 'completed', result: { passed: false } },
    { id: 'search', name: 'web_search', status: 'completed', result: { items: [{ title: '真实条目' }] } },
  ]))
  assert.equal(rows[0].label, '检查未通过'); assert.equal(rows[0].tone, 'warning')
  assert.equal(rows[1].message, '公开资料检索：返回 1 条结果')
})

// 验证事件历史截断或出现新类型时保留已知证据，避免猜测动作关联。
test('truncated history and new event types preserve available evidence without guessing action associations', () => {
  const rows = taskEventTrace(run([
    { sequence: 80, type: 'user_response', decision: 'allow_once' },
    { sequence: 81, type: 'delegate', message: '第一次审阅' },
    { sequence: 82, type: 'tool', message: '第二个动作' },
    { sequence: 83, type: 'action_started', action_id: 'second', name: 'save_markdown' },
    { sequence: 84, type: 'future_event', message: '<script>window.injected=true</script>' },
    { sequence: 85, type: 'future_event' },
  ], [{ id: 'second', kind: 'tool', name: 'save_markdown', result: {} }]))
  assert.equal(rows[0].message, '仅允许本次使用此工具')
  assert.equal(rows[1].message, '第一次审阅')
  assert.equal(rows[4].message, '<script>window.injected=true</script>', 'render as Vue text, never HTML')
  assert.equal(rows.length, 5)
})

// 验证上下文压缩、阶段变化和停滞警告保留为可见业务事件。
test('v2 compaction, phase change and stagnation warnings remain real visible events instead of decision noise', () => {
  const context = { budget_tokens: 24000, estimated_tokens: 19000, compacted: true, omitted_observations: 4, omitted_sources: 2 }
  const task = run([
    { sequence: 40, type: 'context_compacted', context, message: '已压缩较早的工具结果，保留计划和来源索引。' },
    { sequence: 41, type: 'phase_changed', phase: 'executing', current_task_id: 'draft', message: '进入执行阶段，开始撰写方案。' },
    { sequence: 42, type: 'status', stage: 'deciding', phase: 'executing', message: '正在决定如何完成当前任务' },
    { sequence: 43, type: 'progress_warning', message: '连续三轮未产生有效进展，正在调整执行方式。' },
  ])
  const original = structuredClone(task)
  const rows = taskEventTrace(task)
  // 只查看主时间线中的非决策事件。
  assert.deepEqual(rows.filter(row => !row.deciding).map(row => [row.sequence, row.label, row.tone]),
    [[40, '上下文已整理', 'info'], [41, '阶段切换', 'info'], [43, '进展提醒', 'warning']])
  assert.equal(rows[0].message, original.events[0].message, 'retain the server public summary')
  assert.equal(rows[1].message, original.events[1].message)
  assert.equal(rows[2].message, '执行阶段 · 正在决定如何完成当前任务')
  assert.equal(rows[3].message, original.events[3].message)
  assert.deepEqual(task, original)
})

// 验证没有公开正文的新事件只使用自身元数据，不能套用当前阶段。
test('new events without public text only recover from their own metadata and cannot borrow the current phase', () => {
  const task = run([
    { sequence: 1, type: 'phase_changed', phase: 'planning' },
    { sequence: 2, type: 'phase_changed' },
    { sequence: 3, type: 'context_compacted', context: { budget_tokens: 12000, estimated_tokens: 7000, compacted: true, omitted_observations: 0, omitted_sources: 0 } },
    { sequence: 4, type: 'context_compacted' },
    { sequence: 5, type: 'progress_warning' },
    { sequence: 6, type: 'phase_changed', phase: 'reviewing', message: '<img src=x onerror="alert(1)">' },
  ])
  task.state.runtime = { version: 2, phase: 'reviewing' }
  const rows = taskEventTrace(task)
  // 提取已保留的事件序号。
  assert.deepEqual(rows.map(row => row.sequence), [1, 3, 6])
  assert.equal(rows[0].message, '进入规划阶段')
  assert.match(rows[1].message, /7,000/)
  assert.equal(rows[2].message, task.events[5].message, 'the component renders public event text with Vue interpolation')
  // 检查未知结果不会被标记为成功。
  assert.ok(rows.every(row => row.tone !== 'success'), 'phase switches and compaction are not task completion')
})

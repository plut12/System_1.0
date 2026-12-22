// 验证侧栏会话活动的状态和已读记录，区分首次观察、运行结束与再次执行。
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { test } from 'node:test'
import ts from 'typescript'

const source = await readFile(new URL('../src/lib/conversationActivity.ts', import.meta.url), 'utf8')
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 } })
const { readActivityJournal, activityUnread, activityIndicator, activityRun, activityToken, trimActivityReceipts } =
  await import(`data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`)
const now = Date.parse('2026-10-27T08:00:00Z')
// 构造可覆盖状态等字段的会话活动摘要。
const row = extra => ({ conversation_id: 'a', run_id: 'run', kind: 'ask', status: 'completed', revision: 0,
  started_at: new Date(now - 1000).toISOString(), finished_at: new Date(now + 1000).toISOString(), ...extra })
// 构造指定观察起点和已读回执的本地记录。
const journal = receipts => ({ version: 1, since: now, receipts: receipts || {} })

// 验证开始监测前已经完成的历史活动不会产生虚假未读角标。
test('completed history predating first monitoring has no fake unread badge', () => {
  assert.equal(activityUnread(row({ finished_at: new Date(now - 1000).toISOString() }), journal()), false)
  assert.equal(activityUnread(row({ finished_at: null }), journal()), false)
  assert.equal(activityUnread(row({}), journal()), true)
})
// 验证曾观察到的活动运行结束后，即使缺少完成时间仍保留未读。
test('an observed active run remains unread after completion even without historical finish timestamp', () => {
  const current = row({ finished_at: null })
  assert.equal(activityUnread(current, journal({ a: { run: activityRun(current), observed: true, at: now } })), true)
  assert.equal(activityUnread(current, journal({ a: { run: 'ask:another-run', observed: true, at: now } })), false)
})
// 验证已读回执仅匹配相同运行、终态与修订号。
test('read receipt clears only the exact terminal outcome and revision, never the next run or retry', () => {
  const current = row({ kind: 'plan', revision: 12 })
  const receipts = journal({ a: { run: activityRun(current), token: activityToken(current), at: now } })
  assert.equal(activityUnread(current, receipts), false)
  assert.equal(activityUnread({ ...current, revision: 20 }, receipts), true)
  assert.equal(activityUnread({ ...current, run_id: 'next' }, receipts), true)
  assert.equal(activityUnread({ ...current, status: 'failed' }, receipts), true)
})
// 验证过去的已读回执不会遮蔽当前运行或待处理状态。
test('running and waiting always show actionable state irrespective of earlier read records', () => {
  const state = journal({ a: { run: 'ask:run', token: 'ask:run:completed:0', at: now } })
  assert.equal(activityIndicator(row({ status: 'queued' }), state).label, '排队中')
  assert.equal(activityIndicator(row({ status: 'running' }), state).kind, 'running')
  assert.equal(activityIndicator(row({ status: 'waiting_plan' }), state).label, '等待确认计划')
  assert.equal(activityIndicator(row({ status: 'waiting_input' }), state).label, '等待补充信息')
  assert.equal(activityIndicator(row({ status: 'waiting_tool' }), state).label, '等待工具许可')
})
// 验证失败和取消不会显示为成功完成。
test('failure and cancellation never become successful completion indicators', () => {
  assert.equal(activityIndicator(row({ status: 'failed' }), journal()).kind, 'failed')
  assert.equal(activityIndicator(row({ status: 'cancelled' }), journal()).label, '已停止，未查看')
  assert.equal(activityIndicator(row({}), journal()).label, '已完成，未查看')
  assert.equal(activityIndicator(undefined, journal()), null)
})
// 验证恢复本地回执时校验版本、时间及取值，并过滤额外字段。
test('storage restoration validates version, time and receipt values without keeping extra sensitive fields', () => {
  assert.deepEqual(readActivityJournal('{broken', now), journal())
  assert.deepEqual(readActivityJournal(JSON.stringify({ version: 1, since: now + 1, receipts: {} }), now), journal())
  const restored = readActivityJournal(JSON.stringify({ version: 1, since: now - 500, receipts: {
    good: { run: 'ask:x', token: 'ask:x:completed:0', at: now, content: 'must not persist' },
    invalid: { run: 7, at: now }, future: { run: 'ask:y', at: now + 1000 },
  } }), now)
  assert.equal(restored.since, now - 500)
  assert.deepEqual(Object.keys(restored.receipts), ['good'])
  assert.equal('content' in restored.receipts.good, false)
})
// 验证已读记录有上限，优先保留最近观察的会话。
test('read receipts are bounded while retaining the most recently observed conversations', () => {
  // 按序生成不同会话及观察时间的批量回执。
  const receipts = Object.fromEntries(Array.from({ length: 1100 }, (_, index) => [String(index), { run: 'ask:' + index, at: index }]))
  const trimmed = trimActivityReceipts(receipts)
  assert.equal(Object.keys(trimmed).length, 1000)
  assert.equal(trimmed['0'], undefined)
  assert.ok(trimmed['1099'])
})

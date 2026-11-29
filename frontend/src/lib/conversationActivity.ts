// 将会话运行状态与已读记录合成为侧栏提示，维护已读记录的范围和有效性。
export type ActivityStatus = 'queued' | 'running' | 'waiting_input' | 'waiting_plan' | 'waiting_tool' | 'completed' | 'failed' | 'cancelled'
export interface ConversationActivity {
  conversation_id: string; run_id: string; kind: 'ask' | 'skill' | 'plan' | 'agent'; status: ActivityStatus
  revision: number; started_at: string; finished_at: string | null; updated_at: string
}
export interface ActivityReceipt { run: string; token?: string; observed?: boolean; at: number }
export interface ActivityJournal { version: 1; since: number; receipts: Record<string, ActivityReceipt> }
export type ActivityIndicator = { kind: 'running' | 'waiting' | 'completed' | 'failed' | 'cancelled'; label: string }
// 识别完成、失败或取消等终态，用来决定侧栏是否保留未读结果。
export const terminalActivity = (row: ConversationActivity) => ['completed', 'failed', 'cancelled'].includes(row.status)
// 结合运行种类和标识生成唯一键，区分同一会话里的不同执行。
export const activityRun = (row: ConversationActivity) => `${row.kind}:${row.run_id}`
// 将运行标识、终态与修订号组合为已读标识，避免把重试结果误标为已读。
export const activityToken = (row: ConversationActivity) => `${activityRun(row)}:${row.status}:${row.revision}`

/** 只持久化活动运行的标识和已读记录，不保存标题、消息正文或凭据。 */
export function readActivityJournal(raw: string | null, now: number): ActivityJournal {
  try {
    const parsed = JSON.parse(raw || 'null')
    if (parsed?.version !== 1 || !Number.isFinite(parsed.since) || parsed.since <= 0 || parsed.since > now) throw new Error('invalid journal')
    const receipts: Record<string, ActivityReceipt> = {}
    for (const [id, receipt] of Object.entries(parsed.receipts || {}) as [string, ActivityReceipt][]) {
      if (receipt && typeof receipt.run === 'string' && Number.isFinite(receipt.at) && receipt.at <= now
        && (receipt.token === undefined || typeof receipt.token === 'string')) {
        receipts[id] = { run: receipt.run, at: receipt.at, token: receipt.token, observed: receipt.observed === true }
      }
    }
    return { version: 1, since: parsed.since, receipts: trimActivityReceipts(receipts) }
  } catch { return { version: 1, since: now, receipts: {} } }
}
// 按最近使用时间限制已读记录数量，防止本地存储随会话历史无限增长。
export function trimActivityReceipts(receipts: Record<string, ActivityReceipt>) {
  // 按最近活动时间倒序保留记录。
  return Object.fromEntries(Object.entries(receipts).sort((a, b) => b[1].at - a[1].at).slice(0, 1000))
}
/** 首次使用时把旧历史作为已读基线，已观察到的运行及后续完成的运行保留未读提示。 */
export function activityUnread(row: ConversationActivity, journal: ActivityJournal) {
  if (!terminalActivity(row)) return false
  const receipt = journal.receipts[row.conversation_id]
  if (receipt?.token === activityToken(row)) return false
  return (receipt?.run === activityRun(row) && receipt.observed === true)
    || (!!row.finished_at && Date.parse(row.finished_at) >= journal.since)
}
// 根据运行状态和未读判定选择侧栏图标及其无障碍说明。
export function activityIndicator(row: ConversationActivity | undefined, journal: ActivityJournal): ActivityIndicator | null {
  if (!row) return null
  if (row.status === 'queued' || row.status === 'running') return { kind: 'running', label: row.status === 'queued' ? '排队中' : '正在执行' }
  if (row.status.startsWith('waiting_')) return { kind: 'waiting', label: row.status === 'waiting_plan' ? '等待确认计划' : row.status === 'waiting_tool' ? '等待工具许可' : '等待补充信息' }
  if (!activityUnread(row, journal)) return null
  if (row.status === 'completed') return { kind: 'completed', label: '已完成，未查看' }
  if (row.status === 'failed') return { kind: 'failed', label: '执行失败，未查看' }
  if (row.status === 'cancelled') return { kind: 'cancelled', label: '已停止，未查看' }
  return null
}

// 维护侧栏会话活动状态，刷新服务端摘要并记录用户已查看的运行结果。
import { computed, ref } from 'vue'
import { defineStore } from 'pinia'
import { api } from '../api/client'
import { activityIndicator, activityRun, activityToken, activityUnread, readActivityJournal, terminalActivity, trimActivityReceipts,
  type ActivityJournal, type ConversationActivity } from '../lib/conversationActivity'

/** 由布局维护一个轮询器，桌面和移动历史共用，切换会话时继续工作。 */
export const useConversationActivity = defineStore('conversation-activity', () => {
  const rows = ref<Record<string, ConversationActivity>>({}), journal = ref<ActivityJournal>(readActivityJournal(null, Date.now()))
  const error = ref(''), storageError = ref(false), currentId = ref(''), readyId = ref('')
  const focused = ref(false), enabled = ref(false)
  let scope = '', ids: string[] = [], epoch = 0, started = false, pending = false, repeat = false
  let controller: AbortController | undefined, timer: ReturnType<typeof setTimeout> | undefined
  // 按当前账号的活动范围生成本地已读记录键。
  const storageKey = () => `haigong:conversation-activity:v1:${scope}`
  // 将各会话的实时活动和已读记录组合成展示状态。
  const indicators = computed(() => Object.fromEntries(Object.entries(rows.value).map(([id, row]) => [id, activityIndicator(row, journal.value)])))
  // 根据本地已读记录统计尚未查看的活动。
  const unreadCount = computed(() => Object.values(rows.value).filter(row => activityUnread(row, journal.value)).length)
  // 统计仍在运行或等待处理的会话活动。
  const runningCount = computed(() => Object.values(rows.value).filter(row => !terminalActivity(row)).length)
  // 按当前数量组合运行及未读提示。
  const summary = computed(() => [runningCount.value ? `${runningCount.value} 个任务正在执行或等待处理` : '', unreadCount.value ? `${unreadCount.value} 个任务结果未查看` : ''].filter(Boolean).join('，'))
  // 有多种状态时按失败、等待等顺序选择总览提示。
  const summaryKind = computed(() => Object.values(indicators.value).some(item => item?.kind === 'failed') ? 'failed'
    : Object.values(indicators.value).some(/* 检查是否有待用户处理的活动。 */ item => item?.kind === 'waiting') ? 'waiting'
      : runningCount.value ? 'running' : Object.values(indicators.value).some(/* 检查是否有已完成的活动。 */ item => item?.kind === 'completed') ? 'completed' : 'cancelled')
  // 压缩历史已读记录后写入本地存储，存储不可用时保留内存状态。
  function persist() {
    if (!scope) return
    journal.value.receipts = trimActivityReceipts(journal.value.receipts)
    try { localStorage.setItem(storageKey(), JSON.stringify(journal.value)); storageError.value = false }
    catch { storageError.value = true }
  }
  // 仅为用户当前实际可见的会话登记已读，后台页面不主动消除提醒。
  function acknowledgeVisible() {
    if (!focused.value || !readyId.value || currentId.value !== readyId.value) return false
    const row = rows.value[currentId.value]
    if (!row || !terminalActivity(row) || journal.value.receipts[row.conversation_id]?.token === activityToken(row)) return false
    journal.value.receipts[row.conversation_id] = { run: activityRun(row), token: activityToken(row), at: Date.now() }
    return true
  }
  // 确认页面已展示对应运行版本后，再提交该次查看记录。
  function confirmView(id: string) {
    if (id !== currentId.value) return
    readyId.value = id
    if (acknowledgeVisible()) persist()
  }
  // 设置当前会话及其可见状态，重新判断可登记的已读结果。
  function setCurrent(id: string) {
    if (currentId.value !== id) { currentId.value = id; readyId.value = '' }
  }
  // 按当前轮询状态安排下一次刷新，避免多份定时器重复请求。
  function schedule() {
    if (timer) clearTimeout(timer)
    if (!started || !enabled.value || !ids.length) return
    const delay = document.visibilityState === 'hidden' ? 30000 : runningCount.value ? 3000 : 12000
    // 等待轮询间隔结束后再刷新。
    timer = setTimeout(() => { void refresh() }, delay)
  }
  // 批量读取关注会话的最新状态，按请求代次丢弃账号切换或关注范围变化前的响应。
  async function refresh() {
    if (!started || !enabled.value || !scope || !ids.length) return
    if (pending) { repeat = true; return }
    if (timer) clearTimeout(timer)
    const generation = epoch, targets = [...ids], active = new AbortController()
    controller = active; pending = true
    try {
      const result: ConversationActivity[] = []
      for (let offset = 0; offset < targets.length; offset += 200) {
        // 将每个会话标识编码成一个重复的查询参数。
        const query = new URLSearchParams(targets.slice(offset, offset + 200).map(id => ['ids', id]))
        const response = await api<{ items: ConversationActivity[] }>(`/conversations/activity?${query}`, { signal: active.signal })
        if (generation !== epoch || active.signal.aborted) return
        result.push(...response.items)
      }
      if (generation !== epoch || active.signal.aborted) return
      const wanted = new Set(targets)
      // 仅接收当前仍需跟踪的会话。
      rows.value = Object.fromEntries(result.filter(row => wanted.has(row.conversation_id)).map(row => [row.conversation_id, row]))
      let changed = false
      for (const row of Object.values(rows.value)) {
        const receipt = journal.value.receipts[row.conversation_id]
        if (!terminalActivity(row)) {
          if (receipt?.run !== activityRun(row) || !receipt.observed) {
            journal.value.receipts[row.conversation_id] = { run: activityRun(row), token: receipt?.run === activityRun(row) ? receipt.token : undefined, observed: true, at: Date.now() }; changed = true
          }
        } else if (!activityUnread(row, journal.value) && receipt?.token !== activityToken(row)) {
          journal.value.receipts[row.conversation_id] = { run: activityRun(row), token: activityToken(row), at: Date.now() }; changed = true
        }
      }
      if (acknowledgeVisible()) changed = true
      if (changed) persist()
      error.value = ''
    } catch (cause) {
      if (generation === epoch && !active.signal.aborted) error.value = (cause as Error).message
    } finally {
      if (generation === epoch) {
        pending = false; controller = undefined
        if (repeat) { repeat = false; void refresh() } else schedule()
      }
    }
  }
  /** 作用域变化时先中止旧请求，再清除与原身份绑定的状态。 */
  function configure(nextScope: string, nextEnabled: boolean) {
    if (scope === nextScope && enabled.value === nextEnabled) return
    epoch++; controller?.abort(); controller = undefined; pending = false; repeat = false
    if (timer) clearTimeout(timer)
    scope = nextScope; enabled.value = nextEnabled; rows.value = {}; error.value = ''; storageError.value = false
    ids = []
    currentId.value = ''; readyId.value = ''
    let raw: string | null = null
    try { if (scope && nextEnabled) raw = localStorage.getItem(storageKey()) } catch { storageError.value = true }
    journal.value = readActivityJournal(raw, Date.now())
    if (scope && nextEnabled) { persist(); void refresh() }
  }
  // 更新需要观察的会话集合，让侧栏轮询仅请求当前列表涉及的标识。
  function setIds(next: string[]) {
    const unique = [...new Set(next)]
    if (unique.join('|') === ids.join('|')) return
    ids = unique
    epoch++; controller?.abort(); controller = undefined; pending = false; repeat = false
    const wanted = new Set(ids)
    // 清除已离开跟踪范围的会话状态。
    rows.value = Object.fromEntries(Object.entries(rows.value).filter(([id]) => wanted.has(id)))
    if (timer) clearTimeout(timer)
    void refresh()
  }
  // 页面重新可见时同步状态，隐藏时避免把未实际看到的结果标记为已读。
  function visibilityChanged() {
    focused.value = document.hasFocus() && document.visibilityState !== 'hidden'
    if (acknowledgeVisible()) persist()
    if (document.visibilityState !== 'hidden') void refresh()
    else schedule()
  }
  // 失去焦点时撤销当前可见确认，等待用户重新查看。
  function blur() { focused.value = false }
  // 合并其他标签页写入的当前账号已读信息，避免重复显示同一结果。
  function syncStorage(event: StorageEvent) {
    if (!scope || event.key !== storageKey()) return
    const incoming = readActivityJournal(event.newValue, Date.now())
    const receipts = { ...journal.value.receipts }
    for (const [id, receipt] of Object.entries(incoming.receipts)) if (!receipts[id] || receipt.at > receipts[id].at) receipts[id] = receipt
    journal.value = { version: 1, since: Math.min(journal.value.since, incoming.since), receipts: trimActivityReceipts(receipts) }
    if (acknowledgeVisible()) persist()
  }
  // 启动布局共享的活动轮询和浏览器监听，供桌面及移动侧栏共用。
  function start() {
    if (started) return
    started = true; focused.value = document.hasFocus() && document.visibilityState !== 'hidden'
    window.addEventListener('focus', visibilityChanged); window.addEventListener('blur', blur)
    document.addEventListener('visibilitychange', visibilityChanged); window.addEventListener('storage', syncStorage)
    void refresh()
  }
  // 停止轮询、取消未完成请求并解除浏览器监听，防止旧页面继续更新状态。
  function stop() {
    started = false; epoch++; controller?.abort(); controller = undefined; pending = false; repeat = false
    if (timer) clearTimeout(timer)
    window.removeEventListener('focus', visibilityChanged); window.removeEventListener('blur', blur)
    document.removeEventListener('visibilitychange', visibilityChanged); window.removeEventListener('storage', syncStorage)
    rows.value = {}; currentId.value = ''; readyId.value = ''; error.value = ''
  }
  return { rows, indicators, unreadCount, runningCount, summary, summaryKind, error, storageError, configure, setIds, setCurrent, confirmView, refresh, start, stop }
})

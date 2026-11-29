// 管理登录身份、权限和会话同步，为页面提供登录、退出与当前用户信息。
import { defineStore } from 'pinia'
import { ref } from 'vue'
import { api, currentAuthGeneration, refreshAccess, setToken } from '../api/client'
import { useMemoryDraft } from './memory'
import { useConversations } from './conversations'
import { mergeIdentity } from '../lib/identity'
import { clearConversationDrafts } from '../lib/conversationDrafts'

export interface CurrentUser {
  id: string; membership_id: string; username: string; display_name: string; authz_version: number
  org: { id: string; name: string }; permissions: string[]; is_system_admin: boolean
  chat_upload_to_space?: boolean; chat_read_attachments?: boolean
}

// 集中维护当前身份、会话恢复及跨标签页同步状态。
export const useAuth = defineStore('auth', () => {
  const user = ref<CurrentUser | null>(null), initialized = ref(false), viewEpoch = ref(0)
  let refreshing: Promise<void> | null = null, restoring: Promise<void> | null = null
  let channel: BroadcastChannel | null = null
  // 从当前身份的有效权限集合判断某项操作是否可用。
  const can = (permission: string) => !!user.value?.permissions.includes(permission)
  // 安装最新身份信息时合并授权版本，处理身份切换对页面和个人状态的影响。
  function install(incoming: CurrentUser) {
    const next = mergeIdentity(user.value, incoming)
    // 检查原有权限中有哪些在新资料中已被收回。
    const removed = user.value?.permissions.some(p => !next.permissions.includes(p))
    const lostAdmin = user.value?.is_system_admin && !next.is_system_admin
    if (removed || lostAdmin) { clearConversationDrafts(); viewEpoch.value++; useMemoryDraft().clear(); useConversations().clear() }
    user.value = next
  }
  // 向服务端重新读取当前身份，防止撤权后页面仍沿用已过期权限。
  async function refreshUser() {
    if (!refreshing) {
      const generation = currentAuthGeneration()
      // 取得当前成员资料后核对身份代次，避免旧请求覆盖新账号。
      const pending = (async () => {
        const profile = await api<CurrentUser>('/auth/me')
        if (generation === currentAuthGeneration()) install(profile)
      })()
      refreshing = pending
      // 只释放本次刷新自己的占位，保留后来启动的刷新。
      void pending.finally(() => { if (refreshing === pending) refreshing = null }).catch(() => {})
    }
    return refreshing
  }
  // 首次加载时共用一次身份恢复请求；刷新失败则清理旧会话状态。
  async function restore() {
    if (initialized.value) return
    if (!restoring) /* 恢复令牌后再读取身份资料，读取失败则清理不完整的登录状态。 */ restoring = (async () => {
      if (await refreshAccess()) {
        try { await refreshUser() } catch { clear(false) }
      }
      initialized.value = true
    })().finally(/* 本轮初始化结束后释放恢复请求，以便后续重新发起。 */ () => { restoring = null })
    return restoring
  }
  // 提交登录信息并安装新身份，让后续请求使用该账号的令牌与授权。
  async function login(username: string, password: string) {
    const result = await api<{ access_token: string }>('/auth/login', { method: 'POST', body: JSON.stringify({ username, password }) }, false)
    setToken(result.access_token); refreshing = null
    await refreshUser()
    initialized.value = true
    channel?.postMessage('refresh')
  }
  // 清理当前身份和会话相关状态，按调用方要求让其他标签页同步登录变化。
  function clear(broadcast = true) {
    clearConversationDrafts()
    user.value = null; setToken(null); refreshing = null; viewEpoch.value++
    useMemoryDraft().clear(); useConversations().clear()
    if (broadcast) channel?.postMessage('logout')
  }
  // 请求服务端退出并清除本地身份，即使请求失败也能结束当前页面的登录状态。
  async function logout() {
    try { await api('/auth/logout', { method: 'POST' }) } finally { clear() }
  }
  // 广播授权发生变化的信号，让同账号的其他页面重新读取当前身份。
  function notifyAuthorizationChange() { channel?.postMessage('refresh') }
  // 订阅跨标签页及页面可见性等事件，返回用于组件卸载时解除监听的函数。
  function startSynchronization() {
    // 按当前页面状态重新读取身份，合并并发的刷新请求。
    const refresh = () => { if (user.value && document.visibilityState !== 'hidden') /* 后台身份刷新失败时保留本地流程的错误处理。 */ void refreshUser().catch(() => {}) }
    window.addEventListener('focus', refresh)
    document.addEventListener('visibilitychange', refresh)
    const timer = window.setInterval(refresh, 30000)
    if (typeof BroadcastChannel !== 'undefined') {
      channel = new BroadcastChannel('haigong-authorization')
      // 收到跨标签退出时清理本地身份，收到刷新通知时复核当前成员。
      channel.onmessage = event => {
        if (event.data === 'logout') clear(false)
        else if (event.data === 'refresh' && user.value) /* 同步通知触发的后台刷新失败时不阻塞其他标签事件。 */ void refreshUser().catch(() => {})
      }
    }
    // 停止定时刷新并移除窗口、文档及跨标签页监听。
    return () => {
      window.clearInterval(timer); window.removeEventListener('focus', refresh)
      document.removeEventListener('visibilitychange', refresh); channel?.close(); channel = null
    }
  }
  return { user, initialized, viewEpoch, can, restore, login, logout, clear, refreshUser, notifyAuthorizationChange, startSynchronization }
})


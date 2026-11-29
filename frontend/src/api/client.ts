// 为前端请求附加访问令牌，协调并发刷新和身份失效处理，统一解析 API 错误。
let token: string | null = null
let refreshPromise: Promise<boolean> | null = null
let authGeneration = 0
/** onUnauthorized: 默认的未登录处理器；应用启动后会替换为清理身份及路由跳转逻辑。 */
let onUnauthorized: () => void = () => {}
// 初始化空的权限刷新回调，应用启动后再安装实际的身份同步逻辑。
let onForbidden: () => Promise<unknown> = async () => {}
let permissionRefresh: Promise<unknown> | null = null

/** 仅更新内存中的短期访问令牌，不把原值写入持久浏览器存储。 */
export function setToken(value: string | null) { token = value; authGeneration++; refreshPromise = null; permissionRefresh = null }
/** 注册认证彻底失效后的处理器，让请求层无需直接依赖路由和 Pinia。 */
export function setUnauthorizedHandler(handler: () => void) { onUnauthorized = handler }
// 安装权限不足时刷新当前身份的回调，供请求客户端统一调用。
export function setForbiddenHandler(handler: () => Promise<unknown>) { onForbidden = handler }
// 返回最新登录代次，供异步请求及前端缓存识别账号切换。
export function currentAuthGeneration() { return authGeneration }

export class ApiError extends Error {
  /** 保存 HTTP 状态、业务错误码和请求号，界面可显示安全消息并关联后端日志。 */
  constructor(public status: number, public code: string, message: string, public requestId = '') { super(message) }
}

/** 合并并发刷新请求，使用受限 Cookie 取得新令牌；失败时清空旧令牌。 */
export async function refreshAccess(): Promise<boolean> {
  if (!refreshPromise) {
    const generation = authGeneration
    const perform = (/** 排队期间可能已经退出；不消费新账号的 Cookie。 */ async () => {
      if (generation !== authGeneration) return false
      try {
        const response = await fetch('/api/v1/auth/refresh', { method: 'POST', credentials: 'include' })
        // 完整消费失败响应，避免未登录时的刷新请求一直占用浏览器连接。
        const data = await response.json()
        if (generation !== authGeneration) return false
        if (!response.ok || !data || typeof data.access_token !== 'string' || !data.access_token) { token = null; return false }
        token = data.access_token
        return true
      } catch { if (generation === authGeneration) token = null; return false }
    })
    // 同源标签页共用刷新 Cookie；浏览器锁串行轮换，令牌仍仅保存在各标签内存。
    refreshPromise = typeof navigator !== 'undefined' && navigator.locks
      ? navigator.locks.request('haigong-auth-refresh', perform) : perform()
  }
  const pending = refreshPromise
  try { return await pending }
  finally { if (refreshPromise === pending) refreshPromise = null }
}

/** 补齐认证头和 JSON 类型，401 后最多刷新并重放一次；取消保持 AbortError，其他失败转换为 ApiError。 */
export async function authorizedFetch(path: string, init: RequestInit = {}, auth = true): Promise<Response> {
  const generation = authGeneration
  let sentToken = token
  // 响应返回后再次核对请求发出时的登录代次，避免向新账号交付旧响应。
  const checkSession = () => {
    if (auth && generation !== authGeneration) throw new ApiError(401, 'SESSION_CHANGED', '登录身份已改变，请重新操作')
  }
  /** send: 按当前最新令牌重建请求头，刷新后的重放不会沿用失效 Authorization。 */
  const send = async () => {
    checkSession()
    const headers = new Headers(init.headers)
    if (typeof init.body === 'string') headers.set('Content-Type', 'application/json')
    sentToken = token
    if (auth && token) headers.set('Authorization', `Bearer ${token}`)
    try { return await fetch(`/api/v1${path}`, { ...init, headers, credentials: 'include' }) }
    catch (e) {
      if ((e as Error).name === 'AbortError') throw e
      throw new ApiError(0, 'NETWORK_ERROR', '无法连接服务，请检查后端是否启动')
    }
  }
  let response = await send()
  checkSession()
  if (response.status === 401 && auth) {
    // 迟到的旧令牌 401 直接复用已有新令牌，避免重复轮换刷新 Cookie。
    const refreshed = token && token !== sentToken ? true : await refreshAccess()
    checkSession()
    if (refreshed) response = await send()
    checkSession()
    if (response.status === 401) { setToken(null); onUnauthorized() }
  }
  if (!response.ok) {
    // 403 可能表示权限已变更。其他请求只同步身份，不重放原操作；身份接口自身返回 403 时直接报错以免递归。
    if (response.status === 403 && auth && path !== '/auth/me') {
      if (!permissionRefresh) {
        // 权限刷新失败时继续抛出本次请求原有的 403 错误。
        const pending = onForbidden().catch(() => {}).finally(() => { if (permissionRefresh === pending) permissionRefresh = null })
        permissionRefresh = pending
      }
      await permissionRefresh
      checkSession()
    }
    const data = await response.json().catch(/** 错误体无法解析为 JSON 时使用空对象，仍保留原 HTTP 失败状态。 */ () => ({}))
    const requestId = data.error?.request_id || response.headers.get('X-Request-ID') || ''
    throw new ApiError(response.status, data.error?.code || 'REQUEST_FAILED', data.error?.message || '请求失败，请稍后重试', requestId)
  }
  return response
}

/** 在统一认证请求成功后解析 JSON，文件和 SSE 调用应直接使用 authorizedFetch。 */
export async function api<T = any>(path: string, init: RequestInit = {}, auth = true): Promise<T> {
  const generation = authGeneration
  const data = await (await authorizedFetch(path, init, auth)).json()
  if (auth && generation !== authGeneration) throw new ApiError(401, 'SESSION_CHANGED', '登录身份已改变，请重新操作')
  return data
}

export interface Page<T> { items: T[]; total: number; page: number; page_size: number }
/** 统一以 Asia/Shanghai 显示时间，避免浏览器时区改变业务日期含义。 */
export function formatTime(value: string) { return new Date(value).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false }) }
/** 把逻辑字节数转换为可读 B/KB/MB，仅用于展示，不改变上传限制。 */
export function formatBytes(bytes: number) {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`
}

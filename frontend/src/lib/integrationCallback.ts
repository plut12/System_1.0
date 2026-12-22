import { completeIntegration, type Integration } from '../api/integrations'

export interface ConnectionDialog {
  item: Integration
  sendGrant?: import('../api/integrations').FeishuSendGrant
  /** 未指定时等用户确认。null 表示本次点击已被浏览器拦截，不能再次自动开窗。 */
  initialPopup?: Window | null
}

export function openAuthorizationWindow(): Window | null {
  try {
    return window.open('about:blank', '_blank', 'popup,width=620,height=760')
  } catch {
    return null
  }
}

/** 首次网页授权同步开窗。创建个人应用和替换旧绑定须先核对影响。 */
export function beginConnection(item: Integration): ConnectionDialog {
  const github = item.kind === 'github' && item.actions.some(action => action.key === 'list_open_prs' && action.effect === 'read')
  const feishu = item.kind === 'feishu' && item.id === 'feishu'
    && (item.auth_mode === undefined || item.auth_mode === 'oauth') && item.actions.length
  if (!item.connection && (github || feishu)) {
    return { item, initialPopup: openAuthorizationWindow() }
  }
  return { item }
}

export function personalFeishuTarget(stage: 'register' | 'login', value: string) {
  const url = new URL(value)
  const register = stage === 'register' && url.origin === 'https://open.feishu.cn' && url.pathname === '/page/cli'
  const login = stage === 'login' && url.origin === 'https://accounts.feishu.cn' && url.pathname === '/oauth/v1/device/verify'
  const keys = [...url.searchParams.keys()]
  if ((!register && !login) || url.username || url.password || url.hash || !url.searchParams.get('user_code')
    || new Set(keys).size !== keys.length || keys.some(k => k !== 'user_code' && !(login && k === 'flow_id'))) {
    throw new Error('飞书确认入口无效')
  }
  return url.href
}

/** 跳转只允许当前提供商固定的授权入口，不接受服务配置中的任意地址。 */
export function authorizationTarget(kind: Integration['kind'], value?: string) {
  const url = new URL(value ?? '')
  const github = kind === 'github' && url.origin === 'https://github.com' && url.pathname === '/login/oauth/authorize'
  const feishu = kind === 'feishu' && url.origin === 'https://accounts.feishu.cn' && url.pathname === '/open-apis/authen/v1/authorize'
  if ((!github && !feishu) || url.username || url.password || url.hash) throw new Error('授权入口无效')
  return url.href
}

// 仅为本机部署提示已知入口，不能把授权地址中的任意 redirect_uri 变成可点击链接。
const desktopOrigin = 'https://haigong.localhost:18443'
export const desktopConnections = desktopOrigin + '/agents?tab=tools'
export function needsDesktopLogin(kind: Integration['kind'], target: string, origin: string) {
  const url = new URL(target)
  return (kind === 'github' && url.origin === 'https://github.com'
    || kind === 'feishu' && url.origin === 'https://accounts.feishu.cn')
    && origin !== desktopOrigin && url.searchParams.get('redirect_uri') === desktopOrigin + '/integrations/callback'
}

let pending: URLSearchParams | undefined
export function captureIntegrationCallback() {
  if (window.location.pathname.replace(/\/$/, '') !== '/integrations/callback') return
  pending = new URLSearchParams(window.location.search)
  window.history.replaceState(window.history.state, '', '/integrations/callback')
}

/** 授权回调只交换一次，页面、日志及跨窗口消息均不携带临时登录参数。 */
export async function finishIntegrationCallback(signedIn: boolean) {
  const params = pending
  pending = undefined
  if (!signedIn || !params || params.has('error')) return null
  const code = params.getAll('code'), state = params.getAll('state')
  if (code.length !== 1 || state.length !== 1 || !code[0] || !state[0]) return null
  return completeIntegration(code[0], state[0])
}

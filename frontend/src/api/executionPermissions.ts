// 按会话和登录身份跟踪执行权限及其版本，供模式切换和运行提交时校验。
import { api, currentAuthGeneration } from './client'

export interface PermissionOptions {
  allowed_modes: ('default' | 'full_access')[]; unavailable_reason?: string | null
}
export interface PermissionState extends PermissionOptions {
  permission_mode: 'default' | 'full_access'; permission_revision: number
}
export interface PermissionSnapshot { mode: 'default' | 'full_access' | 'legacy'; policy_version: number; source?: string }
const revisions = new Map<string, number>()
const pending = new Map<string, boolean>()
const reads = new Map<string, Promise<PermissionState>>()
// 把登录代次和会话标识组成缓存键，避免账号切换后复用旧权限。
const key = (id: string) => `${currentAuthGeneration()}:${id}`
// 设置该会话权限是否待确认的标记，使运行入口能在权限尚未就绪时阻止提交。
export function permissionPending(id: string, value: boolean) { pending.set(key(id), value) }
// 缓存当前身份刚从服务端确认的权限版本。
export function rememberPermission(id: string, state: PermissionState) {
  if (revisions.size > 64) revisions.clear()
  revisions.set(key(id), state.permission_revision)
}
/** 只能提交当前账号的权限控件已经实际加载的模式。 */
export function permissionFields(id?: string | null) {
  if (id && pending.get(key(id))) throw new Error('请等待权限设置完成；读取失败时请先重新读取权限。')
  const revision = id ? revisions.get(key(id)) : undefined
  return revision === undefined ? {} : { expected_permission_revision: revision }
}
// 向服务端读取指定会话的权限模式、可选项和当前修订号。
export function loadPermission(id: string) {
  const scope = key(id)
  const existing = reads.get(scope)
  if (existing) return existing
  const request = api<PermissionState>(`/conversations/${id}/permission-mode`).finally(() => reads.delete(scope))
  reads.set(scope, request)
  return request
}
export const loadPermissionOptions = () => api<PermissionOptions>('/conversations/permission-options')
// 首页首条提交会自动进入新会话，等待该会话控件的权限读取后再按已确认版本提交。
export async function waitForPermissionRead(id: string) {
  await reads.get(key(id))
}
// 携带预期版本保存会话权限模式，选择完全访问时同时发送用户确认标记。
export const savePermission = (id: string, state: PermissionState, full: boolean) => api<PermissionState>(`/conversations/${id}/permission-mode`, {
  method: 'PATCH', body: JSON.stringify({ permission_mode: full ? 'full_access' : 'default',
    expected_permission_revision: state.permission_revision, acknowledged: full }),
})
// 将权限模式快照映射为用户可读标签，供当前设置及历史运行共用。
export const permissionLabel = (snapshot?: PermissionSnapshot) => snapshot?.mode === 'full_access' ? '完全访问（当前授权范围）'
  : snapshot?.mode === 'default' ? '默认权限' : '沿用原任务权限'

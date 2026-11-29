// 定义成员、角色和授权预览的前端类型，封装管理页面的读取请求和版本提取。
import { api, type Page } from './client'

export interface ManagedRole {
  id: string; code: string; name: string; is_builtin: boolean; permissions: string[]; revision: number
  member_count: number; can_assign: boolean; can_edit: boolean; can_delete: boolean
  reasons: { assign: string; edit: string; delete: string }
}
export interface ManagedMember {
  id: string; user_id: string; username: string; display_name: string; member_display_name: string | null
  is_active: boolean; account_is_active: boolean; membership_status: 'active' | 'disabled'
  authz_version: number; created_at: string; can_edit: boolean; reason: string
  roles: Pick<ManagedRole, 'id' | 'code' | 'name' | 'revision'>[]
}
export interface PermissionInfo { code: string; name: string; module: string; can_grant: boolean; reason: string; hint: string }
export interface AuthorizationPreview {
  added_permissions: string[]; removed_permissions: string[]; added_roles?: string[]; removed_roles?: string[]
  stops_existing_execution?: boolean; affects_self?: boolean; member_count?: number; stopped_member_count?: number
  revision?: number; authz_version?: number
}
export interface EffectivePermissions { membership_id: string; authz_version: number; permissions: { code: string; roles: { id: string; name: string }[] }[] }
// 按页和搜索条件加载当前组织成员，供管理界面展示。
export const readMembers = (query: URLSearchParams) => api<Page<ManagedMember>>(`/admin/users?${query}`)
// 读取角色目录及当前版本，作为分配角色或编辑权限的依据。
export const readRoles = () => api<{ items: ManagedRole[] }>('/admin/roles')
// 从所选角色提取预期版本映射，随保存请求提交以识别并发修改。
// 筛出请求中实际选中的角色。
export const roleVersions = (ids: string[], roles: ManagedRole[]) => Object.fromEntries(roles.filter(r => ids.includes(r.id)).map(r => [r.id, r.revision]))

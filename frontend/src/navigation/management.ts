// 定义管理后台的导航分组，根据成员权限筛选可进入的管理页面。
import type { CurrentUser } from '../stores/auth'

// 账号入口、分类导航与路由守卫使用同一份有序目录。
export const managementSections = [
  { path: '/admin/agents-skills', title: '专家与技能管理', permission: 'agents:manage', adminOnly: true },
  { path: '/admin/catalog-layout', title: '分类与板块', permission: 'agents:manage', adminOnly: true },
  { path: '/admin/evaluations', title: '专家评测', permission: 'evaluations:read', adminOnly: false },
  { path: '/admin/users', title: '成员管理', permission: 'users:manage', adminOnly: false },
  { path: '/admin/roles', title: '角色权限', permission: 'roles:manage', adminOnly: false },
  { path: '/logs', title: '日志中心', permission: 'logs:read', adminOnly: false },
  { path: '/stats', title: '使用统计', permission: 'stats:read', adminOnly: false },
  { path: '/system', title: '系统状态', permission: 'system:read', adminOnly: false },
] as const

/** 按权限和内置管理员身份过滤有序分类，账号入口、导航和路由守卫共用同一结果。 */
export function availableManagementSections(user: CurrentUser | null) {
  return managementSections.filter(/** 按实际权限筛选可访问项，前端过滤不能替代后端授权。 */ section => user?.permissions.includes(section.permission)
    && (!section.adminOnly || (user.is_system_admin && user.permissions.includes('skills:manage')))
    && (section.path !== '/admin/catalog-layout' || user.permissions.some(permission => ['agents:use', 'skills:use'].includes(permission))))
}

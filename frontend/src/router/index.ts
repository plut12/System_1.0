// 注册工作台页面路由，在导航时检查登录状态及目标页面所需权限。
import { createRouter, createWebHistory } from 'vue-router'
import { useAuth } from '../stores/auth'
import { availableManagementSections } from '../navigation/management'

export const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/login', component: /** 按路由懒加载页面组件，模块代码只在实际访问时载入。 */ () => import('../views/LoginView.vue'), meta: { title: '登录', public: true } },
    { path: '/', component: /** 按路由懒加载页面组件，模块代码只在实际访问时载入。 */ () => import('../components/AppLayout.vue'), children: [
      { path: '', component: /** 按路由懒加载页面组件，模块代码只在实际访问时载入。 */ () => import('../views/WorkspaceView.vue'), meta: { title: '工作台' } },
      { path: 'chat/:id', component: /** 按路由懒加载页面组件，模块代码只在实际访问时载入。 */ () => import('../views/WorkspaceView.vue'), meta: { title: '我的会话', permission: 'chat:use' } },
      { path: 'files', component: /** 按路由懒加载页面组件，模块代码只在实际访问时载入。 */ () => import('../views/FilesView.vue'), meta: { title: '文件空间', permission: 'files:read' } },
      { path: 'knowledge', component: /** 按路由懒加载页面组件，模块代码只在实际访问时载入。 */ () => import('../views/KnowledgeView.vue'), meta: { title: '知识库', permission: 'rag:read' } },
      { path: 'agents', component: /** 按路由懒加载页面组件，模块代码只在实际访问时载入。 */ () => import('../views/agents/AgentCatalogView.vue'), meta: { title: '能力中心', anyPermissions: ['agents:use', 'skills:use'] } },
      { path: 'agents/manuscript', component: /** 按路由懒加载页面组件，模块代码只在实际访问时载入。 */ () => import('../views/agents/ManuscriptAgentView.vue'), meta: { title: '文稿工作台', permission: 'agents:use' } },
      { path: 'academic-writing', /* 进入旧学术入口时按需加载迁移页面。 */ component: () => import('../views/academic/AcademicLegacyEntry.vue'), meta: { title: '恢复会话', permission: 'chat:use' } },
      { path: 'academic-writing/projects/:id', /* 处理旧学术路径时按需加载兼容入口。 */ component: () => import('../views/academic/AcademicLegacyEntry.vue'), meta: { title: '恢复写作会话', permission: 'chat:use' } },
      { path: 'models', component: /** 按路由懒加载页面组件，模块代码只在实际访问时载入。 */ () => import('../views/ModelsView.vue'), meta: { title: '模型库', permission: 'models:manage' } },
      { path: 'memory', component: /** 按路由懒加载页面组件，模块代码只在实际访问时载入。 */ () => import('../views/MemoryView.vue'), meta: { title: '个人记忆', permission: 'memory:manage_self' } },
      { path: 'management', component: /** 按路由懒加载页面组件，模块代码只在实际访问时载入。 */ () => import('../views/ManagementView.vue'), meta: { title: '管理与运维' }, children: [
        // 子路由使用绝对路径，以便共用分类布局时仍能打开旧书签。
        { path: '/admin/agents-skills', component: /** 按路由懒加载页面组件，模块代码只在实际访问时载入。 */ () => import('../views/AgentSkillManagementView.vue'), meta: { title: '专家与技能管理', permission: 'agents:manage', adminOnly: true } },
        { path: '/admin/evaluations', /* 打开评测中心时按需加载评测页面。 */ component: () => import('../views/evaluations/EvaluationCenterView.vue'), meta: { title: '专家评测', permission: 'evaluations:read' } },
        { path: '/admin/evaluations/runs/:id', /* 打开评测详情路由时复用评测中心页面。 */ component: () => import('../views/evaluations/EvaluationCenterView.vue'), meta: { title: '评测详情', permission: 'evaluations:read' } },
        { path: '/admin/users', component: /** 按路由懒加载页面组件，模块代码只在实际访问时载入。 */ () => import('../views/UsersView.vue'), meta: { title: '成员管理', permission: 'users:manage' } },
        { path: '/admin/roles', component: /** 按路由懒加载页面组件，模块代码只在实际访问时载入。 */ () => import('../views/RolesView.vue'), meta: { title: '角色权限', permission: 'roles:manage' } },
        { path: '/logs', component: /** 按路由懒加载页面组件，模块代码只在实际访问时载入。 */ () => import('../views/LogsView.vue'), meta: { title: '日志中心', permission: 'logs:read' } },
        { path: '/stats', component: /** 按路由懒加载页面组件，模块代码只在实际访问时载入。 */ () => import('../views/StatsView.vue'), meta: { title: '使用统计', permission: 'stats:read' } },
        { path: '/system', component: /** 按路由懒加载页面组件，模块代码只在实际访问时载入。 */ () => import('../views/SystemView.vue'), meta: { title: '系统状态', permission: 'system:read' } },
      ] },
    ] },
    { path: '/:pathMatch(.*)*', redirect: '/' },
  ],
})

export function loginLocation(fullPath: string) {
  return { path: '/login', query: fullPath === '/' ? {} : { redirect: fullPath }, replace: true }
}

/** 只恢复当前路由表中的站内业务页。进入目标时照常执行权限守卫。 */
export function loginDestination(value: unknown) {
  if (typeof value === 'string' && value.startsWith('/') && !value.startsWith('//') && !/[\\\u0000-\u001f\u007f]/.test(value)) {
    const target = router.resolve(value)
    const matched = target.matched.at(-1)
    if (matched && !matched.redirect && !target.meta.public) {
      return { path: target.path, query: target.query, hash: target.hash, replace: true }
    }
  }
  return { path: '/', replace: true }
}

router.beforeEach(/** 导航前恢复登录并检查公开路由、业务权限和管理员身份，无权限路径返回获准入口。 */ async to => {
  const auth = useAuth()
  await auth.restore()
  if (auth.user && (to.path.startsWith('/admin/') || to.path === '/management')) {
    try { await auth.refreshUser() } catch { if (!auth.user) return loginLocation(to.fullPath) }
  }
  if (!to.meta.public && !auth.user) return loginLocation(to.fullPath)
  if (to.meta.public && auth.user) return loginDestination(to.query.redirect)
  if (to.path === '/management') return availableManagementSections(auth.user)[0]?.path || '/'
  if (to.meta.permission && !auth.can(String(to.meta.permission))) return '/'
  if (Array.isArray(to.meta.anyPermissions) && !to.meta.anyPermissions.some(/** 按实际权限筛选可访问项，前端过滤不能替代后端授权。 */ p => auth.can(String(p)))) return '/'
  if (to.meta.adminOnly && (!auth.user?.is_system_admin || !auth.can('skills:manage'))) return '/'
  document.title = `${String(to.meta.title || '工作台')} · 海工智能工作台`
})


// 创建 Vue 应用，安装状态管理和路由，接入登录失效处理并挂载工作台。
import { createApp } from 'vue'
import { createPinia } from 'pinia'
import App from './App.vue'
import { loginLocation, router } from './router'
import { useAuth } from './stores/auth'
import { setUnauthorizedHandler, setForbiddenHandler } from './api/client'
import { watch } from 'vue'
import { availableManagementSections } from './navigation/management'
import './styles/tokens.css'
import './styles/main.css'
import './styles/models.css'
import './styles/conversation.css'
import './styles/memory.css'

const app = createApp(App)
app.use(createPinia())
setUnauthorizedHandler(/** 清理失效的身份；已挂载页面由下方监听器转回登录。 */ () => useAuth().clear())
// 遇到权限不足时刷新当前成员资料。
setForbiddenHandler(() => useAuth().refreshUser())
// 身份或权限变化后复核当前页面，必要时转向可访问入口。
watch(() => useAuth().user, profile => {
  const route = router.currentRoute.value, auth = useAuth()
  if (!profile) { if (route.matched.length && !route.meta.public) void router.replace(loginLocation(route.fullPath)); return }
  const denied = (route.meta.permission && !auth.can(String(route.meta.permission)))
    || (Array.isArray(route.meta.anyPermissions) && !route.meta.anyPermissions.some(/* 逐项核对路由要求的权限。 */ p => auth.can(String(p))))
    || (route.meta.adminOnly && (!profile.is_system_admin || !auth.can('skills:manage')))
  if (denied) void router.replace(availableManagementSections(profile)[0]?.path || '/')
})
app.use(router)
app.mount('#app')
import './styles/agents.css'
import './styles/agent-conversation.css'
import './styles/definition-management.css'
import './styles/management.css'
import './styles/authorization.css'
import './styles/chat-layout.css'
import './styles/capability-catalog.css'
import './styles/chat-skills.css'
import './styles/composer-add-menu.css'
import './styles/app-layout.css'
import './styles/workspace-dialogs.css'
import './styles/ocean.css'
import './styles/message-actions.css'
import './styles/conversation-start.css'
import './styles/usability.css'
import './styles/composer-input.css'
import './styles/interface-motion.css'

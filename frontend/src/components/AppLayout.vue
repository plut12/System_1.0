<!-- 构建工作台导航、会话侧栏和主内容布局，处理移动端菜单与账号操作。 -->
<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { NButton, NDrawer, NDrawerContent, useMessage } from 'naive-ui'
import { Waves, Plus, PanelsTopLeft, FolderOpen, BookOpen, Bot, Menu, PanelLeftClose, PanelLeftOpen, SquarePen } from 'lucide-vue-next'
import AccountMenu from './AccountMenu.vue'
import AttachmentPreferencesDialog from './AttachmentPreferencesDialog.vue'
import ConversationHistory from './ConversationHistory.vue'
import ChangePasswordDialog from './ChangePasswordDialog.vue'
import { useAuth } from '../stores/auth'
import { useConversations } from '../stores/conversations'
import { useConversationActivity } from '../stores/conversationActivity'
import { useSidebarHistory } from '../stores/sidebarHistory'
import { useSidebarResize } from '../composables/useSidebarResize'

const route = useRoute(), router = useRouter(), auth = useAuth(), chats = useConversations(), toast = useMessage()
const mobileOpen = ref(false)
const { collapsed, sidebarToggle, sidebarWidth, sidebarHidden, sidebarResizing, minWidth, maxWidth,
  toggleSidebar, startResize, moveResize, finishResize, cancelPointerResize, resizeWithKeyboard } = useSidebarResize()
const activity = useConversationActivity()
const history = useSidebarHistory()
watch(() => auth.user && auth.can('chat:use') ? `${auth.user.org.id}:${auth.user.membership_id}:${auth.viewEpoch}` : '',
  scope => history.configure(scope), { immediate: true })
watch(() => chats.items, () => { void history.refresh() })
watch(() => route.params.id, id => {
  if (chats.workspaceRequest?.id !== id) chats.workspaceRequest = undefined
})
watch(() => route.fullPath, () => { mobileOpen.value = false })
onMounted(() => window.addEventListener('project-workspaces-changed', history.refresh))
onBeforeUnmount(() => { window.removeEventListener('project-workspaces-changed', history.refresh); history.configure('') })
// 依据组织、成员、聊天权限和会话列表更新活动跟踪。
watch([() => auth.user?.org.id, () => auth.user?.membership_id, () => auth.can('chat:use'), () => chats.items.map(item => item.id).join('|'), () => history.visibleChatIds.join('|'), () => route.params.id], () => {
  activity.configure(auth.user ? `${auth.user.org.id}:${auth.user.membership_id}` : '', auth.can('chat:use'))
  // 只订阅当前列表中出现的会话。
  activity.setIds([...chats.items.map(item => item.id), ...history.visibleChatIds])
  activity.setCurrent(typeof route.params.id === 'string' ? route.params.id : '')
}, { immediate: true })
onMounted(activity.start)
onUnmounted(activity.stop)
/** chatLayout: 根据当前路由选择聊天布局，保持管理页和聊天页各自的滚动容器。 */
const chatLayout = computed(() => route.path === '/' || route.path.startsWith('/chat/'))
const passwordOpen = ref(false)
const permissionsOpen = ref(false)
/** 打开账号设置入口，并收起当前菜单状态。 */
function openSettings(kind: 'model' | 'password' | 'permissions') {
  mobileOpen.value = false
  if (kind === 'model') void router.push('/models')
  else if (kind === 'permissions') permissionsOpen.value = true
  else passwordOpen.value = true
}
/** 导航到当前用户第一个获准访问的管理分类，权限目录与路由守卫共用。 */
function openManagement() {
  mobileOpen.value = false
  void router.push('/management')
}
/** primary: 按实际权限生成左侧主导航，预留知识库入口明确保留接入状态。 */
const primary = computed(() => [
  { path: '/', title: '工作台', icon: PanelsTopLeft, show: true },
  { path: '/files', title: '文件空间', icon: FolderOpen, show: auth.can('files:read') },
  { path: '/knowledge', title: '知识库', icon: BookOpen, show: auth.can('rag:read'), soon: false },
  { path: '/agents', title: '能力中心', icon: Bot, show: auth.can('agents:use') || auth.can('skills:use'), soon: false },
].filter(/** 仅保留满足当前账号展示条件的导航或建议项。 */ n => n.show))
/** 新建个人会话并刷新历史，路由到新会话前不自动调用模型。 */
async function create() {
  try { const item = await chats.create(); await router.push(`/chat/${item.id}`); mobileOpen.value = false }
  catch (e) { toast.error((e as Error).message) }
}
/** 请求服务端撤销登录，清理本地身份后返回登录页。 */
async function logout() {
  try { await auth.logout(); await router.replace('/login') } catch (e) { toast.error((e as Error).message) }
}
onMounted(/** 组件挂载后初始化导航和账号布局数据，异步失败保留明确错误状态。 */ async () => { if (auth.can('chat:use')) { try { await chats.load() } catch (e) { toast.error((e as Error).message) } } })
</script>

<template>
  <div class="app-shell" :class="{ 'sidebar-collapsed': sidebarHidden, 'sidebar-resizing': sidebarResizing, 'chat-layout': chatLayout }"
    :style="{ '--sidebar-width': `${sidebarWidth}px` }">
    <aside id="desktop-navigation" class="sidebar desktop-sidebar">
      <RouterLink to="/" class="brand"><span class="brand-mark"><Waves :size="23" /></span><span>海工<span class="brand-light">工作台</span></span></RouterLink>
      <button v-if="auth.can('chat:use')" class="new-chat" @click="create"><Plus :size="18" /> 新建会话 <span>＋</span></button>
      <nav class="primary-nav" aria-label="主要导航">
        <RouterLink v-for="nav in primary" :key="nav.path" :to="nav.path" class="nav-item" :class="{ active: route.path === nav.path }"><component :is="nav.icon" :size="18" /><span>{{ nav.title }}</span><span v-if="nav.soon" class="soon-dot" /></RouterLink>
      </nav>
      <ConversationHistory v-if="auth.can('chat:use')" class="history-section" />
      <div class="sidebar-bottom">
        <AccountMenu @permissions="openSettings('permissions')" @management="openManagement" @memory-manage="mobileOpen = false; router.push('/memory')" @model-config="openSettings('model')" @change-password="openSettings('password')" @logout="logout" />
      </div>
    </aside>
    <div v-if="!collapsed" class="sidebar-resize-handle" role="separator" tabindex="0"
      aria-label="调整侧栏宽度" aria-orientation="vertical" aria-controls="desktop-navigation"
      :aria-valuemin="minWidth" :aria-valuemax="maxWidth" :aria-valuenow="sidebarWidth"
      :aria-valuetext="sidebarHidden ? '松开后收起侧栏' : `${sidebarWidth} 像素`"
      @pointerdown="startResize" @pointermove="moveResize" @pointerup="finishResize"
      @pointercancel="cancelPointerResize" @lostpointercapture="cancelPointerResize" @keydown="resizeWithKeyboard" />
    <div class="main-shell">
      <header class="topbar">
        <button class="icon-button mobile-menu activity-navigation-trigger" aria-label="打开导航" :title="activity.summary || '打开导航'" @click="mobileOpen = true"><Menu :size="20" /><span v-if="activity.summary" class="activity-navigation-dot" :class="activity.summaryKind" role="img" :aria-label="activity.summary" /></button>
        <button ref="sidebarToggle" class="icon-button collapse-button activity-navigation-trigger" :aria-label="sidebarHidden ? '展开侧栏' : '收起侧栏'" :title="activity.summary || (sidebarHidden ? '展开侧栏' : '收起侧栏')" :aria-expanded="!sidebarHidden" aria-controls="desktop-navigation" @click="toggleSidebar"><PanelLeftOpen v-if="sidebarHidden" :size="19" /><PanelLeftClose v-else :size="19" /><span v-if="sidebarHidden && activity.summary" class="activity-navigation-dot" :class="activity.summaryKind" role="img" :aria-label="activity.summary" /></button>
        <button v-if="chatLayout && auth.can('chat:use')" class="icon-button topbar-new-chat" aria-label="开始新对话" title="新对话" @click="create"><SquarePen :size="18" /></button>
        <div v-if="chatLayout" id="conversation-header-slot" class="conversation-header-slot" />
        <template v-else><span class="page-breadcrumb">{{ route.meta.title }}</span><span class="topbar-right"><span class="workspace-tag">{{ auth.user?.org.name }} </span><span class="version-tag">基础版 0.1</span></span></template>
      </header>
      <main id="main-content"><RouterView /></main>
    </div>
    <NDrawer v-model:show="mobileOpen" placement="left" :width="280"><NDrawerContent title="海工工作台"><div class="mobile-navigation"><NButton v-if="auth.can('chat:use')" type="primary" block @click="create">新建会话</NButton><RouterLink v-for="nav in primary" :key="nav.path" :to="nav.path" class="nav-item" @click="mobileOpen = false"><component :is="nav.icon" :size="18" />{{ nav.title }}</RouterLink><ConversationHistory v-if="auth.can('chat:use')" @navigate="mobileOpen = false" /></div><template #footer>
      <AccountMenu class="mobile-account" @permissions="openSettings('permissions')" @management="openManagement" @memory-manage="mobileOpen = false; router.push('/memory')" @model-config="openSettings('model')" @change-password="openSettings('password')" @logout="logout" />
    </template></NDrawerContent></NDrawer>
    <AttachmentPreferencesDialog v-model:show="permissionsOpen" />
    <ChangePasswordDialog v-model:show="passwordOpen" />
  </div>
</template>
<style>
.mobile-navigation { height: 100%; }
.mobile-navigation > .n-button { flex-shrink: 0; }
/* 高度不足时让侧栏整体滚动，给历史记录保留可操作的空间。 */
@media (max-height: 600px) {
  .desktop-sidebar { overflow-y: auto; }
  .desktop-sidebar .conversation-history { flex: 1 0 auto; }
  .mobile-navigation { height: auto; }
  .conversation-history .history-toolbar { position: sticky; top: 0; z-index: 2; background: var(--history-heading-background); }
  .conversation-history .history-list { overflow: visible; }
  .conversation-history .history-list .history-section-heading { position: static; }
}
.history-activity-count{color:var(--accent);font-size:10px;letter-spacing:0;font-variant-numeric:tabular-nums}
.activity-navigation-trigger{position:relative}.activity-navigation-dot{position:absolute;top:3px;right:3px;width:7px;height:7px;border-radius:50%;background:#16845d;box-shadow:0 0 0 2px var(--surface)}.activity-navigation-dot.running{background:var(--accent)}.activity-navigation-dot.failed{background:#c03e43}.activity-navigation-dot.waiting{background:#996313}.activity-navigation-dot.cancelled{background:var(--text-muted)}
</style>

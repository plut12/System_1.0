<!-- 展示当前账号的操作菜单，将密码修改、管理入口等选择交给页面处理。 -->
<script setup lang="ts">
import { computed, h, ref } from 'vue'
import { NDropdown, useMessage, type DropdownOption } from 'naive-ui'
import { ChevronUp, KeyRound, LogOut, SlidersHorizontal, Brain, Settings2, Shield } from 'lucide-vue-next'
import { useAuth } from '../stores/auth'
import { availableManagementSections } from '../navigation/management'

const emit = defineEmits<{ permissions: []; modelConfig: []; changePassword: []; logout: []; memoryManage: []; management: [] }>()
const auth = useAuth(), toast = useMessage(), show = ref(false)
/** options: 根据当前账号及权限构建可用菜单，不向无权限用户提供管理动作。 */
const options = computed<DropdownOption[]>(() => [
  { key: 'heading', type: 'render', render: /** 为账号菜单渲染受控内容，保持操作项与当前认证信息一致。 */ () => h('div', { class: 'account-menu-heading' }, [
    h('strong', auth.user?.display_name), h('span', `${auth.user?.username} · ${auth.user?.org.name}`),
  ]) },
  ...(auth.can('chat:use') ? [{ key: 'permissions', label: '权限设置', icon: () => h(Shield, { size: 17 }) }] : []),
  ...(availableManagementSections(auth.user).length ? [{ key: 'management', label: '管理与运维', icon: /** 通过现有图标组件创建菜单图标，不额外加载远程资源。 */ () => h(Settings2, { size: 17 }) }] : []),
  ...(auth.can('models:manage') ? [{ key: 'model-config', label: '模型配置', icon: /** 通过现有图标组件创建菜单图标，不额外加载远程资源。 */ () => h(SlidersHorizontal, { size: 17 }) }] : []),
  ...(auth.can('memory:manage_self') ? [{ key: 'memory', label: '记忆管理', icon: /** 通过现有图标组件创建菜单图标，不额外加载远程资源。 */ () => h(Brain, { size: 17 }) }] : []),
  { key: 'change-password', label: '修改密码', icon: /** 通过现有图标组件创建菜单图标，不额外加载远程资源。 */ () => h(KeyRound, { size: 17 }) },
  { key: 'divider', type: 'divider' },
  { key: 'logout', label: '退出登录', icon: /** 通过现有图标组件创建菜单图标，不额外加载远程资源。 */ () => h(LogOut, { size: 17 }) },
])
/** 将账号菜单选择分派到记忆、管理、设置或退出等既有入口。 */
function select(key: string) {
  show.value = false
  if (key === 'permissions') emit('permissions')
  if (key === 'management') emit('management')
  if (key === 'model-config') emit('modelConfig')
  if (key === 'memory') emit('memoryManage')
  if (key === 'change-password') emit('changePassword')
  if (key === 'logout') emit('logout')
}
/** 同步菜单显示状态，必要时通知外层关闭移动端导航。 */
async function updateShow(value: boolean) {
  show.value = value
  if (value) {
    try { await auth.refreshUser() } catch (e) { show.value = false; toast.error((e as Error).message) }
  }
}
</script>

<template>
  <div class="account">
    <NDropdown :show="show" trigger="click" placement="top-start" :width="232" :options="options" :menu-props="/** 为下拉浮层提供账号菜单语义，帮助辅助技术识别当前弹出内容。 */ () => ({ role: 'menu', 'aria-label': '账号设置' })" :node-props="/** 为菜单节点补充可访问角色，焦点移动交给现有菜单组件处理。 */ () => ({ role: 'menuitem', tabindex: -1 })" @update:show="updateShow" @select="select">
      <button type="button" class="account-trigger" aria-label="账号菜单" aria-haspopup="menu" :aria-expanded="show">
        <span class="avatar">{{ auth.user?.display_name.slice(0, 1) }}</span>
        <span class="account-name">{{ auth.user?.display_name }}<small>{{ auth.user?.org.name }}</small></span>
        <ChevronUp :size="16" class="account-chevron" :class="{ expanded: show }" />
      </button>
    </NDropdown>
  </div>
</template>

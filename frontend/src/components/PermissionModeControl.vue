<!-- 展示会话执行权限模式，处理切换确认并将新设置保存到服务端。 -->
<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { NButton, NCheckbox, NModal, NPopover } from 'naive-ui'
import { ChevronDown, ShieldCheck } from 'lucide-vue-next'
import { currentAuthGeneration } from '../api/client'
import { loadPermission, rememberPermission, permissionPending, savePermission, type PermissionState } from '../api/executionPermissions'
import { useAuth } from '../stores/auth'
const props = defineProps<{ conversationId?: string; busy: boolean; show: boolean }>()
const emit = defineEmits<{ blocked: [value: boolean]; 'update:show': [value: boolean] }>()
const auth = useAuth(), state = ref<PermissionState>(), loading = ref(false), saving = ref(false), error = ref('')
const confirm = ref(false), acknowledged = ref(false)
const trigger = ref<HTMLButtonElement>()
function close() {
  emit('update:show', false)
  trigger.value?.focus()
}
let epoch = 0
// 从服务端权限模式判断是否处于完整访问状态。
const full = computed(() => state.value?.permission_mode === 'full_access')
// 状态读取异常时显示需刷新提示，否则显示当前权限模式。
const label = computed(() => error.value ? '权限需刷新' : full.value ? '完全访问' : '默认权限')
// 读取当前会话的权限状态，只在请求仍属于该会话时更新控件。
async function load() {
  const operation = ++epoch, id = props.conversationId, generation = currentAuthGeneration()
  state.value = undefined; error.value = ''; confirm.value = false; saving.value = false; loading.value = false
  if (!id) { emit('blocked', false); return }
  loading.value = true; permissionPending(id, true); emit('blocked', true)
  try {
    const value = await loadPermission(id)
    if (operation !== epoch || generation !== currentAuthGeneration()) return
    state.value = value; rememberPermission(id, value); permissionPending(id, false)
  } catch (e) { if (operation === epoch) error.value = (e as Error).message }
  finally { if (operation === epoch) { loading.value = false; emit('blocked', !state.value) } }
}
// 保存用户选择的模式，按服务端结果更新当前标签并处理失败提示。
async function apply(value: boolean) {
  if (!state.value || !props.conversationId || saving.value || props.busy) return
  const operation = epoch, id = props.conversationId, generation = currentAuthGeneration()
  saving.value = true; permissionPending(id, true); emit('blocked', true); error.value = ''
  try {
    const next = await savePermission(id, state.value, value)
    if (operation !== epoch || generation !== currentAuthGeneration()) return
    state.value = next; rememberPermission(id, next); permissionPending(id, false); confirm.value = false; close()
  } catch (e) {
    if (operation === epoch) { error.value = (e as Error).message; confirm.value = false }
  } finally { if (operation === epoch) { saving.value = false; emit('blocked', !!error.value) } }
}
// 切换权限模式时判断是否需要显式确认，确认后再调用保存接口。
function toggle() {
  if (full.value) void apply(false)
  else { acknowledged.value = false; confirm.value = true }
}
// 会话、成员、组织或视图版本变更时重新核对权限模式。
watch(() => [props.conversationId, auth.user?.membership_id, auth.user?.org.id, auth.viewEpoch], load, { immediate: true })
// 运行从忙碌转为空闲时重新读取服务端权限状态。
watch(() => props.busy, (value, old) => { if (old && !value) void load() })
// 卸载后使在途权限查询失效。
onUnmounted(() => { epoch++ })
</script>
<template>
  <NPopover :show="show" trigger="click" placement="top-start" :show-arrow="false" @update:show="emit('update:show', $event)">
    <template #trigger><span class="composer-context-anchor"><button ref="trigger" type="button" class="permission-mode" :class="{ full }" :disabled="busy || loading || saving" :aria-label="`执行权限：${label}`" aria-haspopup="dialog" :aria-expanded="show" @keydown.esc.stop.prevent="close"><ShieldCheck :size="15" /><span>{{ loading ? '读取权限…' : saving ? '保存中…' : label }}</span><ChevronDown :size="12" /></button></span></template>
    <div v-if="show" class="permission-panel" role="dialog" aria-label="执行权限设置" @keydown.esc.stop.prevent="close">
      <strong>{{ label }}</strong>
      <p>{{ full ? '自动执行当前账号授权范围内更多操作；不会获得其他用户或课题组的资料。组织要求确认的操作仍会询问。' : '自动完成当前任务内已授权的常规操作；公开联网等操作会按范围请求确认。' }}</p>
      <p>设置仅对新运行生效，旧任务重试沿用原权限。</p>
      <p v-if="!conversationId">新会话使用默认权限；进入已保存会话后可调整。</p>
      <p v-if="state && !full && !state.allowed_modes.includes('full_access')">{{ state.unavailable_reason }}</p>
      <p v-if="error" role="alert">{{ error }} <button type="button" @click="load">重新读取</button></p>
      <NButton v-if="state && (full || state.allowed_modes.includes('full_access'))" :disabled="busy || saving" @click="toggle">{{ full ? '恢复默认权限' : '允许完全访问' }}</NButton>
    </div>
  </NPopover>
  <NModal v-model:show="confirm" preset="card" title="允许完全访问（当前授权范围）" style="width:min(480px,calc(100vw - 32px))" :mask-closable="!saving">
    <p>允许自动公开检索、新建个人文稿及格式导出。读取个人文件或私有技能后的联网仍可能需要确认。</p>
    <p>此设置保留角色、知识库隔离和组织限制，仅影响本会话后续新运行。</p>
    <NCheckbox v-model:checked="acknowledged">我已了解并确认以上范围</NCheckbox>
    <template #footer><NButton :disabled="!acknowledged || saving || busy" :loading="saving" type="primary" @click="apply(true)">确认开启</NButton></template>
  </NModal>
</template>
<style scoped>
.permission-mode{display:inline-flex;align-items:center;flex-shrink:0;gap:5px;min-height:34px;white-space:nowrap;border:0;border-radius:7px;background:transparent;color:var(--text-secondary);padding:6px 8px;font-size:12px;cursor:pointer}.permission-mode:hover,.permission-mode.full{background:var(--surface-sunken);color:var(--accent)}.permission-mode:disabled{opacity:.5;cursor:default}.permission-panel{max-width:min(300px,calc(100vw - 64px));font-size:13px;line-height:1.7}.permission-panel p{margin:8px 0;overflow-wrap:anywhere}
</style>

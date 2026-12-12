<!-- 会话权限取自服务端。首页选择仅应用于当前草稿创建的会话。 -->
<script setup lang="ts">
import { computed, nextTick, onUnmounted, ref, useId, watch } from 'vue'
import { NButton, NCheckbox, NModal, NPopover } from 'naive-ui'
import { ChevronDown, ShieldCheck } from 'lucide-vue-next'
import { currentAuthGeneration } from '../api/client'
import {
  loadPermission, loadPermissionOptions, permissionPending, rememberPermission, savePermission,
  type PermissionOptions, type PermissionState,
} from '../api/executionPermissions'
import { useAuth } from '../stores/auth'

const props = withDefaults(defineProps<{
  conversationId?: string
  draftFullAccess?: boolean
  busy: boolean
  show: boolean
}>(), { draftFullAccess: undefined })
const emit = defineEmits<{
  blocked: [value: boolean]
  'update:show': [value: boolean]
  'update:draftFullAccess': [value: boolean]
}>()
const auth = useAuth()
const state = ref<PermissionState>()
const draftOptions = ref<PermissionOptions>()
const loading = ref(false), saving = ref(false), error = ref('')
const confirm = ref(false), acknowledged = ref(false)
const trigger = ref<HTMLButtonElement>(), panel = ref<HTMLElement>()
const panelId = useId()
let epoch = 0

const draft = computed(() => !props.conversationId && props.draftFullAccess !== undefined)
const full = computed(() => props.conversationId ? state.value?.permission_mode === 'full_access' : !!props.draftFullAccess)
const options = computed(() => props.conversationId ? state.value : draftOptions.value)
const label = computed(() => error.value && props.conversationId ? '权限需刷新' : full.value ? '完全访问' : '默认权限')
const canChange = computed(() => {
  if (props.busy || saving.value) return false
  // 已勾选的草稿即使暂时无法读取策略，也可以恢复默认权限。
  if (draft.value && full.value) return true
  return !error.value && !loading.value && !!options.value && (full.value || options.value.allowed_modes.includes('full_access'))
})
const unavailable = computed(() => {
  if (error.value || full.value) return ''
  if (loading.value) return '正在读取可用权限…'
  if (!props.conversationId && !draft.value) return '进入会话后可调整权限。'
  return options.value?.unavailable_reason || ''
})

function close(focus = true) {
  emit('update:show', false)
  if (focus) void nextTick(() => trigger.value?.focus())
}

async function load() {
  const operation = ++epoch, id = props.conversationId, generation = currentAuthGeneration()
  const current = () => operation === epoch && generation === currentAuthGeneration()
  error.value = ''
  confirm.value = false
  saving.value = false
  loading.value = false
  state.value = undefined
  draftOptions.value = undefined
  if (id) {
    permissionPending(id, true)
    emit('blocked', true)
  } else {
    emit('blocked', false)
    if (!draft.value || !props.show) return
  }
  loading.value = true
  try {
    if (id) {
      const result = await loadPermission(id)
      if (!current()) return
      state.value = result
      rememberPermission(id, result)
      permissionPending(id, false)
    } else {
      const result = await loadPermissionOptions()
      if (current()) draftOptions.value = result
    }
  } catch (e) {
    if (current()) error.value = (e as Error).message
  } finally {
    if (current()) {
      loading.value = false
      if (id) emit('blocked', !state.value)
    }
  }
}

async function apply(value: boolean) {
  if (!canChange.value || (value && !acknowledged.value)) return
  if (draft.value) {
    emit('update:draftFullAccess', value)
    confirm.value = false
    close()
    return
  }
  const id = props.conversationId, previous = state.value
  if (!id || !previous) return
  const operation = epoch, generation = currentAuthGeneration()
  const current = () => operation === epoch && generation === currentAuthGeneration()
  saving.value = true
  permissionPending(id, true)
  emit('blocked', true)
  try {
    const result = await savePermission(id, previous, value)
    if (!current()) return
    state.value = result
    rememberPermission(id, result)
    permissionPending(id, false)
    close()
  } catch (e) {
    if (current()) error.value = (e as Error).message
  } finally {
    if (current()) {
      confirm.value = false
      saving.value = false
      emit('blocked', !!error.value)
    }
  }
}

function toggle() {
  if (!canChange.value) return
  if (full.value) void apply(false)
  else {
    acknowledged.value = false
    close(false)
    confirm.value = true
  }
}

watch(() => [props.conversationId, auth.user?.membership_id, auth.user?.org.id, auth.viewEpoch], load, { immediate: true })
watch(() => props.show, open => {
  if (open) {
    if (draft.value) void load()
    void nextTick(() => panel.value?.focus())
  }
})
watch(() => props.busy, (value, old) => { if (old && !value && props.conversationId) void load() })
onUnmounted(() => { epoch++ })
</script>

<template>
  <NPopover :show="show" trigger="click" placement="top-start" :show-arrow="false" raw
    @update:show="emit('update:show', $event)">
    <template #trigger>
      <span class="composer-context-anchor">
        <button ref="trigger" type="button" class="permission-mode" :class="{ full }"
          :disabled="busy || (loading && !!conversationId) || saving"
          :aria-label="`执行权限：${label}`" aria-haspopup="dialog" :aria-controls="show ? panelId : undefined"
          :aria-expanded="show" @keydown.esc.stop.prevent="close()">
          <ShieldCheck :size="15" /><span>{{ loading && conversationId ? '读取权限…' : saving ? '保存中…' : label }}</span>
          <ChevronDown :size="12" :class="{ rotated: show }" />
        </button>
      </span>
    </template>
    <div v-if="show" :id="panelId" ref="panel" class="permission-panel" tabindex="-1" role="dialog"
      aria-label="执行权限设置" @keydown.esc.stop.prevent="close()">
      <p>{{ full ? '完全访问已开启。会话可自动检索公开资料，组织要求审批的操作仍会询问。'
        : '当前为默认权限。会话可处理已授权的资料，联网检索等操作会请求确认。' }}</p>
      <p v-if="unavailable" class="permission-note">{{ unavailable }}</p>
      <p v-if="error" role="alert">{{ error }} <button type="button" class="permission-retry" @click="load">重新读取</button></p>
      <button type="button" role="switch" class="permission-switch" :aria-checked="full"
        :disabled="!canChange" @click="toggle">
        <span>允许完全访问</span><span class="permission-track" aria-hidden="true"></span>
      </button>
    </div>
  </NPopover>
  <NModal v-model:show="confirm" preset="card" title="允许完全访问（当前授权范围）"
    style="width:min(440px,calc(100vw - 32px))" :mask-closable="!saving" :close-on-esc="!saving" :closable="!saving"
    @after-leave="trigger?.focus()">
    <p>开启后，本会话的新任务可以自动检索公开资料、生成个人文稿和导出文件。涉及私有资料的联网操作仍可能需要确认。</p>
    <NCheckbox v-model:checked="acknowledged" :disabled="saving">我已了解并确认以上范围</NCheckbox>
    <template #footer>
      <div class="permission-actions">
        <NButton :disabled="saving" @click="confirm = false">取消</NButton>
        <NButton :disabled="!acknowledged || !canChange" :loading="saving" type="primary" @click="apply(true)">确认开启</NButton>
      </div>
    </template>
  </NModal>
</template>

<style scoped>
.permission-mode {
  display: inline-flex;
  align-items: center;
  flex-shrink: 0;
  gap: 5px;
  min-height: 32px;
  padding: 4px 7px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--text-secondary);
  font: inherit;
  font-size: 12px;
  white-space: nowrap;
  cursor: pointer;
}
.permission-mode:hover, .permission-mode[aria-expanded='true'], .permission-mode.full {
  background: var(--accent-soft);
  color: var(--accent);
}
.permission-mode:disabled { opacity: .5; cursor: default; }
.rotated { transform: rotate(180deg); }
.permission-panel {
  box-sizing: border-box;
  width: min(220px, calc(100vw - 24px));
  padding: 12px 8px 6px;
  border: 1px solid var(--border-soft);
  border-radius: 12px;
  background: var(--surface);
  color: var(--text-primary);
  box-shadow: 0 6px 24px rgb(23 43 67 / 14%);
}
.permission-panel:focus { outline: none; }
.permission-panel p { margin: 0 7px 10px; color: var(--text-secondary); font-size: 12px; line-height: 1.65; overflow-wrap: anywhere; }
.permission-panel .permission-note { color: var(--text-muted); }
.permission-retry { padding: 0; border: 0; background: transparent; color: var(--accent); font: inherit; cursor: pointer; text-decoration: underline; }
.permission-switch {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  width: 100%;
  min-height: 38px;
  padding: 8px 7px 4px;
  border: 0;
  border-top: 1px solid var(--border-soft);
  background: transparent;
  color: inherit;
  font: inherit;
  font-size: 13px;
  cursor: pointer;
}
.permission-switch:disabled { color: var(--text-muted); cursor: default; }
.permission-switch:focus-visible, .permission-retry:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: 1px; }
.permission-track {
  display: inline-flex;
  align-items: center;
  width: 28px;
  height: 16px;
  padding: 2px;
  box-sizing: border-box;
  border-radius: 100px;
  background: var(--text-muted);
}
.permission-track::after { content: ''; width: 12px; height: 12px; border-radius: 50%; background: white; }
.permission-switch[aria-checked='true'] .permission-track { justify-content: flex-end; background: var(--accent); }
.permission-switch:disabled .permission-track { opacity: .5; }
.permission-actions { display: flex; justify-content: flex-end; gap: 8px; }
</style>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { NButton, NInput, NModal, type InputInst } from 'naive-ui'
import { createSpace, refreshWorkspaceNavigation, type Workspace } from '../api/workspaces'
import { useAuth } from '../stores/auth'
import { useWorkspaceDesktop } from '../stores/workspaceDesktop'

const props = defineProps<{ connector?: boolean }>()
const emit = defineEmits<{ created: [space: Workspace]; cancel: [] }>()
const auth = useAuth(), desktop = useWorkspaceDesktop(), route = useRoute()
const title = computed(() => props.connector ? '连接本地文件夹' : '新建工作空间')
const input = ref<InputInst>()
const name = ref(''), busy = ref(false), failure = ref('')
const requests = new Map<string, string>()
let active = true

watch(input, field => field?.focus(), { flush: 'post' })
watch(name, () => { failure.value = '' })
watch([() => auth.user?.membership_id, () => auth.viewEpoch, () => route.path], cancel, { flush: 'sync' })
onBeforeUnmount(() => { active = false })

function cancel() {
  if (!active) return
  active = false
  emit('cancel')
}

function enter(event: KeyboardEvent) {
  if (event.isComposing || event.keyCode === 229) return
  event.preventDefault()
  void create()
}

async function create() {
  const label = name.value.trim()
  if (!active || !label || busy.value) return
  // Retry a lost response with the same creation ID, even if the label was edited and restored.
  const request = requests.get(label) || crypto.randomUUID()
  requests.set(label, request)
  busy.value = true
  failure.value = ''
  try {
    const space = await createSpace(label, request, props.connector ? 'browser' : 'managed')
    if (!active) return
    active = false
    refreshWorkspaceNavigation()
    emit('created', space)
  } catch (error) {
    if (active) failure.value = (error as Error).message
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <NModal show preset="card" :title="title" :aria-label="title" class="workspace-create-dialog"
    :auto-focus="false" :mask-closable="!busy" :close-on-esc="!busy" :closable="!busy"
    @update:show="show => { if (!show && !busy) cancel() }">
    <label class="workspace-create-name">
      空间名称
      <NInput ref="input" v-model:value="name" clearable :disabled="busy" maxlength="120"
        :input-props="{ 'aria-label': '空间名称' }" placeholder="例如：海上风机基础复核" @keydown.enter="enter" />
    </label>
    <p v-if="connector" class="workspace-create-hint">先创建工作空间，再到桌面连接器中选择本地文件夹。</p>
    <p v-else-if="desktop.basePath" class="workspace-create-hint">本地文件夹将创建在以下目录
      <code>{{ desktop.basePath }}</code>
    </p>
    <p v-if="failure" role="alert" class="workspace-create-error">{{ failure }}</p>
    <template #footer>
      <div class="workspace-create-actions">
        <NButton :disabled="busy" @click="cancel">取消</NButton>
        <NButton type="primary" :loading="busy" :disabled="!name.trim()" @click="create">
          {{ connector ? '继续连接' : '创建' }}
        </NButton>
      </div>
    </template>
  </NModal>
</template>

<style>
.workspace-create-dialog.n-card { width: min(480px, calc(100vw - 24px)); max-height: 90dvh; overflow: auto; }
.workspace-create-name { display: grid; gap: 8px; }
.workspace-create-hint, .workspace-create-error { margin: 10px 0 0; font-size: 13px; color: var(--text-muted); overflow-wrap: anywhere; }
.workspace-create-hint code { display: block; margin-top: 3px; }
.workspace-create-error { color: var(--danger, #c13737); }
.workspace-create-actions { display: flex; flex-wrap: wrap; justify-content: flex-end; gap: 8px; }
</style>

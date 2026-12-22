<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { Files, FolderOpen } from 'lucide-vue-next'
import { NButton, NModal, useMessage } from 'naive-ui'
import type { OpenFolderResult, WorkspaceChoice } from '../api/workspaces'
import { useWorkspaceDesktop } from '../stores/workspaceDesktop'

const props = defineProps<{ space: WorkspaceChoice; sidebar?: boolean }>()
const emit = defineEmits<{ manage: [] }>()
const desktop = useWorkspaceDesktop(), toast = useMessage()
const binding = ref<OpenFolderResult>()
const needsOriginal = computed(() => binding.value?.source === 'browser' || binding.value?.source === 'chosen')
let controller: AbortController | undefined
function reset() {
  controller?.abort()
  controller = undefined
  binding.value = undefined
}
watch([() => props.space.id, () => desktop.available], reset, { flush: 'sync' })
onBeforeUnmount(reset)

async function open(action?: 'choose' | 'create') {
  if (desktop.opening || desktop.checking) return
  if (!desktop.available) {
    emit('manage')
    return
  }
  const request = new AbortController()
  controller = request
  try {
    const result = await desktop.open(props.space.id, action, request.signal)
    if (result && !request.signal.aborted && result.status !== 'cancelled') {
      binding.value = result.status === 'needs_binding' ? result : undefined
    }
  } catch (error) {
    if (!request.signal.aborted && (error as Error).name !== 'AbortError') toast.error((error as Error).message)
  } finally {
    if (controller === request) controller = undefined
  }
}
defineExpose({ open })
</script>

<template>
  <button v-if="!sidebar && desktop.available" type="button" class="icon-button ws-folder-open"
    :aria-label="'打开 ' + space.name + ' 的本地文件夹'" title="打开本地文件夹"
    :disabled="desktop.opening" @click="open()">
    <FolderOpen :size="17" />
  </button>
  <button v-if="!sidebar" type="button" class="icon-button" aria-label="打开空间文件与产物"
    title="管理空间文件与产物" @click="emit('manage')">
    <component :is="desktop.available ? Files : FolderOpen" :size="17" />
  </button>
  <NModal :show="!!binding" preset="card" title="关联空间文件夹" aria-label="关联空间文件夹" class="ws-modal"
    :mask-closable="!desktop.opening" :close-on-esc="!desktop.opening" :closable="!desktop.opening"
    @update:show="value => { if (!value) reset() }">
    <p v-if="binding?.reason === 'missing'">“{{ space.name }}”的原文件夹已移动或无法访问，请重新关联。</p>
    <p v-else-if="binding?.source === 'browser'">“{{ space.name }}”只保存了浏览器目录记录。关联原文件夹后，即可在资源管理器中直接打开。</p>
    <p v-else>“{{ space.name }}”尚未关联本机目录。可以选择已有文件夹，也可以创建本地文件夹。</p>
    <p v-if="!needsOriginal && desktop.basePath">默认位置 <code>{{ desktop.basePath }}</code></p>
    <template #footer>
      <div class="ws-modal-actions">
        <NButton :disabled="desktop.opening" @click="reset">取消</NButton>
        <NButton v-if="!needsOriginal" :disabled="desktop.opening" @click="open('create')">创建本地文件夹</NButton>
        <NButton type="primary" :loading="desktop.opening" @click="open('choose')">
          {{ needsOriginal ? '关联原文件夹' : '关联已有文件夹' }}
        </NButton>
      </div>
    </template>
  </NModal>
</template>

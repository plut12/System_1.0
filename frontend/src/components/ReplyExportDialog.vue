<script setup lang="ts">
import { computed, inject, onMounted, ref, watch } from 'vue'
import { NButton, NModal } from 'naive-ui'
import { listTools, type ToolDefinition } from '../api/tools'
import { toolChoice, type CapabilityChoice } from '../api/turnCapabilities'
import { documentFormats } from '../lib/toolShortcuts'
import { connectorStatus } from '../api/workspaceConnector'
import type { WorkspaceHost } from '../api/workspaces'

const props = defineProps<{ messageId: string; content: string; canExport?: boolean; evidenceReport?: boolean; busy?: boolean }>()
const emit = defineEmits<{ close: []; download: []; report: []; submit: [choice: CapabilityChoice] }>()
const tools = ref<ToolDefinition[]>([])
const formats = computed(() => tools.value.filter(t => documentFormats.includes(t.key) && t.direct_supported))
const loading = ref(false), error = ref('')
const workspace = inject<WorkspaceHost | null>('project-workspace', null)
const delivery = ref('在本会话创建文件。')
watch(() => workspace?.selection.value?.id, () => emit('close'))
async function resolveDelivery() {
  const project = workspace?.selection.value
  if (!project) return
  try {
    const { binding } = await connectorStatus(project.id)
    delivery.value = binding?.status === 'connected'
      ? '存入「' + project.name + '」，并排队写回「' + (binding.device_name || '已绑定设备') + '」' + (binding.online ? '。' : '（当前离线）。')
      : '存入「' + project.name + '」。当前没有已连接的设备。'
  } catch {
    delivery.value = '存入「' + project.name + '」。暂时无法核实设备状态，如已绑定设备将排队写回。'
  }
}
async function loadFormats() {
  if (!props.canExport || props.evidenceReport) return
  loading.value = true
  error.value = ''
  try { [tools.value] = await Promise.all([listTools(), resolveDelivery()]) }
  catch { error.value = '暂时无法查询可用格式。' }
  finally { loading.value = false }
}
function submit(tool: ToolDefinition) {
  if (!props.canExport || props.busy || !tool.direct_available) return
  const choice = toolChoice(tool)
  choice.selection.source_message_id = props.messageId
  emit('submit', choice)
  emit('close')
}
onMounted(loadFormats)
</script>

<template>
  <NModal show preset="card" title="导出当前回复" class="form-modal" style="width:min(470px,94vw)" @update:show="show => !show && emit('close')">
    <div class="reply-origin">{{ content.slice(0, 140) }}{{ content.length > 140 ? '…' : '' }}</div>
    <div class="export-actions">
      <NButton @click="emit('download'); emit('close')">下载 Markdown</NButton>
      <span>保存当前回复到本机</span>
      <template v-if="evidenceReport">
        <NButton :disabled="busy" @click="emit('report'); emit('close')">用所选引文生成报告</NButton>
        <span>选择引文后重新撰写，保留来源权限校验。</span>
      </template>
      <template v-else-if="canExport">
        <span v-if="loading" role="status">正在核对可用格式…</span>
        <span v-else-if="error" role="alert">{{ error }}<NButton text @click="loadFormats">重试</NButton></span>
        <span v-else-if="!formats.length">当前仅支持本地下载。</span>
        <template v-for="tool in formats" :key="tool.key">
          <NButton :disabled="busy || !tool.direct_available" @click="submit(tool)">生成 {{ tool.key === 'export-docx' ? 'Word' : 'PDF' }}</NButton>
          <span>{{ tool.direct_available ? delivery : tool.unavailable_reason || '暂不可用' }}</span>
        </template>
      </template>
    </div>
  </NModal>
</template>

<style scoped>
.reply-origin { padding:12px; margin-bottom:18px; background:var(--surface-soft); border-radius:8px; overflow-wrap:anywhere }
.export-actions { display:grid; grid-template-columns:auto 1fr; align-items:center; gap:12px; font-size:13px; color:var(--text-muted) }
.export-actions [role] { grid-column:1 / -1 }
@media (max-width: 490px) { .export-actions { grid-template-columns:1fr; gap:8px } }
</style>

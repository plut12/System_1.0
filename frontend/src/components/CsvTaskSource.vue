<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { listEntries } from '../api/workspaces'
import { connectorStatus, localFiles, type ConnectorBinding } from '../api/workspaceConnector'
import type { CSVDeliveryMode, CSVSource } from '../api/turnCapabilities'

const props = defineProps<{ workspace?: string; source?: CSVSource; deliveryMode?: CSVDeliveryMode; allowProjects?: boolean; allowDevices?: boolean; disabled?: boolean }>()
const emit = defineEmits<{ change: [source: CSVSource | undefined]; delivery: [mode: CSVDeliveryMode]; available: [workspace: string | null] }>()
const options = ref<{ id: string; name: string; source: CSVSource }[]>([])
const busy = ref(false)
const device = ref<ConnectorBinding | null>(null)
const deviceHint = ref('')
const selected = computed(() => {
  if (props.source?.kind === 'workspace_entry') return `project:${props.source.entry_id}`
  if (props.source?.kind === 'local_node') return `device:${props.source.node_id}:${props.source.sha256}`
  return ''
})

async function collect<T>(read: (page: number) => Promise<{ items: T[]; total: number }>): Promise<T[]> {
  const found: T[] = []
  for (let page = 1, total = 1; found.length < total; page++) {
    const result = await read(page)
    if (!result.items.length) break
    total = result.total
    found.push(...result.items)
  }
  return found
}

watch(() => [props.workspace, props.allowProjects, props.allowDevices] as const, async ([workspace, projects, devices], _, cleanup) => {
  device.value = null
  emit('available', null)
  deviceHint.value = workspace ? '正在核对项目绑定的设备…' : ''
  if (!workspace || !projects || !devices) {
    deviceHint.value = !workspace ? '' : !projects ? '当前部署仅支持在个人会话中执行 CSV 统计。' : '当前部署仅支持服务器文件和服务器交付。'
    return
  }
  let current = true
  cleanup(() => { current = false })
  try {
    const { binding, writable } = await connectorStatus(workspace)
    if (!current) return
    if (writable && binding?.status === 'connected' && binding.create_only === true) {
      device.value = binding
      emit('available', workspace)
      deviceHint.value = ''
    } else {
      deviceHint.value = binding?.status === 'connected' && writable
        ? '升级项目设备的连接器后可新建副本。' : '设备交付需要可写项目和已绑定的设备。'
    }
  } catch {
    if (current) deviceHint.value = '暂时无法确认设备能力，可选择仅服务器。'
  }
}, { immediate: true })

watch(() => [props.workspace, props.allowProjects, props.allowDevices] as const, async ([workspace, projects, devices], previous, cleanup) => {
  if (previous?.[0] && workspace !== previous[0]) emit('change', undefined)
  options.value = []
  busy.value = false
  if (!workspace || !projects) return
  let current = true
  cleanup(() => { current = false })
  busy.value = true
  const [project, device] = await Promise.allSettled([
    collect(page => listEntries(workspace, { page, q: '.csv' })),
    devices ? collect(page => localFiles(workspace, '.csv', page)) : Promise.resolve([]),
  ])
  if (!current) return
  if (project.status === 'fulfilled') options.value.push(...project.value.filter(item => item.file_id && /\.csv$/i.test(item.name))
    .map(item => ({ id: `project:${item.id}`, name: `项目 · ${item.relative_path}`,
      source: { kind: 'workspace_entry' as const, entry_id: item.id } })))
  if (device.status === 'fulfilled') options.value.push(...device.value.filter(item => /\.csv$/i.test(item.relative_path))
    .map(item => ({ id: `device:${item.id}:${item.sha256}`, name: `设备 · ${item.relative_path}`,
      source: { kind: 'local_node' as const, node_id: item.id, sha256: item.sha256 } })))
  busy.value = false
}, { immediate: true })
</script>

<template>
  <label>CSV 来源
    <select v-if="workspace" :value="selected" :disabled="disabled || busy || !allowProjects"
      @change="emit('change', options.find(option => option.id === ($event.target as HTMLSelectElement).value)?.source)">
      <option value="">本条会话附件</option>
      <option v-if="selected && !options.some(item => item.id === selected)" :value="selected">已选择的文件版本</option>
      <option v-for="item in options" :key="item.id" :value="item.id">{{ item.name }}</option>
    </select>
    <small v-else>添加一份 CSV 附件</small>
  </label>
  <label>结果交付
    <select :value="deliveryMode || 'server_only'" :disabled="disabled"
      @change="emit('delivery', ($event.target as HTMLSelectElement).value as CSVDeliveryMode)">
      <option value="server_only">仅服务器</option>
      <option v-if="device || deliveryMode === 'create_only'" value="create_only" :disabled="!device">另在{{ device?.device_name || '项目设备' }}新建副本</option>
    </select>
  </label>
  <small v-if="deviceHint">{{ deviceHint }}</small>
  <small v-if="deliveryMode === 'create_only' && device">同名时另存，保留已有文件。</small>
</template>

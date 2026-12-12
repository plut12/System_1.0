<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { listEntries } from '../api/workspaces'
import { localFiles } from '../api/workspaceConnector'
import type { CSVSource } from '../api/turnCapabilities'

const props = defineProps<{ workspace?: string; source?: CSVSource; disabled?: boolean }>()
const emit = defineEmits<{ change: [source: CSVSource | undefined] }>()
const options = ref<{ id: string; name: string; source: CSVSource }[]>([])
const busy = ref(false)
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

watch(() => props.workspace, async (workspace, previous, cleanup) => {
  if (previous && workspace !== previous) emit('change', undefined)
  options.value = []
  if (!workspace) return
  let current = true
  cleanup(() => { current = false })
  busy.value = true
  const [project, device] = await Promise.allSettled([
    collect(page => listEntries(workspace, { page, q: '.csv' })),
    collect(page => localFiles(workspace, '.csv', page)),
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
    <select v-if="workspace" :value="selected" :disabled="disabled || busy"
      @change="emit('change', options.find(option => option.id === ($event.target as HTMLSelectElement).value)?.source)">
      <option value="">本条会话附件</option>
      <option v-if="selected && !options.some(item => item.id === selected)" :value="selected">已选择的文件版本</option>
      <option v-for="item in options" :key="item.id" :value="item.id">{{ item.name }}</option>
    </select>
    <small v-else>添加一份 CSV 附件</small>
  </label>
</template>

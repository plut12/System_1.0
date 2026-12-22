<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { Sheet } from 'lucide-vue-next'
import { listTools } from '../api/tools'
import { toolChoice, type CapabilityChoice } from '../api/turnCapabilities'
import type { Attachment } from '../api/conversation'

const props = defineProps<{ file: Attachment; disabled: boolean; inProject: boolean }>()
const emit = defineEmits<{ select: [choice: CapabilityChoice] }>()
const choice = ref<CapabilityChoice>()
const reason = computed(() => {
  if (props.file.status !== 'ready') return '请等待附件就绪'
  if (choice.value?.reason) return choice.value.reason
  if (props.inProject && !choice.value?.csvScope?.projects) return '当前仅支持个人会话统计'
  return ''
})
onMounted(async () => {
  try {
    const csv = (await listTools()).find(t => t.direct_supported && t.key === 'csv_statistics')
    if (csv) choice.value = toolChoice(csv)
  } catch { /* 获取可选操作失败时不打断附件问答。 */ }
})
</script>

<template>
  <div v-if="choice" class="csv-shortcut">
    <button type="button" :disabled="disabled || !!reason" @click="emit('select', choice)">
      <Sheet :size="15" />统计 CSV
    </button>
    <small>{{ reason || '统计行数、缺失值和数值范围，授权后生成摘要。' }}</small>
  </div>
</template>

<style scoped>
.csv-shortcut { display:flex; flex-wrap:wrap; align-items:center; gap:6px 10px; color:var(--text-muted); margin:4px 0 }
.csv-shortcut button { display:inline-flex; align-items:center; gap:6px; padding:5px 10px; border:1px solid var(--border-soft); color:var(--accent); background:var(--accent-soft); border-radius:8px; cursor:pointer }
.csv-shortcut button:disabled { cursor:default; color:var(--text-muted); background:var(--surface-soft) }
</style>

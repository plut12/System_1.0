<script setup lang="ts">
import { ref } from 'vue'
import { NButton, NModal } from 'naive-ui'
import { BookOpen } from 'lucide-vue-next'
import { api } from '../api/client'

const props = defineProps<{ sourceId: string; cli?: boolean }>()
const emit = defineEmits<{ expired: [] }>()
const open = ref(false), busy = ref(false), error = ref('')
const copy = ref<{ title: string; text: string; source: string; truncated: boolean }>()
async function review() {
  if (busy.value) return
  open.value = busy.value = true
  copy.value = undefined
  error.value = ''
  try {
    const data = await api<NonNullable<typeof copy.value>>('/integrations/sources/' + encodeURIComponent(props.sourceId))
    if (open.value) copy.value = data
  } catch (e) {
    error.value = (e as Error).message || '无法核对本次资料'
    if ([403, 404].includes((e as { status?: number }).status ?? 0)) emit('expired')
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <NButton text type="primary" size="small" :disabled="busy" @click="review">
    <template #icon><BookOpen :size="15" /></template>{{ cli ? '查看本次飞书技能' : '查看本次使用的资料' }}
  </NButton>
  <NModal v-model:show="open" preset="card" :title="cli ? '本次飞书技能' : '本次使用的资料'" :style="{ width: 'min(580px, 94vw)' }" @after-leave="copy = undefined">
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-else-if="busy" role="status">正在核对访问权限…</p>
    <div v-else-if="copy" class="source-review">
      <strong>{{ copy.title }}</strong>
      <small>{{ copy.source }}</small>
      <p v-if="cli">这里显示提交任务时选择的技能和要求。飞书命令及结果见本次任务的执行记录。</p>
      <p v-else>这里显示提交任务时的{{ copy.truncated ? '截取片段' : '文本副本' }}，原文后续修改不会同步。</p>
      <div tabindex="0">{{ copy.text }}</div>
    </div>
  </NModal>
</template>

<style scoped>
.source-review { overflow-wrap: anywhere; line-height: 1.75; }
.source-review small { display: block; color: var(--text-secondary); }
.source-review div { max-height: 50vh; overflow-y: auto; white-space: pre-wrap; }
</style>

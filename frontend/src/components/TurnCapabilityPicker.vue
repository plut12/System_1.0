<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { NInput, NModal, NSpin } from 'naive-ui'
import { agentCatalog } from '../api/agents'
import { listSkills } from '../api/skills'
import { listTools } from '../api/tools'
import { expertChoice, operationChoices, skillChoice, toolChoice, type CapabilityChoice } from '../api/turnCapabilities'
import { useAuth } from '../stores/auth'

const props = defineProps<{ filter?: 'expert' | 'skill' }>()
const emit = defineEmits<{ select: [choice: CapabilityChoice]; close: [] }>()
const auth = useAuth(), query = ref(''), items = ref<CapabilityChoice[]>([]), errors = ref(''), loading = ref(true)
const labels = { expert: '专家', skill: '技能', tool: '工具', review: '文稿操作' }
const matches = computed(() => items.value.filter(({ selection, label }) =>
  (!props.filter || selection.kind === props.filter || (props.filter === 'skill' && selection.kind === 'review'))
  && (label + selection.key + labels[selection.kind]).toLowerCase().includes(query.value.trim().toLowerCase())))
async function load() {
  loading.value = true
  const results = await Promise.allSettled([
    auth.can('agents:use') ? agentCatalog().then(x => x.items.flatMap(a => [expertChoice(a), ...operationChoices(a)])) : [],
    auth.can('skills:use') ? listSkills().then(rows => rows.map(s => skillChoice(s))) : [],
    auth.can('agents:use') ? listTools().then(rows => rows.filter(t => t.direct_supported).map(toolChoice)) : [],
  ])
  items.value = results.flatMap(r => r.status === 'fulfilled' ? r.value : [])
  errors.value = results.filter(r => r.status === 'rejected').map(r => String(r.reason)).join('；')
  loading.value = false
}
onMounted(load)
</script>
<template>
  <NModal show preset="card" title="本条对话使用的能力" style="width: min(520px, 95vw)" closable @close="emit('close')" @update:show="v => !v && emit('close')">
    <NInput v-model:value="query" autofocus clearable placeholder="搜索专家、技能或工具动作" />
    <NSpin :show="loading"><div class="turn-options">
      <button v-for="item in matches" :key="(item.selection.parent_id || '') + item.selection.kind + item.selection.key" type="button" :disabled="!!item.reason" @click="emit('select', item)">
        <strong>{{ item.label }}</strong><small>{{ item.reason || (item.releaseNo ? `发布 v${item.releaseNo}` : labels[item.selection.kind]) }}</small>
      </button>
      <p v-if="!loading && !matches.length">没有匹配的能力项</p>
      <p v-if="errors" role="alert">{{ errors }} <button type="button" @click="load">重试</button></p>
    </div></NSpin>
  </NModal>
</template>
<style scoped>
.turn-options{display:grid;gap:4px;max-height:52vh;overflow:auto;margin-top:12px}.turn-options>button{display:flex;justify-content:space-between;align-items:center;gap:12px;text-align:left;padding:10px;border:0;border-radius:6px;background:var(--surface);color:inherit;cursor:pointer}.turn-options>button:hover,.turn-options>button:focus-visible{background:var(--surface-soft)}.turn-options small{color:var(--text-muted)}.turn-options>button:disabled{opacity:.6;cursor:default}
</style>

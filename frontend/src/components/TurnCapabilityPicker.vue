<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { NInput, NModal, NSpin } from 'naive-ui'
import { agentCatalog } from '../api/agents'
import type { ChatSkill } from '../api/conversation'
import { listSkills } from '../api/skills'
import { listTools } from '../api/tools'
import { expertChoice, matchesSkill, operationChoices, skillChoice, toolChoice, type CapabilityChoice } from '../api/turnCapabilities'
import { useAuth } from '../stores/auth'

const props = defineProps<{ filter?: 'expert' | 'skill'; codeBlockedReason?: string }>()
const emit = defineEmits<{ select: [choice: CapabilityChoice]; close: [] }>()
type PickerItem = CapabilityChoice | ChatSkill
const auth = useAuth(), query = ref(''), items = ref<PickerItem[]>([]), errors = ref(''), loading = ref(true)
const labels = { expert: '专家', skill: '技能', tool: '工具', review: '文稿操作' }
const matches = computed(() => {
  const term = query.value.trim().toLowerCase()
  return items.value.filter(item => {
    const kind = 'selection' in item ? item.selection.kind : 'skill'
    if (props.filter && kind !== props.filter && !(props.filter === 'skill' && kind === 'review')) return false
    if (labels[kind].includes(term)) return true
    if (!('selection' in item)) return matchesSkill(item, term)
    return (item.label + item.selection.key + (item.codeMode ? '自主编程 Python' : '')).toLowerCase().includes(term)
  })
    // 用途说明只用于目录搜索，选中时只交付绑定版本的能力。
    .map(item => 'selection' in item ? item : skillChoice(item, auth.can('agents:use')))
    .sort((a, b) => Number(!!b.codeMode) - Number(!!a.codeMode))
})
async function load() {
  loading.value = true
  const results = await Promise.allSettled([
    auth.can('agents:use') ? agentCatalog().then(x => x.items.flatMap(a => [expertChoice(a), ...operationChoices(a)])) : [],
    auth.can('skills:use') ? listSkills() : [],
    auth.can('agents:use') ? listTools().then(rows => rows.filter(t =>
      t.key === 'sandbox_code' ? t.available === true && auth.can('execution:sandbox_code') : t.direct_supported
    ).map(toolChoice)) : [],
  ])
  items.value = results.flatMap<PickerItem>(r => r.status === 'fulfilled' ? r.value : [])
  errors.value = results.filter(r => r.status === 'rejected').map(r => String(r.reason)).join('；')
  loading.value = false
}
onMounted(load)
</script>
<template>
  <NModal show preset="card" title="本条对话使用的能力" style="width: min(520px, 95vw)" closable @close="emit('close')" @update:show="v => !v && emit('close')">
    <NInput v-model:value="query" autofocus clearable placeholder="搜索专家、技能或工具动作" />
    <NSpin :show="loading"><div class="turn-options">
      <button v-for="item in matches" :key="(item.selection.parent_id || '') + item.selection.kind + item.selection.key" type="button"
        :disabled="!!item.reason || (!!item.codeMode && !!codeBlockedReason)" @click="emit('select', item)">
        <strong>{{ item.label }}</strong>
        <small v-if="item.codeMode">{{ codeBlockedReason || '仅本条 · 授权后由智能体自主编程，离线运行 Python' }}</small>
        <small v-else>{{ item.reason || (item.releaseNo ? `发布 v${item.releaseNo}` : labels[item.selection.kind]) }}</small>
      </button>
      <p v-if="!loading && !matches.length">没有匹配的能力项</p>
      <p v-if="errors" role="alert">{{ errors }} <button type="button" @click="load">重试</button></p>
    </div></NSpin>
  </NModal>
</template>
<style scoped>
.turn-options{display:grid;gap:4px;max-height:52vh;overflow:auto;margin-top:12px}.turn-options>button{display:flex;justify-content:space-between;align-items:center;gap:12px;text-align:left;padding:10px;border:0;border-radius:6px;background:var(--surface);color:inherit;cursor:pointer}.turn-options>button:hover,.turn-options>button:focus-visible{background:var(--surface-soft)}.turn-options small{color:var(--text-muted)}.turn-options>button:disabled{opacity:.6;cursor:default}
</style>

<!-- 欢迎页展示可用专家与示例，选择结果由当前草稿持有。 -->
<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { NSpin } from 'naive-ui'
import { ArrowDownLeft, Bot, Check, ChevronRight } from 'lucide-vue-next'
import { agentCatalog, type AgentDefinition } from '../api/agents'
import type { DraftExpert } from '../lib/conversationDrafts'

const props = defineProps<{ selected?: DraftExpert; disabled?: boolean }>()
const emit = defineEmits<{
  select: [key: string, releaseId: string | undefined, name: string]
  'show-all': []
  example: [text: string]
}>()
const agents = ref<AgentDefinition[]>([]), loading = ref(true), error = ref(false)
let controller: AbortController | undefined

function isSelected(agent: AgentDefinition) {
  return agent.key === props.selected?.key && agent.release_id === props.selected?.releaseId
}
const selectedAgent = computed(() => agents.value.find(isSelected))
const visibleAgents = computed(() => {
  const recommended = agents.value.slice(0, 3)
  const selected = selectedAgent.value
  return selected && !recommended.includes(selected) ? [...recommended.slice(0, 2), selected] : recommended
})
const examples = computed(() => [...new Set(selectedAgent.value?.examples.filter(value => value.trim()) || [])].slice(0, 2))

async function load() {
  controller?.abort()
  const request = new AbortController()
  controller = request
  loading.value = true
  error.value = false
  try {
    const result = await agentCatalog(request.signal)
    if (!request.signal.aborted) agents.value = result.items
  } catch {
    if (!request.signal.aborted) error.value = true
  } finally {
    if (!request.signal.aborted) loading.value = false
  }
}
onMounted(load)
onUnmounted(() => controller?.abort())
</script>

<template>
  <section class="home-expert-choices" aria-label="欢迎页专家" :aria-busy="loading">
    <div v-if="loading" class="expert-choice-status" role="status"><NSpin :size="14" />正在加载可用专家</div>
    <div v-else-if="error" class="expert-choice-status" role="status">暂时无法加载专家 <button type="button" class="expert-choice-link" :disabled="disabled" @click="load">重试</button></div>
    <div v-else-if="!agents.length" class="expert-choice-status" role="status">当前暂无可用专家</div>
    <template v-else>
      <div class="expert-choice-bar">
        <div class="expert-choice-grid" role="group" aria-label="快速选择专家">
          <button v-for="agent in visibleAgents" :key="agent.id" type="button" class="expert-choice-card"
            :aria-label="`选择专家 ${agent.name}`" :aria-pressed="isSelected(agent)" :disabled="disabled"
            @click="emit('select', agent.key, agent.release_id, agent.name)">
            <Bot :size="17" />
            <span><strong>{{ agent.name }}</strong><small v-if="agent.tags.length">{{ agent.tags.slice(0, 2).join(' · ') }}</small></span>
            <Check v-if="isSelected(agent)" class="expert-choice-check" :size="15" />
          </button>
        </div>
        <button type="button" class="expert-choice-link" :disabled="disabled" @click="emit('show-all')">全部专家<ChevronRight :size="15" /></button>
      </div>
      <div v-if="examples.length" class="expert-choice-examples" role="group" aria-label="专家任务示例">
        <button v-for="example in examples" :key="example" type="button" :title="example" :disabled="disabled" @click="emit('example', example)">
          <ArrowDownLeft :size="14" /><span>{{ example }}</span>
        </button>
      </div>
    </template>
  </section>
</template>

<style scoped>
.home-expert-choices {
  width: calc(100% - 2 * var(--chat-gutter));
  max-width: var(--composer-width);
  margin-inline: auto;
  flex: 0 0 auto;
  display: grid;
  gap: 8px;
}
.expert-choice-bar { display: flex; align-items: center; gap: 10px; }
.expert-choice-grid { flex: 1; display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 150px), 1fr)); gap: 8px; }
.expert-choice-card {
  display: flex; align-items: center; gap: 8px; min-width: 0; min-height: 44px; padding: 7px 10px;
  text-align: left; color: var(--text-secondary); border: 1px solid var(--border); border-radius: 9px; background: var(--surface);
}
.expert-choice-card > svg { flex: none; color: var(--accent); }
.expert-choice-card > span { min-width: 0; flex: 1; }
.expert-choice-card strong, .expert-choice-card small { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.expert-choice-card strong { font-size: 13px; font-weight: 600; }
.expert-choice-card small { font-size: 11px; color: var(--text-muted); margin-top: 2px; }
.expert-choice-card[aria-pressed="true"] { color: var(--accent); border-color: var(--border-accent); background: var(--accent-soft); }
.expert-choice-card:hover:not(:disabled) { border-color: var(--border-accent); }
.expert-choice-link {
  display: inline-flex; align-items: center; gap: 2px; flex-shrink: 0; min-height: 32px;
  padding: 4px 7px; border: 0; background: transparent; color: var(--accent); border-radius: 6px; font-size: 12px;
}
.expert-choice-link:hover:not(:disabled) { background: var(--surface-hover); }
.expert-choice-examples { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 250px), 1fr)); gap: 8px; }
.expert-choice-examples button {
  display: flex; align-items: center; gap: 6px; min-width: 0; padding: 6px 9px;
  text-align: left; border: 1px solid var(--border-soft); border-radius: 8px; background: var(--surface); color: var(--text-secondary); font-size: 12px;
}
.expert-choice-examples button:hover:not(:disabled) { color: var(--accent); border-color: var(--border-accent); }
.expert-choice-examples span { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.expert-choice-examples svg { flex: none; }
.home-expert-choices button:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.expert-choice-status { display: flex; align-items: center; justify-content: center; gap: 7px; min-height: 44px; color: var(--text-muted); font-size: 13px; }
@media (max-width: 600px) {
  .expert-choice-bar { display: grid; gap: 3px; }
  .expert-choice-link { justify-self: end; }
  .expert-choice-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
</style>

<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { NButton, NModal } from 'naive-ui'
import { ArrowUpRight, Bookmark, MessageSquareText } from 'lucide-vue-next'
import type { AgentDefinition } from '../api/agents'
import { expertChoice, operationChoices, type CapabilityChoice } from '../api/turnCapabilities'
import { taskGuide } from '../lib/researchTask'
import ExpertAvatar from './ExpertAvatar.vue'
import ResearchTaskForm from './ResearchTaskForm.vue'

const props = defineProps<{
  agent: AgentDefinition
  busy: boolean
  saved: boolean
  saving: boolean
  canChat: boolean
  conversations: { id: string; title: string }[]
}>()
const open = defineModel<boolean>('open', { required: true })
const destination = defineModel<string>('destination', { required: true })
const emit = defineEmits<{ summon: [input?: number | string]; save: []; use: [choice: CapabilityChoice] }>()
const turnOpen = ref(false), destinationInput = ref<HTMLSelectElement>()
const category = computed(() => props.agent.presentation?.category_label || props.agent.category)
const description = computed(() => props.agent.presentation?.description || props.agent.description)
const intro = computed(() => {
  const text = props.agent.subtitle?.replace(/(?: · )?WorkBuddy [\w.-]+$/, '').trim()
  return text && ![props.agent.name, props.agent.presentation?.alias, description.value].includes(text) ? text : ''
})
const guide = computed(() => taskGuide(props.agent))
const operations = computed(() => operationChoices(props.agent))
const stages = computed(() => props.agent.executor_key === 'workbuddy' ? [] : props.agent.steps)
const abilities = computed(() => props.agent.abilities.filter(ability => ![
  '按角色指令处理任务', '按需读取包内技能和资料，使用本系统允许的工具',
].includes(ability)))

watch(open, value => { if (!value) turnOpen.value = false })

async function expandTurn() {
  turnOpen.value = !turnOpen.value
  if (turnOpen.value) {
    await nextTick()
    destinationInput.value?.focus()
  }
}
</script>

<template>
  <NModal v-model:show="open" preset="card" class="expert-detail" role="dialog" :aria-label="agent.name"
    :mask-closable="!busy" :close-on-esc="!busy" :closable="!busy"
    :style="{ width: '760px', maxWidth: 'calc(100vw - 24px)' }">
    <template #header>
      <div class="expert-detail-heading">
        <ExpertAvatar :agent="agent" />
        <div>
          <h2>{{ agent.name }}</h2>
          <p v-if="intro">{{ intro }}</p>
          <p v-if="agent.presentation?.alias && agent.presentation.alias !== agent.name">{{ agent.presentation.alias }}</p>
        </div>
      </div>
    </template>
    <div class="expert-detail-body">
      <div class="expert-detail-intro">
        <p v-if="description" class="expert-detail-description">{{ description }}</p>
        <ul v-if="agent.tags.length" class="expert-detail-tags" aria-label="专家标签">
          <li v-for="tag in agent.tags" :key="tag">{{ tag }}</li>
        </ul>
        <div class="expert-detail-actions">
          <NButton type="primary" :loading="busy" :disabled="!canChat" @click="emit('summon')">召唤专家</NButton>
          <NButton quaternary :loading="saving" :aria-pressed="saved" :disabled="busy" @click="emit('save')">
            <template #icon><Bookmark :size="16" :fill="saved ? 'currentColor' : 'none'" /></template>
            {{ saved ? '已收藏' : '收藏' }}
          </NButton>
          <NButton v-if="canChat" quaternary :aria-expanded="turnOpen" :disabled="busy || !!agent.turn_unavailable_reason"
            :title="agent.turn_unavailable_reason || undefined" @click="expandTurn">本条请专家处理</NButton>
        </div>
        <p v-if="!canChat || agent.turn_unavailable_reason" class="expert-detail-note">{{ !canChat ? '当前角色没有会话权限。' : agent.turn_unavailable_reason }}</p>
        <form v-if="turnOpen" class="expert-detail-destination" @submit.prevent="emit('use', expertChoice(agent))">
          <label>使用位置
            <select ref="destinationInput" v-model="destination">
              <option value="">新对话草稿</option>
              <option v-for="chat in conversations" :key="chat.id" :value="chat.id">{{ chat.title }}</option>
            </select>
          </label>
          <NButton attr-type="submit" size="small" :disabled="busy">带入草稿</NButton>
        </form>
      </div>
      <dl class="expert-detail-meta">
        <div v-if="category"><dt>分类</dt><dd>{{ category }}</dd></div>
        <div v-if="agent.release_no"><dt>发布版本</dt><dd>v{{ agent.release_no }}</dd></div>
        <div v-if="agent.presentation?.source_version"><dt>源包版本</dt><dd>{{ agent.presentation.source_version }}</dd></div>
        <div v-else-if="!agent.release_no && agent.version"><dt>定义修订</dt><dd>v{{ agent.version }}</dd></div>
        <div v-if="agent.presentation?.author"><dt>包作者</dt><dd>{{ agent.presentation.author }}</dd></div>
        <div v-if="guide?.lead"><dt>团队负责人</dt><dd>{{ guide.lead }}</dd></div>
        <div v-if="agent.members?.length"><dt>协作方式</dt><dd>{{ agent.team_execution === 'parallel' ? '受控并行' : '同步委派' }}</dd></div>
      </dl>
      <ResearchTaskForm v-if="open && canChat && guide" :key="agent.id + ':' + agent.release_id"
        :guide="guide" :busy="busy" @append="emit('summon', $event)" />
      <section v-if="agent.examples.length" class="expert-detail-section">
        <h3><MessageSquareText :size="17" />从一个问题开始</h3>
        <ul class="expert-detail-examples">
          <li v-for="(example, index) in agent.examples" :key="index">
            <button type="button" :disabled="busy || !canChat" @click="emit('summon', index)">
              <span>{{ example }}</span><ArrowUpRight :size="17" aria-hidden="true" />
            </button>
          </li>
        </ul>
      </section>
      <section v-if="agent.members?.length" class="expert-detail-section">
        <h3>团队成员</h3>
        <ul class="expert-detail-tags"><li v-for="member in agent.members" :key="member.key">{{ member.name }}</li></ul>
      </section>
      <section v-if="abilities.length || stages.length || operations.length" class="expert-detail-section">
        <h3>专家能力</h3>
        <ul v-if="abilities.length" class="expert-detail-abilities"><li v-for="ability in abilities" :key="ability">{{ ability }}</li></ul>
        <ol v-if="stages.length" class="expert-detail-abilities" aria-label="运行步骤"><li v-for="step in stages" :key="step.key">{{ step.label }}</li></ol>
        <div v-if="operations.length" class="expert-detail-actions">
          <NButton v-for="operation in operations" :key="operation.selection.key" :disabled="!canChat || busy" @click="emit('use', operation)">{{ operation.label }}</NButton>
        </div>
      </section>
      <details class="expert-detail-more">
        <summary>专家信息</summary>
        <dl>
          <div><dt>专家标识</dt><dd>{{ agent.key }}</dd></div>
          <div v-if="agent.presentation?.source_name"><dt>来源角色</dt><dd>{{ agent.presentation.source_name }}</dd></div>
        </dl>
      </details>
    </div>
  </NModal>
</template>

<style scoped>
:global(.expert-detail.n-card) { border-radius: 18px; }
:global(.expert-detail .n-card-header) { border-bottom: 1px solid var(--border-soft); }
:global(.expert-detail .n-card-content) { max-height: min(70dvh, 680px); overflow: auto; overscroll-behavior: contain; }
.expert-detail-heading { --expert-avatar-size: 60px; --expert-avatar-radius: 16px; display: flex; align-items: center; gap: 14px; min-width: 0; }
.expert-detail-heading h2 { margin: 0; font-size: clamp(19px, 3vw, 24px); line-height: 1.3; overflow-wrap: anywhere; }
.expert-detail-heading p { margin: 4px 0 0; color: var(--text-muted); font-size: 13px; overflow-wrap: anywhere; }
.expert-detail-body { display: grid; grid-template-columns: minmax(0, 1fr) minmax(132px, .33fr); column-gap: 24px; padding: 22px 0 0; }
.expert-detail-description { color: var(--text-secondary); font-size: 14px; line-height: 1.75; margin: 0; overflow-wrap: anywhere; }
.expert-detail-tags, .expert-detail-actions { display: flex; gap: 7px; flex-wrap: wrap; margin: 13px 0 0; }
.expert-detail-tags { list-style: none; padding: 0; }
.expert-detail-tags li { padding: 4px 9px; border-radius: 6px; background: var(--surface-raised); color: var(--text-secondary); font-size: 12px; overflow-wrap: anywhere; }
.expert-detail-actions { align-items: center; }
.expert-detail-meta { display: grid; align-content: start; gap: 11px; margin: 0; padding: 0 0 0 17px; border-left: 1px solid var(--border); }
.expert-detail-meta dt, .expert-detail-more dt { color: var(--text-muted); font-size: 11px; }
.expert-detail-meta dd, .expert-detail-more dd { margin: 2px 0 0; color: var(--text-secondary); font-size: 13px; overflow-wrap: anywhere; }
.expert-detail-note { margin: 10px 0 0; font-size: 12px; color: var(--text-secondary); }
.expert-detail-destination { display: flex; align-items: end; gap: 8px; margin-top: 14px; padding: 10px; border-radius: 9px; background: var(--surface-raised); }
.expert-detail-destination label { flex: 1; min-width: 0; color: var(--text-secondary); font-size: 12px; }
.expert-detail-destination select { display: block; width: 100%; margin-top: 5px; min-height: 29px; border: 1px solid var(--border); border-radius: 5px; background: var(--surface); color: var(--text-primary); }
.expert-detail-section, .expert-detail-more { grid-column: 1 / -1; margin-top: 20px; padding-top: 17px; border-top: 1px solid var(--border-soft); }
.expert-detail-section h3 { display: flex; align-items: center; gap: 7px; margin: 0 0 10px; font-size: 15px; }
.expert-detail-section h3 svg { color: var(--accent); }
.expert-detail-examples { display: grid; gap: 7px; margin: 0; padding: 0; list-style: none; }
.expert-detail-examples button { display: flex; justify-content: space-between; align-items: center; gap: 10px; width: 100%; min-height: 42px; padding: 9px 12px; background: var(--surface-sunken); border: 1px solid var(--border-soft); border-radius: 8px; color: var(--text-primary); font: inherit; font-size: 13px; text-align: left; overflow-wrap: anywhere; cursor: pointer; }
.expert-detail-examples button:hover:not(:disabled) { border-color: var(--border-accent); background: var(--accent-soft); }
.expert-detail-examples button:disabled { cursor: default; color: var(--text-muted); }
.expert-detail-examples svg { flex-shrink: 0; color: var(--accent); }
.expert-detail-abilities { margin: 6px 0; padding-left: 21px; color: var(--text-secondary); font-size: 13px; line-height: 1.7; }
.expert-detail-more summary { cursor: pointer; color: var(--text-secondary); font-size: 13px; }
.expert-detail-more dl { display: grid; gap: 9px; margin: 10px 0 0; }
.expert-detail-examples button:focus-visible, .expert-detail-more summary:focus-visible, .expert-detail-destination select:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: 2px; }
@media (max-width: 540px) {
  .expert-detail-heading { --expert-avatar-size: 48px; }
  .expert-detail-body { display: block; padding-top: 14px; }
  .expert-detail-meta { display: flex; flex-wrap: wrap; gap: 8px 16px; margin-top: 14px; padding: 9px 0 0; border-left: 0; border-top: 1px solid var(--border-soft); }
}
</style>

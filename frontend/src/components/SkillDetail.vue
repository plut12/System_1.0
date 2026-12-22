<script setup lang="ts">
import { computed } from 'vue'
import { NButton } from 'naive-ui'
import { ArrowUpRight, Bookmark, MessageSquareText } from 'lucide-vue-next'
import SkillDetailDialog from './SkillDetailDialog.vue'
import SkillDescription from './SkillDescription.vue'
import { skillVersion } from '../lib/skillPresentation'
import type { ChatSkill, ChatMode } from '../api/conversation'
import { skillUnavailableReason } from '../api/turnCapabilities'

const props = defineProps<{
  skill: ChatSkill
  category: string
  saved: boolean
  saving: boolean
  savingAuto: boolean
  canChat: boolean
  canUseAgents: boolean
  conversations: { id: string; title: string }[]
  examples: string[]
  loadingExamples: boolean
  detailError: string
}>()
const open = defineModel<boolean>('open', { required: true })
const destination = defineModel<string>('destination', { required: true })
const emit = defineEmits<{ use: [example?: string]; save: []; 'toggle-auto': [] }>()

const sourceLabels = { builtin: '系统内置', package: '导入实现包', native: '组织自建' }
const modeLabels: Record<ChatMode, string> = { ask: '仅问答', plan: '规划执行' }
const outputLabels = { markdown: 'Markdown 文本', structured: '结构化结果', artifact: 'Markdown 文件' }
const unavailableReason = computed(() => skillUnavailableReason(props.skill, props.canUseAgents)
  || (!props.canChat ? '当前角色没有会话权限。' : ''))
const canUse = computed(() => !unavailableReason.value)
const runtime = computed(() => props.skill.runtime?.mode === 'tool_guided' ? props.skill.runtime : undefined)
const attachments = computed(() => {
  if (!runtime.value) return ''
  const { min_attachments: min, max_attachments: max } = runtime.value
  if (max === 0) return '无需附件'
  if (min === max) return `${min} 份附件`
  return `支持 ${min}–${max} 份附件`
})
</script>

<template>
  <SkillDetailDialog v-model:open="open" :skill="skill" :name="skill.name" :stage="skill.stage" :category="category">
    <template #actions>
      <NButton v-if="skill.chat_available" type="primary" :disabled="!canUse" @click="emit('use')">
        <template #icon><MessageSquareText :size="15" /></template>
        在对话中使用
      </NButton>
      <NButton :loading="saving" :aria-pressed="saved" @click="emit('save')">
        <template #icon><Bookmark :size="15" :fill="saved ? 'currentColor' : 'none'" /></template>
        {{ saved ? '从个人列表移除' : '添加到个人列表' }}
      </NButton>
    </template>
    <label v-if="canUse && (conversations.length || destination)" class="skill-detail-destination">
      <span>使用位置</span>
      <select v-model="destination">
        <option value="">新对话草稿</option>
        <option v-for="chat in conversations" :key="chat.id" :value="chat.id">{{ chat.title }}</option>
      </select>
    </label>
    <p v-if="unavailableReason" class="skill-detail-note">{{ unavailableReason }}</p>
    <SkillDescription :text="skill.description" />

    <dl class="skill-detail-meta">
      <div><dt>版本</dt><dd>{{ skillVersion(skill) }}</dd></div>
      <div v-if="skill.source">
        <dt>来源</dt><dd>{{ sourceLabels[skill.source] }}</dd>
        <dd v-if="skill.source_version" class="skill-detail-source-version">源包 {{ skill.source_version }}</dd>
      </div>
      <div v-if="skill.chat_available" class="skill-detail-modes">
        <dt>使用模式</dt>
        <dd>{{ skill.usage_modes?.map(mode => modeLabels[mode]).join('、') || '对话' }}</dd>
      </div>
    </dl>

    <p v-if="detailError" class="inline-error" role="alert">{{ detailError }}</p>
    <p v-else-if="loadingExamples" class="skill-detail-note" role="status">正在加载使用示例…</p>
    <section v-else-if="examples.length" class="skill-detail-section">
      <h3>使用示例</h3>
      <ul class="skill-detail-examples">
        <li v-for="(example, index) in examples" :key="index">
          <button v-if="canUse" type="button" @click="emit('use', example)">
            <span>{{ example }}</span><ArrowUpRight :size="16" aria-hidden="true" />
          </button>
          <p v-else>{{ example }}</p>
        </li>
      </ul>
    </section>

    <section v-if="runtime" class="skill-detail-section">
      <h3>运行要求</h3>
      <p class="skill-detail-note">{{ attachments }}<template v-if="runtime.resources.length"> · {{ runtime.resources.length }} 项包内资源</template> · {{ outputLabels[runtime.output.kind] }}</p>
    </section>

    <section v-if="skill.discovery_mode === 'suggested' || skill.auto_enabled" class="skill-detail-preference">
      <div>
        <h3>自动使用</h3>
        <p class="skill-detail-note">开启后，规划任务可按需选用此技能。</p>
      </div>
      <NButton :loading="savingAuto" :aria-pressed="!!skill.auto_enabled" @click="emit('toggle-auto')">
        {{ skill.auto_enabled ? '关闭自动使用' : '允许规划任务按需使用' }}
      </NButton>
    </section>
  </SkillDetailDialog>
</template>

<style scoped>
.skill-detail-note, .skill-detail-section p { margin: 0; }
.skill-detail-destination { display: flex; align-items: center; gap: 9px; min-width: 0; font-size: 13px; color: var(--text-secondary); }
.skill-detail-destination span { flex: 0 0 auto; }
.skill-detail-destination select {
  min-width: 0;
  width: min(250px, 100%);
  padding: 5px 8px;
  border: 1px solid var(--border);
  border-radius: 7px;
  color: var(--text-primary);
  background: var(--surface);
  font: inherit;
}
.skill-detail-note { color: var(--text-muted); font-size: 13px; line-height: 1.55; }
.skill-detail-meta {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 104px), 1fr));
  gap: 9px 14px;
  margin: 0;
  padding: 12px 14px;
  border-block: 1px solid var(--border-soft);
  background: var(--surface-sunken);
}
.skill-detail-meta dt { margin-bottom: 3px; color: var(--text-muted); font-size: 12px; }
.skill-detail-meta dd { margin: 0; color: var(--text-primary); font-weight: 600; overflow-wrap: anywhere; }
.skill-detail-meta .skill-detail-source-version { color: var(--text-muted); font-size: 12px; font-weight: 400; }
.skill-detail-section h3, .skill-detail-preference h3 { margin: 0 0 7px; color: var(--text-primary); font-size: 14px; font-weight: 600; }
.skill-detail-examples { display: grid; gap: 7px; list-style: none; margin: 0; padding: 0; }
.skill-detail-examples button, .skill-detail-examples p {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  width: 100%;
  min-height: 42px;
  padding: 9px 12px;
  color: var(--text-primary);
  text-align: start;
  font: inherit;
  border: 1px solid var(--border-soft);
  border-radius: 9px;
  background: var(--surface);
}
.skill-detail-examples button { cursor: pointer; }
.skill-detail-examples button:hover { background: var(--surface-hover); border-color: var(--border-accent); }
.skill-detail-examples button:focus-visible, .skill-detail-destination select:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.skill-detail-examples span { overflow-wrap: anywhere; }
.skill-detail-examples svg { flex: 0 0 auto; color: var(--accent); }
.skill-detail-preference { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; padding-top: 14px; border-top: 1px solid var(--border-soft); }
.skill-detail-preference h3 { margin-bottom: 3px; }
@media (max-width: 360px) {
  .skill-detail-meta { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .skill-detail-modes { grid-column: 1 / -1; }
}
</style>

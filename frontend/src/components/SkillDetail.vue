<script setup lang="ts">
import { computed } from 'vue'
import { NButton, NModal } from 'naive-ui'
import { ArrowUpRight, Bookmark, Layers, ListChecks, MessageSquareText, X } from 'lucide-vue-next'
import type { ChatSkill, ChatMode } from '../api/conversation'

const props = defineProps<{
  skill: ChatSkill
  category: string
  saved: boolean
  saving: boolean
  savingAuto: boolean
  canChat: boolean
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
const version = computed(() => props.skill.release_no
  ? `发布 v${props.skill.release_no}` : `修订 v${props.skill.version}`)
const canUse = computed(() => props.skill.chat_available && props.canChat)
const unavailableReason = computed(() => !props.skill.chat_available
  ? props.skill.chat_unavailable_reason || '此技能随所属流程使用。'
  : !props.canChat ? '当前角色没有会话权限。' : '')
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
  <NModal v-model:show="open">
    <section class="skill-detail" role="dialog" aria-modal="true" :aria-label="skill.name">
      <header class="skill-detail-heading">
        <span class="skill-detail-icon" :data-stage="skill.stage" aria-hidden="true">
          <ListChecks v-if="skill.stage === 'reviewing'" :size="27" :stroke-width="1.65" />
          <Layers v-else :size="27" :stroke-width="1.65" />
        </span>
        <div class="skill-detail-title">
          <h2>{{ skill.name }}</h2>
          <p>{{ category }}</p>
        </div>
        <NButton class="skill-detail-close" quaternary circle aria-label="关闭技能详情" @click="open = false">
          <template #icon><X :size="19" /></template>
        </NButton>
      </header>

      <div class="skill-detail-body">
        <div class="skill-detail-actions">
          <NButton v-if="skill.chat_available" type="primary" :disabled="!canUse" @click="emit('use')">
            <template #icon><MessageSquareText :size="15" /></template>
            在对话中使用
          </NButton>
          <NButton :loading="saving" :aria-pressed="saved" @click="emit('save')">
            <template #icon><Bookmark :size="15" :fill="saved ? 'currentColor' : 'none'" /></template>
            {{ saved ? '从个人列表移除' : '添加到个人列表' }}
          </NButton>
        </div>
        <label v-if="canUse && (conversations.length || destination)" class="skill-detail-destination">
          <span>使用位置</span>
          <select v-model="destination">
            <option value="">新对话草稿</option>
            <option v-for="chat in conversations" :key="chat.id" :value="chat.id">{{ chat.title }}</option>
          </select>
        </label>
        <p v-if="unavailableReason" class="skill-detail-note">{{ unavailableReason }}</p>
        <p v-if="skill.description" class="skill-detail-description">{{ skill.description }}</p>

        <dl class="skill-detail-meta">
          <div><dt>版本</dt><dd>{{ version }}</dd></div>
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
      </div>
    </section>
  </NModal>
</template>

<style scoped>
.skill-detail {
  display: flex;
  flex-direction: column;
  width: min(630px, calc(100vw - 24px));
  max-height: calc(100dvh - 24px);
  border-radius: 18px;
  border: 1px solid var(--border-soft);
  background: var(--surface);
  color: var(--text-primary);
  box-shadow: 0 16px 48px rgb(23 43 67 / 16%);
}
.skill-detail-heading {
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  gap: 13px;
  padding: clamp(16px, 3.5vw, 26px) clamp(16px, 4vw, 28px) 15px;
}
.skill-detail-title { flex: 1 1 auto; min-width: 0; }
.skill-detail-close { flex: 0 0 auto; align-self: flex-start; }
.skill-detail-body {
  display: grid;
  gap: 16px;
  min-width: 0;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding: 0 clamp(16px, 4vw, 28px) clamp(16px, 3.5vw, 26px);
}
.skill-detail-icon {
  display: grid;
  place-items: center;
  flex: 0 0 auto;
  width: 50px;
  height: 50px;
  border-radius: 13px;
  color: var(--violet);
  background: var(--violet-soft);
}
.skill-detail-icon[data-stage='drafting'] { color: var(--success); background: var(--success-soft); }
.skill-detail-icon[data-stage='reviewing'] { color: var(--warning); background: var(--warning-soft); }
.skill-detail-title h2 { margin: 0; font-size: clamp(19px, 3vw, 24px); line-height: 1.25; overflow-wrap: anywhere; }
.skill-detail-title p { margin: 4px 0 0; font-size: 12px; font-weight: 400; color: var(--text-muted); }
.skill-detail-body p { margin: 0; overflow-wrap: anywhere; }
.skill-detail-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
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
.skill-detail-description { color: var(--text-primary); line-height: 1.65; }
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
.skill-detail-body h3 { margin: 0 0 7px; color: var(--text-primary); font-size: 14px; font-weight: 600; }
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
  .skill-detail-actions { display: grid; }
  .skill-detail-meta { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .skill-detail-modes { grid-column: 1 / -1; }
}
</style>

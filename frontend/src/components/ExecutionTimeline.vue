<!-- 将执行步骤呈现为可展开的时间线，显示步骤状态、耗时和详情。 -->
<script setup lang="ts">
import { computed, ref, useId } from 'vue'
import { Check, ChevronRight, Circle, CircleAlert, Clock3, LoaderCircle, ShieldQuestion, Square, X } from 'lucide-vue-next'
import { executionLabels, type ExecutionState, type ExecutionStep } from '../lib/execution'
import type { Attachment } from '../api/conversation'
import MarkdownReply from './MarkdownReply.vue'
import ArtifactCard from './ArtifactCard.vue'

const props = withDefaults(defineProps<{ title?: string; status: ExecutionState; statusText: string; steps: ExecutionStep[];
  elapsedMs?: number; activeFileId?: string; canStop?: boolean; busy?: boolean }>(), { title: '执行过程' })
const emit = defineEmits<{ stop: []; preview: [file: Attachment] }>()
const contentId = useId(), choice = ref<boolean>()
// 自动收起只作用于尚未手动展开/收起的卡片；轮询不会覆盖用户选择。
const expanded = computed(() => choice.value ?? ['running', 'waiting', 'failed'].includes(props.status))
// 统计时间线中已完成的步骤数量。
const completed = computed(() => props.steps.filter(step => step.state === 'completed').length)
// 按步骤状态选择图标，让运行、等待、拒绝和失败各有可辨识的显示。
const icon = (state: ExecutionState) => ({ completed: Check, running: LoaderCircle, waiting: ShieldQuestion, failed: CircleAlert,
  cancelled: Square, denied: X, pending: Circle })[state]
// 将非负毫秒值显示为秒，尚无耗时时留空。
const elapsed = computed(() => props.elapsedMs === undefined ? '' : `${(Math.max(0, props.elapsedMs) / 1000).toFixed(1)} 秒`)
// 根据步骤携带的信息判断是否提供可展开的详情。
const hasDetail = (step: ExecutionStep) => !!step.content || !!step.input && Object.keys(step.input).length > 0 || !!step.output && Object.keys(step.output).length > 0
</script>

<template>
  <section class="execution-timeline" :class="[`execution-${status}`, { 'is-expanded': expanded }]" :aria-label="title">
    <header class="execution-header">
      <button type="button" class="execution-toggle" :aria-expanded="expanded" :aria-controls="contentId" @click="choice = !expanded">
        <component :is="icon(status)" class="execution-status-icon" :class="{ 'execution-spin': status === 'running' }" :size="16" aria-hidden="true" />
        <span class="execution-heading"><strong>{{ title }}</strong><span class="execution-current" role="status">{{ statusText }}</span></span>
        <span v-if="steps.length" class="execution-count">{{ completed }} / {{ steps.length }}</span>
        <ChevronRight class="execution-chevron" :size="15" aria-hidden="true" />
      </button>
      <button v-if="canStop" type="button" class="execution-stop" :disabled="busy" aria-label="停止本次回答" @click="emit('stop')"><Square :size="11" />停止</button>
    </header>
    <div v-if="elapsed" class="execution-duration"><Clock3 :size="11" aria-hidden="true" />{{ status === 'running' ? '已等待' : '用时' }} {{ elapsed }}</div>
    <div v-show="expanded" :id="contentId" class="execution-body">
      <ol v-if="steps.length" class="execution-steps">
        <li v-for="step in steps" :key="step.id" class="execution-step" :class="`step-${step.state}`">
          <span class="execution-step-marker"><component :is="icon(step.state)" :class="{ 'execution-spin': step.state === 'running' }" :size="14" aria-hidden="true" /></span>
          <div class="execution-step-main"><div class="execution-step-heading"><strong>{{ step.title }}</strong><span>{{ executionLabels[step.state] }}</span></div>
            <p v-if="step.description" class="execution-description">{{ step.description }}</p>
            <ul v-if="step.sources?.length" class="execution-sources">
              <li v-for="source in step.sources" :key="source.href">
                <a :href="source.href" target="_blank" rel="noopener noreferrer">{{ source.title }}</a>
                <span v-if="source.note">{{ source.note }}</span>
              </li>
            </ul>
            <details v-if="hasDetail(step)" class="execution-detail"><summary>查看详情</summary>
              <div v-if="step.input && Object.keys(step.input).length" class="execution-payload"><h5>调用参数</h5><pre>{{ JSON.stringify(step.input, null, 2) }}</pre></div>
              <div v-if="step.content" class="execution-payload"><h5>执行结果</h5><MarkdownReply :content="step.content" /></div>
              <div v-if="step.output" class="execution-payload"><h5>{{ step.content ? '结果信息' : '执行结果' }}</h5><pre>{{ JSON.stringify(step.output, null, 2) }}</pre></div>
            </details>
            <ArtifactCard v-if="step.file" :file="step.file" :active="activeFileId === step.file.id" label="步骤产物" @preview="emit('preview', $event)" />
            <slot name="step-extra" :step="step" />
          </div>
        </li>
      </ol>
      <p v-else class="execution-empty">{{ statusText }}</p>
      <slot />
    </div>
  </section>
</template>

<style scoped>
.execution-sources{margin:6px 0 0;padding:0;list-style:none;font-size:12px;overflow-wrap:anywhere}
.execution-sources li+li{margin-top:5px}
.execution-sources a{color:var(--accent);text-underline-offset:2px}
.execution-sources span{margin-inline-start:8px;color:var(--text-muted)}
.execution-timeline{border:1px solid var(--border-soft);border-radius:11px;background:var(--surface-sunken);margin:10px 0 20px;min-width:0;color:var(--text-secondary);overflow:hidden}
.execution-header{display:flex;align-items:center;gap:6px;min-width:0;padding-right:8px}.execution-toggle{display:flex;align-items:center;gap:10px;flex:1;min-width:0;padding:13px 14px;border:0;background:none;text-align:left;cursor:pointer;color:inherit;font:inherit}
.execution-status-icon{flex-shrink:0;color:var(--text-muted)}.execution-running .execution-status-icon,.execution-waiting .execution-status-icon{color:var(--accent)}.execution-completed .execution-status-icon{color:var(--success)}.execution-failed .execution-status-icon{color:var(--danger)}
.execution-heading{display:flex;align-items:baseline;gap:10px;min-width:0;flex:1}.execution-heading>strong{flex-shrink:0;font-size:12px;font-weight:600;color:var(--text-primary)}.execution-current{font-size:12px;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--text-muted)}
.execution-count{font-size:11px;font-variant-numeric:tabular-nums;white-space:nowrap;color:var(--text-muted)}.execution-chevron{flex-shrink:0;transition:transform .15s}.is-expanded .execution-chevron{transform:rotate(90deg)}
.execution-stop{display:flex;align-items:center;gap:5px;border:1px solid var(--border);border-radius:6px;background:var(--surface);font:inherit;font-size:11px;color:var(--text-secondary);padding:6px 8px;cursor:pointer;flex-shrink:0}.execution-stop:hover{border-color:var(--danger);color:var(--danger)}.execution-stop:disabled{opacity:.5;cursor:not-allowed}
.execution-toggle:focus-visible,.execution-stop:focus-visible,.execution-detail>summary:focus-visible{outline:2px solid var(--focus-ring);outline-offset:-3px}
.execution-duration{display:flex;align-items:center;gap:5px;color:var(--text-muted);font-size:11px;padding:0 14px 10px;font-variant-numeric:tabular-nums}
.execution-body{border-top:1px solid var(--border-soft);padding:14px 16px 3px;max-height:430px;overflow:auto;overscroll-behavior:contain;scrollbar-width:thin}.execution-steps{list-style:none;margin:0;padding:0}
.execution-step{display:flex;gap:11px;position:relative;padding-bottom:17px;min-width:0}.execution-step:not(:last-child):before{content:'';position:absolute;left:8px;top:21px;bottom:3px;width:1px;background:var(--border)}
.execution-step-marker{display:flex;justify-content:center;align-items:center;flex-shrink:0;width:17px;height:20px;color:var(--text-muted)}.step-completed>.execution-step-marker{color:var(--success)}.step-running>.execution-step-marker,.step-waiting>.execution-step-marker{color:var(--accent)}.step-failed>.execution-step-marker,.step-denied>.execution-step-marker{color:var(--danger)}
.execution-step-main{min-width:0;flex:1}.execution-step-heading{display:flex;align-items:baseline;gap:10px;justify-content:space-between;line-height:1.7}.execution-step-heading>strong{font-size:12px;font-weight:500;overflow-wrap:anywhere;color:var(--text-primary)}.execution-step-heading>span{font-size:10px;white-space:nowrap;color:var(--text-muted);flex-shrink:0}
.execution-description{font-size:12px;line-height:1.75;color:var(--text-muted);margin:4px 0 0;white-space:pre-wrap;overflow-wrap:anywhere}.execution-detail{font-size:11px;margin-top:7px}.execution-detail>summary{cursor:pointer;color:var(--text-muted);width:fit-content;padding:3px 0}.execution-payload{min-width:0;margin:8px 0 12px}.execution-payload h5{font-size:11px;font-weight:500;margin:0 0 6px;color:var(--text-muted)}
.execution-payload pre{font-size:11px;line-height:1.7;white-space:pre-wrap;overflow-wrap:anywhere;border:1px solid var(--border-soft);background:var(--surface);border-radius:6px;padding:10px;margin:0;max-height:220px;overflow:auto}.execution-step-main>.artifact-card{margin-top:10px}.execution-empty{font-size:12px;color:var(--text-muted);margin:0 0 12px;line-height:1.7}
.execution-spin{animation:execution-turn 1.2s linear infinite}@keyframes execution-turn{to{transform:rotate(360deg)}}
@media(max-width:520px){.execution-toggle{padding:12px 10px;gap:7px}.execution-heading{display:block}.execution-current{display:block;font-size:11px;margin-top:3px;max-width:100%}.execution-body{padding-inline:10px}.execution-step-heading{gap:5px}.execution-step-heading>strong{font-size:12px}.execution-count{font-size:10px}}
@media(prefers-reduced-motion:reduce){.execution-spin{animation:none}.execution-chevron{transition:none}}
</style>

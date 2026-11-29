<!-- 将回答中的 Markdown、公式和知识引用渲染为页面内容，并调度流式更新。 -->
<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import MarkdownIt from 'markdown-it'
import { citationMarkup, ragCitationRule } from '../lib/ragCitations'
import { markdownMath } from '../lib/markdownMath'
import 'katex/dist/katex.min.css'
import '../styles/markdown.css'

const props = defineProps<{ content: string; streaming?: boolean; citationNumbers?: number[]; fileCitationNumbers?: number[] }>()
const emit = defineEmits<{ rendered: []; citation: [number: number]; fileCitation: [number: number] }>()
const md = new MarkdownIt({ html: false, linkify: false, breaks: true }).disable('image')
md.use(markdownMath)
md.inline.ruler.after('link', 'rag_citation', ragCitationRule)
// 将解析出的引用编号渲染成对应的正文引用标记。
md.renderer.rules.rag_citation = (tokens, index) => citationMarkup(Number(tokens[index].meta?.number), tokens[index].meta?.file === true)
const defaultLink = md.renderer.rules.link_open
md.renderer.rules.link_open = /** 为 Markdown 外链补充新窗口及 noopener 等约束，避免外部页访问原窗口。 */ (tokens, index, options, env, renderer) => {
  tokens[index].attrSet('target', '_blank')
  tokens[index].attrSet('rel', 'noopener noreferrer')
  return defaultLink ? defaultLink(tokens, index, options, env, renderer) : renderer.renderToken(tokens, index, options)
}
const rendered = ref(props.content)
let frame = 0
let renderTimer: ReturnType<typeof setTimeout> | undefined
let lastRender = 0
// 取消尚未执行的 Markdown 渲染计划，避免卸载后继续更新。
function cancelScheduled() { cancelAnimationFrame(frame); frame = 0; if (renderTimer) clearTimeout(renderTimer); renderTimer = undefined }
// 立即采用最新的正文与引用重新渲染，并通知外层此次渲染已完成。
function commitRender() { rendered.value = props.content; lastRender = performance.now(); frame = 0; renderTimer = undefined }
watch(/** 明确声明本监听器的响应式来源，只跟踪相关字段而非整个表单或路由对象。 */ () => [props.content, props.streaming] as const, /** Markdown 内容变化时合并流式刷新；完成后立即采用最终正文并清理等待帧。 */ () => {
  if (!props.streaming) {
    cancelScheduled()
    commitRender()
  } else if (!frame && !renderTimer) {
    // 长文本流式输出期间限制完整 Markdown 的解析频率；
    // 结束时立即更新最终正文与引用元数据。
    const interval = props.content.length > 20000 ? 200 : props.content.length > 5000 ? 100 : 32
    const delay = Math.max(0, interval - (performance.now() - lastRender))
    if (delay) /* 节流等待结束后在下一帧提交 Markdown 渲染。 */ renderTimer = setTimeout(() => { renderTimer = undefined; frame = requestAnimationFrame(commitRender) }, delay)
    else frame = requestAnimationFrame(commitRender)
  }
})
onUnmounted(cancelScheduled)

watch(rendered, /** 等待渲染 DOM 更新后通知父级，滚动与尺寸测量才能使用实际布局。 */ async () => { await nextTick(); emit('rendered') })
onMounted(/** 首次内容挂载后通知父级进行滚动或布局测量。 */ () => emit('rendered'))
/** html: 使用禁用原始 HTML 的 Markdown 配置渲染当前缓冲文本，流式更新由动画帧合并。 */
const html = computed(() => md.render(rendered.value, { ragCitationNumbers: props.citationNumbers || [], fileCitationNumbers: props.fileCitationNumbers || [] }))
/** 只允许本组件的白名单编号触发来源导航。 */
function onCitationClick(event: MouseEvent) {
  const target = event.target instanceof Element ? event.target.closest<HTMLButtonElement>('button.rag-citation') : null
  const number = Number(target?.dataset.citationNumber)
  if (target?.dataset.source === 'file') {
    if (props.fileCitationNumbers?.includes(number)) { event.preventDefault(); emit('fileCitation', number) }
    return
  }
  if (target && props.citationNumbers?.includes(number)) { event.preventDefault(); emit('citation', number) }
}
</script>
<template>
  <div class="markdown-reply" :class="{ 'is-streaming': streaming }" :aria-busy="streaming || undefined">
    <div class="assistant-markdown" @click="onCitationClick" v-html="html" />
    <span v-if="streaming" class="streaming-indicator" role="status"><i aria-hidden="true" />正在输出…</span>
  </div>
</template>

<style scoped>
.markdown-reply { min-width: 0; }
.markdown-reply :deep(.rag-citation){display:inline-flex;align-items:center;justify-content:center;vertical-align:baseline;position:relative;top:-.12em;padding:0 4px;margin:0 2px;border:1px solid var(--border-accent);border-radius:5px;background:var(--accent-soft);color:var(--accent);font:inherit;font-size:.78em;font-weight:650;line-height:1.5;cursor:pointer;white-space:nowrap}
.markdown-reply :deep(.rag-citation:hover){background:var(--accent);color:var(--surface)}
.markdown-reply :deep(.rag-citation:focus-visible){outline:2px solid var(--focus-ring);outline-offset:2px}
.streaming-indicator { display: flex; align-items: center; gap: 6px; margin-top: 9px; color: var(--text-muted); font-size: 11px; }
.streaming-indicator i { width: 6px; height: 6px; border-radius: 50%; background: var(--accent); animation: stream-pulse 1s ease-in-out infinite; }
@keyframes stream-pulse { 50% { opacity: .3; } }
@media (prefers-reduced-motion: reduce) { .streaming-indicator i { animation: none; } }
</style>

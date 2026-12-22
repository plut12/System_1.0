<!-- 管理文档预览标签，加载所选文件内容并提供复制、下载和键盘导航。 -->
<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, onUnmounted, ref, watch } from 'vue'
import { Copy, Download, FileText, Maximize2, Minimize2, Plus, X } from 'lucide-vue-next'
import { NSpin, useMessage } from 'naive-ui'
import { api, formatBytes } from '../api/client'
import { downloadAttachment } from '../api/conversation'
import type { PreviewDocument } from '../composables/useDocumentPreview'
import MarkdownReply from './MarkdownReply.vue'
import ArtifactPickerModal from './ArtifactPickerModal.vue'

const props = defineProps<{ documents: PreviewDocument[]; availableDocuments: PreviewDocument[]; activeKey: string; expanded: boolean }>()
const emit = defineEmits<{ select: [key: string]; add: [key: string]; closeTab: [key: string]; close: []; expand: [value: boolean]; modal: [value: boolean] }>()
const toast = useMessage(), panel = ref<HTMLElement>(), body = ref<HTMLElement>(), tabs = ref<HTMLElement>()
const content = ref(''), loading = ref(false), error = ref(''), source = ref(false), downloading = ref(false)
const pickerOpen = ref(false), addButton = ref<HTMLButtonElement>()
const compact = ref(window.matchMedia('(max-width: 1100px)').matches)
// 根据活动标签标识查找当前预览文稿。
const active = computed(() => props.documents.find(item => item.key === props.activeKey))
// 窄屏或显式展开时启用模态预览。
const modal = computed(() => compact.value || props.expanded)
let controller: AbortController | undefined, epoch = 0
const previousFocus = document.activeElement instanceof HTMLElement ? document.activeElement : undefined

/** 读取经鉴权、限长的实际文件内容；切换版本和离页均取消旧请求。 */
async function load() {
  controller?.abort(); controller = new AbortController()
  const operation = ++epoch, item = active.value
  content.value = ''; error.value = ''; loading.value = false; source.value = false
  if (body.value) body.value.scrollTop = 0
  if (!item) return
  loading.value = true
  try {
    const data = await api<{ id: string; content: string }>(`/files/${item.file.id}/preview`, { signal: controller.signal })
    if (operation === epoch && data.id === item.file.id) content.value = data.content
  } catch (e) {
    if (operation === epoch && (e as Error).name !== 'AbortError') error.value = (e as Error).message
  } finally { if (operation === epoch) loading.value = false }
}

/** 复制的是 Markdown 原文，保留链接、表格和标题。 */
async function copy() {
  try { await navigator.clipboard.writeText(content.value); toast.success('已复制 Markdown 原文') }
  catch { toast.error('复制失败，请切换到原文后选择复制') }
}

/** 下载真实附件，继续走原有私有文件鉴权接口。 */
async function download() {
  const item = active.value
  if (!item || downloading.value) return
  downloading.value = true
  try {
    await downloadAttachment(item.file)
  } catch (e) { toast.error((e as Error).message) }
  finally { downloading.value = false }
}

/** 版本标签支持方向键，键盘与鼠标选择使用同一个文档状态。 */
async function moveTab(event: KeyboardEvent, index: number) {
  if (event.key === 'Delete') { event.preventDefault(); await closeTab(props.documents[index]!.key); return }
  const keys = ['ArrowLeft', 'ArrowRight', 'Home', 'End']
  if (!keys.includes(event.key)) return
  event.preventDefault()
  const length = props.documents.length
  const target = event.key === 'Home' ? 0 : event.key === 'End' ? length - 1 : (index + (event.key === 'ArrowRight' ? 1 : -1) + length) % length
  emit('select', props.documents[target]!.key)
  await nextTick(); panel.value?.querySelectorAll<HTMLButtonElement>('[role="tab"]')[target]?.focus()
}

/** 关闭标签后把键盘焦点交给相邻标签或添加按钮，文件资产仍然保留。 */
async function closeTab(key: string) {
  emit('closeTab', key)
  await nextTick()
  const selected = tabs.value?.querySelector<HTMLButtonElement>('[role="tab"][aria-selected="true"]')
  if (selected) selected.focus(); else addButton.value?.focus()
}

/** 窄屏与展开阅读时约束焦点，Escape 关闭后返回原操作位置。 */
function keydown(event: KeyboardEvent) {
  if (event.key === 'Escape') { event.preventDefault(); emit('close'); return }
  if (event.key !== 'Tab' || !modal.value || !panel.value) return
  const elements = Array.from(panel.value.querySelectorAll<HTMLElement>('button:not(:disabled), a[href], [tabindex="0"]'))
    .filter(/* 只保留参与页面布局的可聚焦元素。 */ item => item.getClientRects().length)
  const first = elements[0], last = elements[elements.length - 1]
  if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first?.focus() }
  else if (event.shiftKey && (document.activeElement === first || document.activeElement === panel.value)) { event.preventDefault(); last?.focus() }
}

// 跟踪当前文稿，切换时更新预览状态。
watch(() => props.activeKey, load, { immediate: true })
/** 多版本溢出时把活动标签滚入标签栏，保持默认最终版本的选择可见。 */
function revealActiveTab() {
  const tab = tabs.value?.querySelector<HTMLElement>('[aria-selected="true"]')?.parentElement
  if (!tab || !tabs.value) return
  const item = tab.getBoundingClientRect(), viewport = tabs.value.getBoundingClientRect()
  if (item.left < viewport.left) tabs.value.scrollLeft -= viewport.left - item.left
  else if (item.right > viewport.right) tabs.value.scrollLeft += item.right - viewport.right
}
// 等待新标签渲染完毕，再将当前标签滚入可见范围。
watch(() => props.activeKey, async () => { await nextTick(); revealActiveTab() }, { immediate: true })
// 通知父组件模态状态，模态开启后将键盘焦点移入面板。
watch(modal, async value => { emit('modal', value); if (value) { await nextTick(); panel.value?.focus() } }, { immediate: true })
// 监听标签栏尺寸及媒体查询变化，以同步紧凑布局与标签可见性。
onMounted(() => {
  // 双栏宽度、展开状态和窗口尺寸变化均需让活动标签及其关闭按钮留在可见区域。
  const observer = new ResizeObserver(revealActiveTab)
  if (tabs.value) observer.observe(tabs.value)
  const query = window.matchMedia('(max-width: 1100px)')
  // 根据媒体查询更新紧凑布局状态，使预览在窄屏上切换展示方式。
  const update = () => { compact.value = query.matches }
  query.addEventListener('change', update)
  // 解除媒体查询监听，并断开尺寸观察器。
  removeMediaListener = () => { query.removeEventListener('change', update); observer.disconnect() }
})
let removeMediaListener: (() => void) | undefined
// 离开面板时记录焦点归属，待父级恢复可交互后再归还焦点。
onBeforeUnmount(() => {
  if (panel.value?.contains(document.activeElement)) {
    // 下一帧等待父级解除 inert，再恢复焦点；离页时已移除的操作元素不会被聚焦。
    // 上一焦点元素仍在文档中时才恢复焦点。
    requestAnimationFrame(() => { if (previousFocus?.isConnected) previousFocus.focus() })
  }
})
// 使旧预览请求失效，撤销读取并向父级解除模态状态。
onUnmounted(() => {
  epoch++; controller?.abort(); removeMediaListener?.(); emit('modal', false)
})
</script>

<template>
  <aside ref="panel" class="document-preview" :class="{ 'preview-is-expanded': expanded }" :role="modal ? 'dialog' : 'complementary'" :aria-modal="modal || undefined" aria-label="文档预览" tabindex="-1" @keydown="keydown">
    <header class="document-preview-header"><div><FileText :size="17" /><strong>文档预览</strong></div><div class="document-preview-actions"><slot name="workspace-files"/><button type="button" class="icon-button" :aria-label="expanded ? '退出展开阅读' : '展开阅读'" :title="expanded ? '退出展开阅读' : '展开阅读'" @click="emit('expand', !expanded)"><Minimize2 v-if="expanded" :size="16" /><Maximize2 v-else :size="16" /></button><button type="button" class="icon-button" aria-label="关闭文档预览" title="关闭文档预览" @click="emit('close')"><X :size="18" /></button></div></header>
    <div class="document-preview-tabbar"><nav ref="tabs" class="document-preview-tabs" role="tablist" aria-label="报告版本"><div v-for="(item, index) in documents" :key="item.key" class="document-preview-tab" :class="{ selected: item.key === activeKey }" role="presentation"><button :id="`preview-tab-${index}`" type="button" role="tab" :aria-selected="item.key === activeKey" aria-controls="document-preview-body" :tabindex="item.key === activeKey ? 0 : -1" :title="item.title" @click="emit('select', item.key)" @keydown="moveTab($event, index)"><FileText :size="14" /><span>{{ item.title }}</span><small v-if="item.label === '最终报告'">最终</small></button><button type="button" class="document-preview-tab-close" :aria-label="`关闭产物 ${item.title}`" :title="`关闭 ${item.title}`" @click="closeTab(item.key)"><X :size="13" /></button></div></nav><button ref="addButton" type="button" class="icon-button document-preview-add" aria-label="添加产物" title="添加产物" @click="pickerOpen = true"><Plus :size="19" /></button></div>
    <div v-if="active" class="document-preview-toolbar"><div class="document-preview-file"><strong :title="active.title">{{ active.title }}</strong><small>{{ active.label }}<template v-if="active.file"> · {{ formatBytes(active.file.size_bytes) }}</template></small></div><div class="document-preview-actions"><button type="button" class="preview-source-toggle" :disabled="loading || !!error" :aria-pressed="source" @click="source = !source">{{ source ? '预览' : '原文' }}</button><button type="button" class="icon-button" aria-label="复制 Markdown 原文" title="复制 Markdown 原文" :disabled="loading || !!error || !content" @click="copy"><Copy :size="15" /></button><button type="button" class="icon-button" aria-label="下载当前文档" title="下载当前文档" :disabled="downloading" @click="download"><Download :size="16" /></button></div></div>
    <div id="document-preview-body" ref="body" class="document-preview-body" :role="active ? 'tabpanel' : undefined" :aria-labelledby="active ? `preview-tab-${documents.findIndex(/* 按标签标识匹配当前文稿。 */ item => item.key === activeKey)}` : undefined" :aria-busy="loading" tabindex="0">
      <div v-if="!active" class="document-preview-state"><FileText :size="30" /><p>暂无打开的产物</p><button type="button" class="preview-retry" @click="pickerOpen = true">选择产物</button></div>
      <div v-else-if="loading" class="document-preview-state" role="status"><NSpin :size="24" /><p>正在读取报告…</p></div>
      <div v-else-if="error" class="document-preview-state" role="alert"><FileText :size="28" /><p>{{ error }}</p><button type="button" class="preview-retry" @click="load">重新加载</button></div>
      <pre v-else-if="source" class="document-preview-source">{{ content }}</pre>
      <MarkdownReply v-else-if="content" :content="content" />
      <p v-else class="document-preview-state">此文档暂无内容。</p>
    </div>
    <ArtifactPickerModal v-model:show="pickerOpen" :documents="availableDocuments" :opened-keys="documents.map(/* 提取标签标识以确定文稿顺序。 */ item => item.key)" @select="emit('add', $event)" @closed="addButton?.focus()" />
  </aside>
</template>

<style scoped>
.document-preview{display:flex;flex-direction:column;min-width:0;min-height:0;height:100%;background:var(--reading);color:var(--text-primary);border-left:1px solid var(--border);outline:none}
.document-preview-header{display:flex;align-items:center;justify-content:space-between;gap:12px;min-height:49px;padding:8px 16px;border-bottom:1px solid var(--border-soft)}
.document-preview-header>div,.document-preview-actions{display:flex;align-items:center;gap:5px}.document-preview-header>div:first-child{gap:8px;font-size:13px}.document-preview-header svg{color:var(--accent)}
.document-preview-tabbar{display:flex;align-items:stretch;gap:4px;flex-shrink:0;padding:8px 10px 0;background:var(--surface-sunken);border-bottom:1px solid var(--border-soft);min-width:0}
.document-preview-tabs{display:flex;gap:4px;min-width:0;overflow-x:auto;scrollbar-width:thin}
.document-preview-tab{display:flex;align-items:center;max-width:280px;flex-shrink:0;border:1px solid transparent;border-bottom:0;border-radius:8px 8px 0 0;color:var(--text-muted)}
.document-preview-tab.selected{background:var(--reading);color:var(--accent);border-color:var(--border-soft)}
.document-preview-tab>[role=tab]{display:flex;align-items:center;gap:6px;min-width:0;max-width:245px;padding:9px 7px 9px 11px;border:0;background:transparent;color:inherit;font-size:12px;white-space:nowrap}.document-preview-tab>[role=tab]>span{overflow:hidden;text-overflow:ellipsis}.document-preview-tabs small{padding:1px 5px;border-radius:4px;font-size:10px;background:var(--accent-soft);color:var(--accent)}
.document-preview-tab-close{display:flex;align-items:center;justify-content:center;margin-right:5px;width:22px;height:22px;border:0;border-radius:5px;background:transparent;color:var(--text-muted);flex-shrink:0}.document-preview-tab-close:hover{background:var(--surface-hover);color:var(--accent)}.document-preview-add{align-self:center;margin-bottom:4px;flex-shrink:0}
.document-preview-toolbar{display:flex;align-items:center;justify-content:space-between;gap:10px;padding:14px 18px;border-bottom:1px solid var(--border-soft);flex-shrink:0}.document-preview-file{min-width:0}.document-preview-file strong{display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-weight:500;font-size:12px}.document-preview-file small{display:block;color:var(--text-muted);font-size:11px;margin-top:4px}
.preview-source-toggle,.preview-retry{border:1px solid var(--border);border-radius:6px;padding:5px 9px;background:var(--surface);color:var(--text-secondary);font-size:12px}.preview-source-toggle[aria-pressed=true]{background:var(--accent-soft);color:var(--accent)}
.document-preview-body{flex:1;min-height:0;overflow:auto;overscroll-behavior:contain;padding:28px clamp(18px,3vw,40px) 60px;scrollbar-width:thin;scrollbar-color:var(--border-accent) transparent;overflow-wrap:anywhere}
.document-preview-state{display:flex;flex-direction:column;align-items:center;justify-content:center;gap:12px;min-height:220px;text-align:center;color:var(--text-muted);font-size:13px}.document-preview-state p{margin:0;max-width:360px}.document-preview-source{white-space:pre-wrap;overflow-wrap:anywhere;font:12px/1.9 ui-monospace,monospace;margin:0;color:var(--text-secondary)}
.document-preview-body :deep(.assistant-markdown h1){font-size:24px;line-height:1.55;margin-bottom:24px}.document-preview-body :deep(.assistant-markdown h2){margin-top:30px;padding-top:18px;border-top:1px solid var(--border-soft);font-size:19px}.document-preview-body :deep(.assistant-markdown pre){max-width:100%;overflow-x:auto}.document-preview-body :deep(.assistant-markdown table){display:block;overflow-x:auto;max-width:100%}
@media(max-width:1100px){.document-preview{position:absolute;inset:0;z-index:30;border-left:0}.document-preview-tab{max-width:min(280px,calc(100vw - 80px))}.document-preview-body{padding:24px 22px 48px}.document-preview-toolbar{padding:12px}.document-preview-header{padding:8px 12px}.document-preview-body :deep(.assistant-markdown h1){font-size:21px}.document-preview-actions{gap:2px}}
/* 桌面分栏的文档可能与手机同宽，按实际栏宽保留表格的可读空间。 */
.document-preview[role="complementary"] { container: preview / inline-size; }
@container preview (max-width: 520px) {
  .document-preview-body { padding: 24px 20px 48px; }
  .document-preview-body :deep(.assistant-markdown h1) { font-size: 21px; }
  .document-preview-body :deep(.assistant-markdown :is(th, td)) { padding: 9px 10px; font-size: 12px; }
}
</style>

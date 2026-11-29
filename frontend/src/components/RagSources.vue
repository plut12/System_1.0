<!-- 展示回答的引用与检索候选片段，供用户从引用编号定位原文和下载来源。 -->
<script setup lang="ts">
import { computed, nextTick, ref, useId, watch } from 'vue'
import { NButton, NDrawer, NDrawerContent, NTag, useMessage } from 'naive-ui'
import { BookOpen, ChevronDown, Download, Quote, Search } from 'lucide-vue-next'
import { downloadSource, type Citation, type RagContext } from '../api/rag'
import { mentionedCitations } from '../lib/ragCitations'

const props = defineProps<{ report: RagContext; streaming: boolean; content?: string }>()
const toast = useMessage(), scopeId = useId()
const show = ref(false), tab = ref<'cited' | 'retrieved'>('cited'), activeNumber = ref<number>()
const expanded = ref(new Set<string>()), list = ref<HTMLElement>(), downloading = ref(new Set<string>())
// 取得检索候选列表，兼容没有候选项的旧记录。
const candidates = computed(() => props.report.candidates || [])
// 从当前回答正文提取实际提及的引用编号。
const mentioned = computed(() => mentionedCitations(props.content || ''))
// 流式生成时按已出现的编号展示，完成后使用服务端保存的引用。
const cited = computed(() => props.streaming
  ? candidates.value.filter(/* 筛选正文已经提到的候选来源。 */ source => mentioned.value.has(source.n))
  : props.report.citations || [])
// 将实际引用的分块收集为集合。
const citedIds = computed(() => new Set(cited.value.map(source => source.chunk_id)))
// 根据当前标签页显示实际引用或全部候选。
const visibleSources = computed(() => tab.value === 'cited' ? cited.value : candidates.value)
const channels: Record<string, string> = { bm25: '关键词', vector: '向量', rerank: '重排', adjacent: '邻近片段' }

/** 保留原编号、页码与版本，同文件的不同片段仍可分别定位。 */
function location(source: Citation) {
  const pageAlreadyShown = source.locator?.replace(/\s/g, '').includes(`第${source.page}页`)
  return [...new Set([source.locator, source.chapter_path, source.page && !pageAlreadyShown ? `第 ${source.page} 页` : ''].filter(Boolean))].join(' · ') || '正文'
}
// 以分块标识记录展开项，切换单个引用的详情状态。
function toggle(source: Citation) { const next = new Set(expanded.value); if (next.has(source.chunk_id)) next.delete(source.chunk_id); else next.add(source.chunk_id); expanded.value = next }
/** 查询范围限于当前消息抽屉，避免不同回答的同号引用串源。 */
async function reveal() {
  await nextTick()
  if (!show.value || !activeNumber.value) return
  const element = list.value?.querySelector<HTMLElement>(`[data-source-number="${activeNumber.value}"]`)
  element?.scrollIntoView({ block: 'start', inline: 'nearest' })
  element?.focus({ preventScroll: true })
}
// 根据正文引用编号打开来源面板并定位相应证据。
function openCitation(number?: number) {
  // 按引用编号定位对应来源。
  const source = number ? [...cited.value, ...candidates.value].find(item => item.n === number) : undefined
  if (number && !source) return
  tab.value = source && !citedIds.value.has(source.chunk_id) ? 'retrieved' : 'cited'
  activeNumber.value = number
  if (source) expanded.value = new Set([...expanded.value, source.chunk_id])
  show.value = true
  void reveal()
}
// 打开本轮检索候选面板，使未在正文引用的片段也能按权限查看。
function openRetrieved() { tab.value = 'retrieved'; activeNumber.value = undefined; show.value = true }
// 切换已引用或已检索来源的标签页，并调整面板状态。
function changeTab(value: 'cited' | 'retrieved') { tab.value = value; activeNumber.value = undefined }
// 处理来源标签的键盘导航，使焦点与选中的标签保持一致。
function tabKey(event: KeyboardEvent) {
  if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return
  event.preventDefault()
  changeTab(event.key === 'Home' ? 'cited' : event.key === 'End' ? 'retrieved' : tab.value === 'cited' ? 'retrieved' : 'cited')
  document.getElementById(`${scopeId}-${tab.value}-tab`)?.focus()
}
// 请求下载所选知识来源的原件，失败时展示服务端提示。
async function download(source: Citation) {
  if (downloading.value.has(source.chunk_id)) return
  downloading.value = new Set([...downloading.value, source.chunk_id])
  try { await downloadSource(source.document_id, source.filename) }
  catch (error) { toast.error((error as Error).message) }
  finally { /* 从展开列表移除当前分块。 */ downloading.value = new Set([...downloading.value].filter(id => id !== source.chunk_id)) }
}
// 切换检索批次时关闭来源面板并清空展开项。
watch(() => props.report.retrieval_id, () => { show.value = false; activeNumber.value = undefined; expanded.value = new Set() })
defineExpose({ openCitation })
</script>

<template>
  <div class="rag-sources" aria-label="知识库依据">
    <div class="rag-source-shortcuts">
      <NButton size="small" class="rag-cited-trigger" @click="openCitation()"><template #icon><Quote :size="14" /></template>引用来源（{{ cited.length }}）</NButton>
      <NButton size="small" secondary class="rag-retrieved-trigger" @click="openRetrieved"><template #icon><Search :size="14" /></template>检索片段（{{ candidates.length }}）</NButton>
      <span v-if="streaming" class="rag-note">生成中，引用随回答更新</span>
    </div>
    <p v-if="report.state === 'no_evidence'" class="rag-note">本轮未获得相关知识证据，回答可能需要更多资料。</p>
    <p v-if="report.degraded" class="rag-note">部分检索服务暂不可用，本轮使用了可用检索结果。</p>
    <p v-if="report.state === 'unavailable'" class="rag-note">部分来源已移除或无权访问，请重新选择知识库。</p>
    <p v-if="report.unresolved_citation_numbers?.length" class="rag-note">回答含未匹配来源的编号 {{ report.unresolved_citation_numbers.map(/* 按正文的方括号格式显示引用编号。 */ value => `[${value}]`).join('、') }}，请核对。</p>
    <NDrawer v-model:show="show" placement="right" width="min(560px, 100vw)" class="rag-evidence-drawer" @after-enter="reveal">
      <NDrawerContent title="知识库依据" :body-content-style="{ padding: '0 20px 20px' }" closable>
        <div class="rag-evidence-panel">
          <nav class="rag-evidence-tabs" role="tablist" aria-label="知识库证据类别">
            <button :id="`${scopeId}-cited-tab`" type="button" role="tab" :aria-selected="tab === 'cited'" :tabindex="tab === 'cited' ? 0 : -1" :aria-controls="`${scopeId}-panel`" @click="changeTab('cited')" @keydown="tabKey"><Quote :size="15" />引用来源 <span>{{ cited.length }}</span></button>
            <button :id="`${scopeId}-retrieved-tab`" type="button" role="tab" :aria-selected="tab === 'retrieved'" :tabindex="tab === 'retrieved' ? 0 : -1" :aria-controls="`${scopeId}-panel`" @click="changeTab('retrieved')" @keydown="tabKey"><Search :size="15" />检索片段 <span>{{ candidates.length }}</span></button>
          </nav>
          <p class="rag-evidence-tip">{{ tab === 'cited' ? '按正文中的原编号查看引用，每个编号对应一个资料片段。' : '按本轮检索顺序展示提供给模型的片段，已引用项单独标记；分数仅作排序参考。' }}<template v-if="streaming"> 回答生成中，引用标注仍在更新。</template></p>
          <p v-if="report.state === 'unavailable'" class="rag-evidence-warning" role="status">部分来源已移除或无权访问，已隐藏相关内容。</p>
          <div :id="`${scopeId}-panel`" ref="list" role="tabpanel" :aria-labelledby="`${scopeId}-${tab}-tab`" class="rag-source-list">
            <article v-for="source in visibleSources" :key="source.chunk_id" :data-source-number="source.n" tabindex="-1" class="rag-evidence-card" :class="{ 'rag-source': tab === 'cited', 'rag-candidate': tab === 'retrieved', 'is-cited': citedIds.has(source.chunk_id), 'is-active': activeNumber === source.n }" :aria-current="activeNumber === source.n ? 'true' : undefined">
              <button type="button" class="rag-source-toggle" :aria-label="`${expanded.has(source.chunk_id) ? '收起' : '展开'}片段 ${source.n} ${source.filename}`" :aria-expanded="expanded.has(source.chunk_id)" :aria-controls="`${scopeId}-text-${source.n}`" @click="toggle(source)">
                <b class="rag-source-number">[{{ source.n }}]</b><strong class="rag-source-filename">{{ source.filename }}</strong><ChevronDown :size="16" :class="{ expanded: expanded.has(source.chunk_id) }" />
              </button>
              <div class="rag-source-location"><NTag v-if="citedIds.has(source.chunk_id)" size="small" type="success" :bordered="false">已引用</NTag><span>{{ location(source) }}</span><span>v{{ source.document_version }}</span></div>
              <div :id="`${scopeId}-text-${source.n}`" class="rag-source-text" :class="{ 'is-expanded': expanded.has(source.chunk_id) }">{{ source.text }}</div>
              <div class="rag-source-footer"><span class="rag-source-score" title="分数仅作当前检索结果的排序参考"><template v-if="Number.isFinite(source.score)">{{ source.channels?.includes('rerank') ? '重排分数' : '融合排序分' }} {{ source.score.toFixed(3) }}</template><small v-if="source.channels?.length">{{ source.channels.map(/* 将来源通道编码转换为展示名称。 */ value => channels[value] || value).join(' · ') }}</small></span><NButton v-if="source.can_download !== false" text size="small" :loading="downloading.has(source.chunk_id)" @click="download(source)"><template #icon><Download :size="13" /></template>下载来源原件</NButton></div>
            </article>
            <div v-if="!visibleSources.length" class="rag-evidence-empty"><BookOpen :size="28" /><strong>{{ tab === 'cited' ? '本条回答暂无可用引用' : '本轮暂无可用检索片段' }}</strong><p>来源被移除或权限失效后，相关内容不再展示。</p></div>
          </div>
        </div>
      </NDrawerContent>
    </NDrawer>
  </div>
</template>

<style scoped>
.rag-sources{margin:14px 0;color:var(--text-secondary)}.rag-source-shortcuts{display:flex;align-items:center;gap:10px;flex-wrap:wrap}.rag-source-shortcuts .n-button{font-size:12px}.rag-note{font-size:12px;color:var(--text-muted);line-height:1.7;margin:8px 0 0}
.rag-evidence-tabs{position:sticky;top:0;z-index:2;background:var(--surface);display:flex;gap:24px;border-bottom:1px solid var(--border-soft)}.rag-evidence-tabs button{display:flex;align-items:center;gap:7px;padding:12px 0;border:0;border-bottom:2px solid transparent;background:transparent;color:var(--text-secondary);font:inherit;font-size:14px;cursor:pointer}.rag-evidence-tabs button[aria-selected="true"]{color:var(--accent);border-bottom-color:var(--accent);font-weight:600}.rag-evidence-tabs button span{font-size:11px;padding:1px 6px;border-radius:9px;background:var(--surface-raised)}
.rag-evidence-tip,.rag-evidence-warning{font-size:12px;line-height:1.8;color:var(--text-muted);margin:14px 0}.rag-evidence-warning{color:var(--warning)}.rag-source-list{display:grid;gap:12px;padding-bottom:16px}.rag-evidence-card{border:1px solid var(--border-soft);border-radius:10px;padding:14px;background:var(--surface);min-width:0;scroll-margin:64px 0 16px}.rag-evidence-card.is-cited{border-color:var(--border-accent);background:var(--surface-muted,#f7fbff)}.rag-evidence-card.is-active{border:2px solid var(--accent);padding:13px;box-shadow:0 0 0 3px var(--accent-soft)}
.rag-source-toggle{display:flex;align-items:flex-start;gap:9px;width:100%;padding:0;border:0;background:transparent;text-align:left;color:var(--text-primary);cursor:pointer}.rag-source-number{flex-shrink:0;color:var(--accent);background:var(--accent-soft);border-radius:5px;padding:2px 5px;font-size:12px}.rag-source-filename{flex:1;min-width:0;overflow-wrap:anywhere;font-size:13px;line-height:1.7;font-weight:600}.rag-source-toggle>svg{margin-top:4px;color:var(--text-muted);transition:transform .15s}.rag-source-toggle>svg.expanded{transform:rotate(180deg)}.rag-source-location{display:flex;gap:7px;flex-wrap:wrap;align-items:center;font-size:11px;color:var(--text-muted);margin:9px 0}
.rag-source-text{white-space:pre-wrap;overflow-wrap:anywhere;color:var(--text-secondary);font-size:13px;line-height:1.85;display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden}.rag-source-text.is-expanded{display:block;-webkit-line-clamp:unset}.rag-source-footer{display:flex;justify-content:space-between;align-items:flex-end;gap:10px;flex-wrap:wrap;border-top:1px solid var(--border-soft);padding-top:10px;margin-top:12px}.rag-source-score{font-size:11px;color:var(--text-muted)}.rag-source-score small{display:block;margin-top:4px;font-size:10px}.rag-source-footer .n-button{font-size:11px}.rag-evidence-empty{display:grid;justify-items:center;gap:12px;text-align:center;padding:48px 8px;color:var(--text-muted);font-size:13px}.rag-evidence-empty p{font-size:12px;line-height:1.8;margin:0}
.rag-source-toggle:focus-visible,.rag-evidence-tabs button:focus-visible{outline:2px solid var(--focus-ring);outline-offset:3px}@media(prefers-reduced-motion:reduce){.rag-source-toggle>svg{transition:none}}@media(max-width:600px){.rag-evidence-tabs{gap:18px}.rag-evidence-card{padding:12px}.rag-evidence-card.is-active{padding:11px}}
</style>


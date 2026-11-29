<!-- 在会话中搜索和批量选择知识库，校验选择数量及可用性后提交检索范围。 -->
<script setup lang="ts">
import { computed, nextTick, onUnmounted, ref, useId, watch } from 'vue'
import { NButton, NInput, NModal, NSpin, type InputInst } from 'naive-ui'
import { ArrowUpRight, BookOpen, Search, X } from 'lucide-vue-next'
import type { KnowledgeBase } from '../api/rag'
import { useAuth } from '../stores/auth'
import { knowledgeSelectionLimit, sameKnowledgeSelection, updateKnowledgeSelection } from '../lib/knowledgeSelection'

const props = defineProps<{
  show: boolean; scopeKey: string; disabled: boolean; items: KnowledgeBase[]; committedIds: string[]
  loading: boolean; optionsError: string; applySelection: (ids: string[]) => Promise<void>
}>()
const emit = defineEmits<{ 'update:show': [value: boolean]; refresh: []; manage: []; closed: [] }>()
const auth = useAuth(), identifier = useId(), searchInput = ref<InputInst>()
const search = ref(''), draftIds = ref<string[]>([]), saving = ref(false), saveError = ref(''), selectionError = ref('')
let operation = 0
// 绑定知识库同时需要聊天和知识读取权限。
const allowed = computed(() => auth.can('chat:use') && auth.can('rag:read'))
// 将当前可用知识库标识收集为集合。
const available = computed(() => new Set(props.items.map(item => item.id)))
// 按名称筛选知识库，忽略首尾空格及大小写。
const filtered = computed(() => props.items.filter(item => item.name.toLocaleLowerCase().includes(search.value.trim().toLocaleLowerCase())))
// 找出草稿中当前已不可见的知识库。
const unavailableIds = computed(() => draftIds.value.filter(id => !available.value.has(id)))
// 只统计当前筛选结果内已选的知识库。
const selectedCount = computed(() => filtered.value.filter(item => draftIds.value.includes(item.id)).length)
// 当前筛选结果非空且全部选中时才显示全选。
const allChecked = computed(() => filtered.value.length > 0 && selectedCount.value === filtered.value.length)
// 部分条目已选但未全选时显示半选。
const partlyChecked = computed(() => selectedCount.value > 0 && !allChecked.value)
// 保存中、控件禁用或无权限时禁止编辑。
const blocked = computed(() => saving.value || props.disabled || !allowed.value)
// 按知识库集合比较草稿与已提交值。
const changed = computed(() => !sameKnowledgeSelection(draftIds.value, props.committedIds))
// 存在修改、未被阻止且选项加载成功时才可应用选择。
const canApply = computed(() => changed.value && !blocked.value && !props.loading && !props.optionsError)

// 按批更新已选知识库，检查选择上限并保留其他筛选页的选择。
function select(ids: string[], checked: boolean) {
  if (blocked.value || props.loading || props.optionsError) return
  const result = updateKnowledgeSelection(draftIds.value, ids, checked)
  draftIds.value = result.ids; selectionError.value = result.error
  saveError.value = ''
}

/** 原生复选框先改变DOM；超限拒绝时也需恢复它的可见状态。 */
function changeSelection(ids: string[], event: Event, all = false) {
  const input = event.target as HTMLInputElement
  select(ids, input.checked)
  input.checked = all ? allChecked.value : draftIds.value.includes(ids[0] || '')
  input.indeterminate = all && partlyChecked.value
}

// 关闭选择弹窗，并保留父组件对已确认范围的控制权。
function close() { if (!saving.value) emit('update:show', false) }
// 同步弹窗显示状态，关闭时处理当前交互状态。
function updateShow(show: boolean) { if (!show) close() }
// 从选择弹窗进入知识库管理入口。
function manage() { if (!saving.value) { emit('update:show', false); emit('manage') } }
// 弹窗就绪后将焦点移至搜索框，便于键盘筛选。
async function focusSearch() { await nextTick(); searchInput.value?.focus() }

/** 保存结果只属于当前这次打开；切页或关闭后到达的结果不能修改新弹层。 */
async function apply() {
  if (!canApply.value) return
  const epoch = ++operation, scope = props.scopeKey
  saving.value = true; saveError.value = ''; selectionError.value = ''
  try {
    await props.applySelection([...new Set(draftIds.value)])
    if (epoch === operation && scope === props.scopeKey && props.show) emit('update:show', false)
  } catch (error) {
    // 弹窗可能在保存期间关闭或切换会话，仅向仍对应这次提交的弹窗显示错误。
    if (epoch === operation && scope === props.scopeKey && props.show) saveError.value = (error as Error).message || '保存失败，请重试。'
  } finally { if (epoch === operation) saving.value = false }
}

// 切换窗口时废弃旧保存操作，打开时据当前已提交选择初始化。
watch(() => props.show, show => {
  operation++; saving.value = false; saveError.value = ''; selectionError.value = ''
  if (show) {
    if (props.disabled || !allowed.value) { emit('update:show', false); return }
    draftIds.value = [...new Set(props.committedIds)]; search.value = ''
  } else { draftIds.value = []; search.value = '' }
}, { immediate: true })
// 作用范围变化时使保存失效，清空草稿并关闭窗口。
watch([() => props.scopeKey, () => auth.user?.membership_id, allowed], () => {
  operation++; saving.value = false; draftIds.value = []; emit('update:show', false)
})
// 本次保存会使父级 busy=true；仅外部忙碌才关闭，保存失败时仍能保留草稿。
// 入口被禁用且没有正在提交的保存时关闭面板。
watch(() => props.disabled, disabled => { if (disabled && props.show && !saving.value) close() })
// 卸载时废弃尚未返回的提交。
onUnmounted(() => { operation++ })
</script>

<template>
  <NModal :show="show" :mask-closable="!saving" :close-on-esc="!saving" @update:show="updateShow" @after-enter="focusSearch" @after-leave="emit('closed')">
    <div class="knowledge-picker-modal" role="dialog" aria-modal="true" :aria-labelledby="`${identifier}-title`" :aria-describedby="`${identifier}-hint`" :aria-busy="saving">
      <header class="knowledge-picker-header">
        <div><span class="knowledge-picker-eyebrow">问答资料范围</span><h2 :id="`${identifier}-title`">选择知识库</h2></div>
        <button type="button" class="knowledge-picker-close" aria-label="关闭知识库选择" :disabled="saving" @click="close"><X :size="19" /></button>
      </header>
      <div class="knowledge-picker-search"><NInput ref="searchInput" v-model:value="search" clearable placeholder="搜索知识库名称" :maxlength="200" :disabled="saving" :input-props="{ 'aria-label': '搜索知识库名称' }"><template #prefix><Search :size="16" /></template></NInput></div>
      <div class="knowledge-picker-tools">
        <label class="knowledge-picker-select-all"><input type="checkbox" :checked="allChecked" :indeterminate.prop="partlyChecked" :disabled="blocked || loading || !!optionsError || !filtered.length" @change="changeSelection(filtered.map(/* 从筛选结果提取知识库标识。 */ item => item.id), $event, true)" /><span>全选当前结果</span></label>
        <button type="button" class="knowledge-picker-clear" :disabled="blocked || !draftIds.length || loading || !!optionsError" @click="select([...draftIds], false)">清空全部</button>
        <span class="knowledge-picker-count" role="status" aria-live="polite">已选 <strong>{{ draftIds.length }}</strong> / {{ knowledgeSelectionLimit }}</span>
      </div>
      <div class="knowledge-picker-results" :aria-busy="loading">
        <div v-if="loading" class="knowledge-picker-state" role="status"><NSpin :size="25" /><p>正在加载知识库…</p></div>
        <div v-else-if="optionsError" class="knowledge-picker-state" role="alert"><BookOpen :size="30" /><p>{{ optionsError }}</p><NButton :disabled="saving" @click="emit('refresh')">重新加载</NButton></div>
        <template v-else>
          <div class="knowledge-picker-list" role="group" aria-label="可用知识库">
            <label v-for="item in filtered" :key="item.id" class="knowledge-picker-row" :class="{ selected: draftIds.includes(item.id) }">
              <input type="checkbox" :checked="draftIds.includes(item.id)" :disabled="blocked" :aria-label="`选择知识库 ${item.name}`" @change="changeSelection([item.id], $event)" />
              <span class="knowledge-picker-book"><BookOpen :size="20" /></span>
              <span class="knowledge-picker-info"><strong>{{ item.name }}</strong><small>{{ item.ready_count || 0 }} 份就绪 · {{ item.visibility === 'private' ? '仅自己' : '组织共享' }}<span v-if="!item.ready_count"> · 暂无可检索资料</span></small></span>
            </label>
          </div>
          <div v-if="!filtered.length" class="knowledge-picker-state"><Search v-if="search" :size="28" /><BookOpen v-else :size="30" /><strong>{{ search ? '没有找到匹配的知识库' : '暂无可用知识库' }}</strong><p>{{ search ? '换个名称试试，已选项目会继续保留。' : '请先创建知识库并加入资料。' }}</p></div>
          <div v-if="unavailableIds.length" class="knowledge-picker-unavailable"><p>以下选择已不可用，可取消勾选后应用。</p><label v-for="id in unavailableIds" :key="id" class="knowledge-picker-row"><input type="checkbox" checked :disabled="blocked" aria-label="移除不可用知识库" @change="select([id], false)" /><span class="knowledge-picker-info"><strong>知识库已不可用</strong><small>可能已删除或没有访问权限</small></span></label></div>
        </template>
      </div>
      <footer class="knowledge-picker-footer">
        <p v-if="selectionError || saveError" class="knowledge-picker-error" role="alert">{{ selectionError || saveError }}</p>
        <p :id="`${identifier}-hint`" class="knowledge-picker-hint">点击应用后生效，仅检索已处理且有权访问的资料。</p>
        <div class="knowledge-picker-actions"><button type="button" class="knowledge-picker-manage" :disabled="saving" @click="manage">管理知识库<ArrowUpRight :size="14" /></button><div><NButton :disabled="saving" @click="close">取消</NButton><NButton type="primary" :loading="saving" :disabled="!canApply" @click="apply">应用选择（{{ draftIds.length }}）</NButton></div></div>
      </footer>
    </div>
  </NModal>
</template>

<style>
.knowledge-picker-modal{display:flex;flex-direction:column;width:480px;max-width:calc(100vw - 40px);max-height:min(660px,calc(100dvh - 64px));overflow:hidden;border:1px solid var(--border);border-radius:18px;background:var(--surface);color:var(--text-primary);box-shadow:0 22px 75px #173b6426}
.knowledge-picker-header{display:flex;align-items:center;justify-content:space-between;padding:22px 22px 16px;flex-shrink:0}.knowledge-picker-eyebrow{display:block;margin-bottom:3px;color:var(--text-muted);font-size:11px;letter-spacing:.08em}.knowledge-picker-header h2{margin:0;font-size:19px;line-height:1.5}.knowledge-picker-close{display:flex;align-items:center;justify-content:center;width:44px;height:44px;border:0;border-radius:10px;color:var(--text-secondary);background:transparent;cursor:pointer}.knowledge-picker-close:hover{background:var(--surface-hover)}
.knowledge-picker-search{padding:0 22px 8px;flex-shrink:0}.knowledge-picker-search .n-input{border-radius:9px}.knowledge-picker-tools{display:flex;align-items:center;gap:14px;min-height:48px;padding:0 22px;border-bottom:1px solid var(--border-soft);font-size:12px;flex-shrink:0}.knowledge-picker-select-all{display:flex;align-items:center;gap:8px;min-height:44px;cursor:pointer;white-space:nowrap}.knowledge-picker-modal input[type=checkbox]{width:17px;height:17px;accent-color:var(--accent);flex-shrink:0;margin:0;cursor:pointer}.knowledge-picker-modal input[type=checkbox]:focus-visible{outline:2px solid var(--focus-ring);outline-offset:3px}.knowledge-picker-clear{border:0;background:transparent;color:var(--accent);min-height:44px;padding:0;font:inherit;cursor:pointer;white-space:nowrap}.knowledge-picker-count{margin-left:auto;color:var(--text-muted);font-size:11px;white-space:nowrap}.knowledge-picker-count strong{color:var(--accent);font-weight:600}
.knowledge-picker-results{min-height:168px;max-height:330px;overflow-y:auto;overscroll-behavior:contain;padding:10px 12px;scrollbar-width:thin;scrollbar-color:var(--border-accent) transparent}.knowledge-picker-list{display:grid;gap:4px}.knowledge-picker-row{display:flex;align-items:center;gap:12px;min-height:72px;padding:12px 10px;border:1px solid transparent;border-radius:10px;cursor:pointer}.knowledge-picker-row:hover{background:var(--surface-hover)}.knowledge-picker-row.selected{background:var(--accent-soft);border-color:var(--border-accent)}.knowledge-picker-book{display:flex;align-items:center;justify-content:center;flex-shrink:0;color:var(--text-muted)}.selected .knowledge-picker-book{color:var(--accent)}.knowledge-picker-info{flex:1;min-width:0}.knowledge-picker-info strong{display:block;font-size:14px;font-weight:500;line-height:1.6;overflow-wrap:anywhere}.knowledge-picker-info small{display:block;margin-top:4px;color:var(--text-muted);font-size:11px;line-height:1.7;overflow-wrap:anywhere}.knowledge-picker-state{display:flex;min-height:148px;align-items:center;justify-content:center;flex-direction:column;gap:10px;text-align:center;color:var(--text-muted);padding:20px 10px;font-size:12px}.knowledge-picker-state strong{color:var(--text-secondary);font-size:14px}.knowledge-picker-state p{margin:0}.knowledge-picker-unavailable{margin-top:10px;border-top:1px solid var(--border-soft);padding-top:8px}.knowledge-picker-unavailable>p{margin:6px 10px;color:var(--warning);font-size:11px}
.knowledge-picker-footer{padding:14px 22px 18px;border-top:1px solid var(--border-soft);flex-shrink:0}.knowledge-picker-hint{margin:0 0 14px;color:var(--text-muted);font-size:11px;line-height:1.8}.knowledge-picker-error{margin:0 0 10px;color:var(--danger);font-size:12px;line-height:1.7;overflow-wrap:anywhere}.knowledge-picker-actions{display:flex;align-items:center;justify-content:space-between;gap:12px}.knowledge-picker-actions>div{display:flex;gap:9px}.knowledge-picker-actions .n-button{min-height:40px}.knowledge-picker-manage{display:inline-flex;align-items:center;gap:4px;padding:0;min-height:44px;border:0;background:transparent;color:var(--accent);font:inherit;font-size:12px;cursor:pointer;white-space:nowrap}.knowledge-picker-modal button:focus-visible{outline:2px solid var(--focus-ring);outline-offset:2px}.knowledge-picker-modal button:disabled,.knowledge-picker-modal input:disabled{cursor:not-allowed;opacity:.55}
@media(max-width:640px){.knowledge-picker-modal{position:fixed;left:0;right:0;bottom:0;width:100%;max-width:100vw;height:min(660px,calc(100dvh - 32px));max-height:calc(100dvh - 32px);margin:0!important;border-radius:18px 18px 0 0}.knowledge-picker-header{padding:17px 16px 10px}.knowledge-picker-search{padding:0 16px 8px}.knowledge-picker-tools{padding:0 16px;gap:12px}.knowledge-picker-count{font-size:10px}.knowledge-picker-results{flex:1;min-height:0;max-height:none;padding:8px}.knowledge-picker-row{padding:12px 8px;gap:10px}.knowledge-picker-footer{padding:12px 16px max(16px,env(safe-area-inset-bottom))}.knowledge-picker-actions{gap:6px}.knowledge-picker-actions>div{gap:7px}.knowledge-picker-actions .n-button{min-height:44px;padding-inline:12px}}
</style>

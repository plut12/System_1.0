<!-- 按名称筛选当前会话的产物，让用户打开新的预览标签或切换到已有标签。 -->
<script setup lang="ts">
import { computed, nextTick, ref, useId, watch } from 'vue'
import { NInput, NModal, type InputInst } from 'naive-ui'
import { FileText, Plus, Search, X } from 'lucide-vue-next'
import type { PreviewDocument } from '../composables/useDocumentPreview'

const props = defineProps<{ show: boolean; documents: PreviewDocument[]; openedKeys: string[] }>()
const emit = defineEmits<{ 'update:show': [value: boolean]; select: [key: string]; closed: [] }>()
const search = ref(''), input = ref<InputInst>(), titleId = useId()
// 用集合记录已打开的文稿，供选择器标记。
const opened = computed(() => new Set(props.openedKeys))
// 按标题或标签搜索文稿，忽略大小写。
const filtered = computed(() => props.documents.filter(item => `${item.title} ${item.label}`.toLocaleLowerCase().includes(search.value.trim().toLocaleLowerCase())))
// 重新打开选择器时清空上次搜索。
watch(() => props.show, show => { if (show) search.value = '' })
/** 添加是可逆的标签操作；选中已打开的产物只切换活动标签。 */
function select(key: string) { emit('select', key); emit('update:show', false) }
/** 等待模态容器建立焦点约束后再聚焦搜索输入。 */
async function focus() { await nextTick(); input.value?.focus() }
</script>
<template>
  <NModal :show="show" @update:show="emit('update:show', $event)" @after-enter="focus" @after-leave="emit('closed')">
    <div class="artifact-picker-modal" role="dialog" aria-modal="true" :aria-labelledby="titleId">
      <header><h2 :id="titleId">添加产物</h2><button type="button" class="icon-button" aria-label="关闭添加产物" @click="emit('update:show', false)"><X :size="18" /></button></header>
      <p>选择本会话生成的文档，添加到预览标签。</p>
      <NInput ref="input" v-model:value="search" clearable :maxlength="200" placeholder="搜索产物名称" :input-props="{ 'aria-label': '搜索产物' }"><template #prefix><Search :size="15" /></template></NInput>
      <div class="artifact-picker-list" aria-label="可添加的产物"><button v-for="item in filtered" :key="item.key" type="button" :aria-label="`${opened.has(item.key) ? '切换到' : '添加产物'} ${item.title}`" @click="select(item.key)"><FileText :size="22" /><span><strong>{{ item.title }}</strong><small>{{ item.label }}<template v-if="opened.has(item.key)"> · 已打开</template></small></span><Plus v-if="!opened.has(item.key)" :size="16" /></button><div v-if="!filtered.length" class="artifact-picker-empty"><FileText :size="30" /><p>{{ search ? '没有找到匹配的产物。' : '本会话暂无可预览的文档附件。' }}</p></div></div>
    </div>
  </NModal>
</template>
<style scoped>
.artifact-picker-modal{display:flex;flex-direction:column;width:580px;max-width:calc(100vw - 32px);max-height:calc(100dvh - 48px);padding:20px;border:1px solid var(--border);border-radius:14px;background:var(--surface);color:var(--text-primary);box-shadow:0 20px 60px #173b6426}
header{display:flex;align-items:center;justify-content:space-between;gap:12px}h2{margin:0;font-size:17px}.artifact-picker-modal>p{color:var(--text-muted);font-size:12px;line-height:1.7;margin:10px 0 16px}
.artifact-picker-list{margin-top:12px;min-height:0;overflow-y:auto;overscroll-behavior:contain;scrollbar-width:thin}.artifact-picker-list>button{display:flex;align-items:center;gap:12px;width:100%;padding:13px 8px;border:0;border-bottom:1px solid var(--border-soft);background:transparent;text-align:left;color:var(--text-primary);font-size:13px}.artifact-picker-list>button:hover{background:var(--accent-soft)}.artifact-picker-list>button>svg{color:var(--accent)}.artifact-picker-list>button>span{flex:1;min-width:0}.artifact-picker-list strong{display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-weight:500}.artifact-picker-list small{display:block;color:var(--text-muted);font-size:11px;margin-top:4px}.artifact-picker-empty{display:flex;align-items:center;justify-content:center;flex-direction:column;gap:15px;min-height:150px;color:var(--text-muted);font-size:12px}
@media(max-width:600px){.artifact-picker-modal{padding:16px}}
</style>

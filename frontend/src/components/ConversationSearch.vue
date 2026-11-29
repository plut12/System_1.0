<!-- 搜索个人会话并区分当前和已归档记录，支持打开或恢复所选会话。 -->
<script setup lang="ts">
import { onUnmounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { NButton, NInput, NModal, NPagination, NSpin, useMessage } from 'naive-ui'
import { Archive, MessageCircle, Search, Undo2 } from 'lucide-vue-next'
import { api, formatTime, type Page } from '../api/client'
import { useAuth } from '../stores/auth'
import { useConversations, type Conversation } from '../stores/conversations'

const props = defineProps<{ show: boolean }>()
const emit = defineEmits<{ 'update:show': [value: boolean]; navigate: [] }>()
const auth = useAuth(), chats = useConversations(), router = useRouter(), toast = useMessage()
const query = ref(''), archived = ref(false), page = ref(1), total = ref(0)
const rows = ref<Conversation[]>([]), loading = ref(false), restoring = ref(''), error = ref('')
let epoch = 0, timer: ReturnType<typeof setTimeout> | undefined
// 按当前搜索条件加载会话，避免旧请求结果覆盖新条件。
async function load() {
  const token = ++epoch
  loading.value = true; error.value = ''
  try {
    const params = new URLSearchParams({ page: String(page.value), page_size: '15', q: query.value.trim(), archived: String(archived.value) })
    const data = await api<Page<Conversation>>(`/conversations?${params}`)
    if (token !== epoch) return
    rows.value = data.items; total.value = data.total
    if (!rows.value.length && page.value > 1) { page.value--; await load() }
  } catch (e) { if (token === epoch) error.value = (e as Error).message }
  finally { if (token === epoch) loading.value = false }
}
// 将新输入作为搜索条件，重新查询可见的会话记录。
function search() { clearTimeout(timer); epoch++; rows.value = []; total.value = 0; page.value = 1; if (props.show) timer = setTimeout(load, 250) }
// 跳转至选中的个人会话，并关闭搜索界面。
async function open(item: Conversation) { emit('update:show', false); await router.push(`/chat/${item.id}`); emit('navigate') }
// 恢复已归档会话，刷新搜索结果和历史列表。
async function restore(item: Conversation) {
  const generation = auth.viewEpoch
  restoring.value = item.id
  try {
    await api(`/conversations/${item.id}/restore`, { method: 'POST' })
    if (generation !== auth.viewEpoch) return
    await chats.load(); await load(); toast.success('会话已恢复'); await open(item)
  } catch (e) { if (generation === auth.viewEpoch) toast.error((e as Error).message) }
  finally { restoring.value = '' }
}
watch([query, archived], search)
// 打开时从第一页加载，关闭时取消待触发查询并使旧响应失效。
watch(() => props.show, visible => {
  clearTimeout(timer); epoch++
  if (visible) { page.value = 1; void load() }
  else { rows.value = []; error.value = ''; loading.value = false }
})
// 身份变化时清除定时器、搜索条件及已有结果，并关闭面板。
watch(() => auth.viewEpoch, () => { epoch++; clearTimeout(timer); rows.value = []; query.value = ''; emit('update:show', false) })
// 卸载时使未完成请求失效并取消待触发搜索。
onUnmounted(() => { epoch++; clearTimeout(timer) })
</script>

<template>
  <NModal :show="show" preset="card" title="查找会话" class="conversation-search-modal" @update:show="emit('update:show', $event)">
    <NInput v-model:value="query" clearable autofocus placeholder="搜索会话标题" :maxlength="200" :input-props="{ 'aria-label': '搜索会话标题' }"><template #prefix><Search :size="17" /></template></NInput>
    <div class="history-search-tabs" aria-label="会话范围">
      <button :aria-pressed="!archived" @click="archived = false"><MessageCircle :size="16" />全部会话</button>
      <button :aria-pressed="archived" @click="archived = true"><Archive :size="16" />已归档</button>
    </div>
    <p v-if="archived" class="history-search-hint">归档保留原有消息和附件，恢复后即可继续查看。</p>
    <p v-if="error" class="inline-error" role="alert">{{ error }} <NButton text @click="load">重试</NButton></p>
    <NSpin :show="loading"><div class="history-search-results">
      <article v-for="item in rows" :key="item.id" class="history-search-row">
        <button v-if="!archived" class="history-search-open" @click="open(item)"><MessageCircle :size="18" /><span><strong>{{ item.title }}</strong><time>{{ formatTime(item.updated_at) }}</time></span></button>
        <div v-else class="history-search-open"><Archive :size="18" /><span><strong>{{ item.title }}</strong><time>{{ formatTime(item.updated_at) }}</time></span></div>
        <NButton v-if="archived" secondary :loading="restoring === item.id" :disabled="!!restoring" :aria-label="`恢复会话 ${item.title}`" @click="restore(item)"><template #icon><Undo2 :size="16" /></template>恢复</NButton>
      </article>
      <p v-if="!loading && !error && !rows.length" class="history-search-empty">{{ query ? '没有找到匹配的会话，试试其他关键词。' : archived ? '没有已归档的会话。' : '发送第一条消息后，会话会出现在这里。' }}</p>
    </div></NSpin>
    <div class="history-search-footer"><span>共 {{ total }} 个会话</span><NPagination v-model:page="page" :item-count="total" :page-size="15" simple :disabled="loading" @update:page="load" /></div>
  </NModal>
</template>

<style>
.conversation-search-modal{width:min(640px,calc(100vw - 32px));max-height:calc(100dvh - 40px)}
.conversation-search-modal>.n-card__content{overflow:auto;min-height:0}
.history-search-tabs{display:flex;gap:8px;margin:16px 0}
.history-search-tabs button{display:flex;align-items:center;gap:7px;min-height:40px;padding:8px 13px;border:0;border-radius:8px;background:var(--surface-sunken);color:var(--text-secondary)}
.history-search-tabs button[aria-pressed=true]{background:var(--accent-soft);color:var(--accent)}
.history-search-hint,.history-search-footer{font-size:12px;color:var(--text-muted)}
.history-search-results{min-height:160px;max-height:50dvh;overflow-y:auto}
.history-search-row{display:flex;align-items:center;gap:12px;border-bottom:1px solid var(--border-soft);padding:4px}
.history-search-open{display:flex;align-items:center;gap:12px;flex:1;min-width:0;text-align:left;padding:12px 6px;background:none;border:0;color:var(--text-primary);border-radius:8px}
button.history-search-open:hover{background:var(--surface-hover)}
.history-search-open>span{min-width:0}.history-search-open strong{display:block;font-size:14px;font-weight:500;overflow-wrap:anywhere}.history-search-open time{display:block;margin-top:4px;color:var(--text-muted);font-size:12px}
.history-search-empty{padding:35px 14px;text-align:center;font-size:13px;color:var(--text-muted)}
.history-search-footer{display:flex;justify-content:space-between;gap:12px;align-items:center;padding-top:16px}
</style>

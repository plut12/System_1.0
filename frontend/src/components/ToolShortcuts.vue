<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { FileDown, FolderOpen, Globe2, Sheet } from 'lucide-vue-next'
import { NButton, NModal, useMessage } from 'naive-ui'
import { api, type Page } from '../api/client'
import type { ChatMessage } from '../api/conversation'
import type { ToolDefinition } from '../api/tools'
import { initialCapabilityText, toolChoice } from '../api/turnCapabilities'
import { draftKey, readConversationDraft, writeConversationDraft } from '../lib/conversationDrafts'
import { documentFormats, exportableReply, toolGroups } from '../lib/toolShortcuts'
import { useAuth } from '../stores/auth'
import { useConversations } from '../stores/conversations'
import type { MemberLayout } from '../api/catalogLayouts'
import { projectLayout } from '../lib/catalogLayout'
import CatalogCategories from './CatalogCategories.vue'
import CatalogHighlights from './CatalogHighlights.vue'

const props = defineProps<{ tools: ToolDefinition[]; query?: string; layout?: MemberLayout; editable?: boolean }>()
const category = defineModel<string>('category', { required: true })
const icons = { search: Globe2, read: FolderOpen, csv: Sheet, export: FileDown }
const layoutGroups = computed(() => projectLayout(props.layout, 'tools',
  toolGroups(props.tools).filter(group => group.actions.some(tool => tool.direct_available))))
const current = computed(() => layoutGroups.value.categories.find(item => item.id === category.value))
const results = computed(() => toolGroups(props.tools, props.query))
// 搜索命中组内某格式时，继续以该格式作为快捷入口的默认动作。
const groups = computed(() => current.value
  ? current.value.entries.flatMap(group => results.value.filter(item => item.id === group.id))
  : results.value)
const auth = useAuth(), chats = useConversations(), toast = useMessage()
const route = useRoute(), router = useRouter()
const active = ref(''), actionKey = ref(''), destination = ref(''), reply = ref('')
const group = computed(() => results.value.find(g => g.id === active.value))
const action = computed(() => group.value?.actions.find(t => t.key === actionKey.value))
const exporting = computed(() => documentFormats.includes(actionKey.value))
const replies = ref<{ id: string; label: string }[]>([])
const waiting = ref(false), error = ref(''), nextPage = ref(0)
const selectedChat = computed(() => chats.items.find(chat => chat.id === destination.value))
const disabled = computed(() => {
  if (!auth.can('chat:use')) return '当前角色没有会话使用权限'
  if (!action.value?.direct_available) return action.value?.unavailable_reason || '暂不可用'
  if (selectedChat.value?.project_workspace_archived) return '请选择未归档的空间'
  if (actionKey.value === 'csv_statistics' && selectedChat.value?.project_workspace_id && !action.value.sandbox_allow_projects) return '当前仅支持个人会话统计'
  return ''
})
function open(g: typeof groups.value[number]) {
  const from = route.query.from
  destination.value = typeof from === 'string' && chats.items.some(c => c.id === from) ? from : ''
  active.value = g.id
  actionKey.value = g.first.key
}
async function moreChats() {
  try { await chats.loadMore() }
  catch { toast.warning('暂时无法加载更多会话，请重试') }
}
let request = 0
async function loadReplies() {
  const id = destination.value, page = nextPage.value, sequence = ++request
  waiting.value = true
  error.value = ''
  try {
    const result = await api<Page<ChatMessage>>('/conversations/' + encodeURIComponent(id) + '/messages?page=' + page)
    if (sequence !== request) return
    replies.value.push(...result.items.filter(exportableReply)
      .map(m => ({ id: m.id, label: m.content.trim().slice(0, 75) })))
    nextPage.value = result.items.length && page * result.page_size < result.total ? page + 1 : 0
    if (page === 1 && replies.value.length === 1 && !nextPage.value) reply.value = replies.value[0].id
  } catch {
    if (sequence === request) error.value = '加载回复失败，请重试。'
  } finally { if (sequence === request) waiting.value = false }
}
watch([active, destination, exporting], () => {
  request++
  waiting.value = false
  error.value = ''
  replies.value = []
  reply.value = ''
  nextPage.value = 1
  if (active.value && exporting.value && destination.value) void loadReplies()
})
async function stage() {
  if (!action.value || disabled.value || !auth.user) return
  const choice = toolChoice(action.value)
  const id = destination.value
  if (exporting.value) {
    if (!id || !replies.value.some(m => m.id === reply.value)) return
    choice.selection.source_message_id = reply.value
  }
  const key = draftKey(auth.user.org.id, auth.user.membership_id, id)
  const draft = readConversationDraft(key)
  if (draft.source) {
    toast.warning('草稿已有外部资料，请先处理这份资料或另选会话。')
    return
  }
  if (draft.expert || draft.capability || draft.skillArguments || draft.entryScene === 'expert') {
    toast.warning('此处已有专家或本条能力，请先在原会话处理草稿，或另选会话。')
    return
  }
  if (draft.attachments.length && !['read_file', 'csv_statistics'].includes(choice.selection.key)) {
    toast.warning('此操作不使用原草稿的附件，请先处理附件或另选会话。')
    return
  }
  writeConversationDraft(key, { ...draft, capability: choice, text: draft.text || initialCapabilityText(choice) })
  active.value = ''
  await router.push(id ? '/chat/' + encodeURIComponent(id) : '/')
}
</script>

<template>
  <section v-if="groups.length || current" class="tool-shortcuts" aria-label="快捷操作">
    <div class="shortcut-title"><h3>快捷操作</h3><span>内置功能，无需连接</span></div>
    <CatalogHighlights v-if="!query?.trim()" :groups="layoutGroups.highlights" @open="open">
      <template #icon="{ item }"><component :is="icons[item.id]" :size="21" /></template>
    </CatalogHighlights>
    <CatalogCategories v-if="layoutGroups.categories.length || editable" v-model="category" :options="layoutGroups.categories"
      label="内置工具分类" surface="tools" :custom="layout?.custom" :editable="editable" />
    <p v-if="current && !groups.length">此分类没有匹配的工具。<NButton text @click="category = ''">在全部中搜索</NButton></p>
    <div class="shortcut-grid">
      <button v-for="g in groups" :key="g.id" type="button" :aria-label="'查看' + g.first.name + '工具'"
        @click="open(g)">
        <component :is="icons[g.id]" :size="21" />
        <span><strong>{{ g.name }}</strong><span v-if="current?.notes.get(g.id)" class="catalog-recommendation">{{ current.notes.get(g.id) }}</span>
          <small>{{ g.actions.some(t => t.direct_available) ? g.hint : '暂不可用，查看原因' }}</small></span>
      </button>
    </div>
    <NModal v-if="group" show preset="card" :title="group.name" class="form-modal" style="width:min(510px,94vw)"
      @update:show="show => !show && (active = '')">
      <div class="shortcut-options">
        <label v-if="group.actions.length > 1">选择操作
          <select v-model="actionKey"><option v-for="tool in group.actions" :key="tool.key" :value="tool.key">
            {{ tool.key === 'save_markdown' ? '将输入的正文保存为 Markdown' : tool.name }}
          </option></select>
        </label>
        <p>{{ action?.description }}</p>
        <label>{{ exporting ? '选择原会话' : '使用位置' }}
          <select v-model="destination">
            <option v-if="!exporting" value="">新对话草稿</option>
            <option v-else value="" disabled>请选择已有回复的会话</option>
            <option v-for="chat in chats.items" :key="chat.id" :value="chat.id">{{ chat.title }}</option>
          </select>
        </label>
        <NButton v-if="chats.hasMore" text :loading="chats.loading" @click="moreChats">更多会话</NButton>
        <template v-if="exporting">
          <label v-if="replies.length">导出来源
            <select v-model="reply">
              <option value="" disabled>请选择已完成的回复</option>
              <option v-for="m in replies" :key="m.id" :value="m.id">{{ m.label }}</option>
            </select>
          </label>
          <span v-if="waiting" role="status">正在加载回复…</span>
          <p v-else-if="error" role="alert">{{ error }}<NButton text @click="loadReplies">重试</NButton></p>
          <p v-else-if="destination && !replies.length">未找到可直接导出的回复。知识库回答请在原会话使用引文报告。</p>
          <NButton v-if="destination && nextPage && !waiting && !error" text @click="loadReplies">加载更早回复</NButton>
          <small>也可以在回复下方选择「导出」，直接生成文件或下载 Markdown。</small>
        </template>
        <small v-if="disabled" role="status">{{ disabled }}</small>
        <small v-else>只带入草稿，确认发送后才执行。</small>
        <NButton type="primary" :disabled="!!disabled || (exporting && (!destination || !reply))" @click="stage">在对话中使用</NButton>
      </div>
    </NModal>
  </section>
</template>

<style scoped>
.tool-shortcuts { margin-block:22px 8px }
.shortcut-title { display:flex; align-items:center; justify-content:space-between; flex-wrap:wrap; gap:8px; margin-bottom:12px }
.shortcut-title h3 { margin:0; font-size:17px }
.shortcut-title span, .shortcut-grid small, .shortcut-options small { font-size:13px; color:var(--text-muted) }
.shortcut-grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(200px,100%),1fr)); gap:12px }
.shortcut-grid button { display:flex; align-items:center; gap:12px; text-align:left; border:1px solid var(--border-soft); border-radius:12px; padding:15px; color:inherit; background:var(--surface); cursor:pointer }
.shortcut-grid button:hover, .shortcut-grid button:focus-visible { border-color:var(--accent); background:var(--accent-soft) }
.shortcut-grid svg { color:var(--accent); flex:none }
.shortcut-grid strong, .shortcut-grid small { display:block; line-height:1.65 }
.shortcut-grid strong { font-size:15px }
.shortcut-options, .shortcut-options label { display:grid; min-width:0; gap:12px }
.shortcut-options p { margin:0; line-height:1.7 }
.shortcut-options select { width:100%; height:38px; min-width:0; padding:0 9px; border:1px solid var(--border-soft); border-radius:8px; color:inherit; background:var(--surface) }
</style>

<!-- 在导入的专家会话中提交需求和附件，跟踪任务执行并恢复历史记录。 -->
<script setup lang="ts">
import { computed, inject, nextTick, onMounted, onUnmounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { NButton, NModal, useMessage } from 'naive-ui'
import { ArrowLeft, Bot, FolderOpen, PanelRightOpen } from 'lucide-vue-next'
import ConversationComposer from '../../components/ConversationComposer.vue'
import { useConversationDraft } from '../../composables/useConversationDraft'
import ConversationMessage from '../../components/ConversationMessage.vue'
import DocumentPreviewPanel from '../../components/DocumentPreviewPanel.vue'
import TaskRunCard from '../../components/TaskRunCard.vue'
import MarkdownReply from '../../components/MarkdownReply.vue'
import { useDocumentPreview } from '../../composables/useDocumentPreview'
import { api, type Page } from '../../api/client'
import { agentCatalog, manuscriptOptions, type AgentDefinition, type ManuscriptOptions } from '../../api/agents'
import type { Attachment, ChatMessage, ChatModel, MessageFeedback } from '../../api/conversation'
import { cancelTask, startTask, type TaskRun } from '../../api/tasks'
import type { WorkspaceHost } from '../../api/workspaces'
import { useConversations, type Conversation } from '../../stores/conversations'
import { useConversationActivity } from '../../stores/conversationActivity'
import { useMemoryDraft } from '../../stores/memory'
import { useAuth } from '../../stores/auth'
import { clearPendingRequest, draftKey, existingTaskRequest, pendingRequest, type InitialExpertSubmission, type SourceRef } from '../../lib/conversationDrafts'
import { permissionFields, waitForPermissionRead } from '../../api/executionPermissions'

const props = defineProps<{ conversation: Conversation; options: ManuscriptOptions; initialDraft?: string; initialAttachments?: Attachment[]; initialSubmission?: InitialExpertSubmission; launching?: boolean }>()
const emit = defineEmits<{ 'agent-change': [key: string | null, draft: string, modelId: string | null, attachments: Attachment[], releaseId?: string]; 'initial-submit-consumed': [] }>()
const router = useRouter(), route = useRoute(), chats = useConversations(), activity = useConversationActivity(), toast = useMessage()
const workspace = inject<WorkspaceHost>('project-workspace')
const agent = ref<AgentDefinition | null>(null), options = ref(props.options)
const messages = ref<ChatMessage[]>([]), draft = ref(props.initialDraft || ''), attachments = ref<Attachment[]>([...(props.initialAttachments || [])])
const externalSource = ref<SourceRef>()
const savedDraft = useConversationDraft(props.conversation.id, draft, attachments, externalSource)
const auth = useAuth(), storageKey = draftKey(auth.user?.org.id || '', auth.user?.membership_id || '', props.conversation.id)
const pinned = computed(() => options.value.expert || props.conversation.expert)
const examples = computed(() => options.value.examples || agent.value?.examples || [])
const modelId = ref<string | null>(props.conversation.model_config_id), loading = ref(true), sending = ref(false), stopping = ref(false)
const modelSaving = ref(false), optionsLoading = ref(false), error = ref(''), optionsError = ref(''), infoOpen = ref(false)
const uploading = ref(false)
const historyError = ref('')
const total = ref(0), page = ref(1), olderLoading = ref(false), latest = ref<HTMLElement>()
const messageList = ref<HTMLElement>()
const submittedRun = ref<TaskRun | null>(null)
// 优先跟踪刚提交且仍活动的运行，随后查找流式消息关联的运行。
const activeId = computed(() => submittedRun.value && !['completed', 'failed', 'cancelled'].includes(submittedRun.value.status) ? submittedRun.value.id
  : messages.value.find(/* 从助手的流式消息中定位尚未结束的任务。 */ item => item.role === 'assistant' && item.status === 'streaming' && item.run?.task_run_id)?.run?.task_run_id)
// 根据活动运行标识决定是否处于执行状态。
const active = computed(() => !!activeId.value)
// 历史尚未包含新运行时临时展示本地提交结果。
const fallbackRun = computed(() => submittedRun.value && !messages.value.some(item => item.run?.task_run_id === submittedRun.value?.id) ? submittedRun.value : null)
// 加载、发送、停止或仍有运行时禁止重复提交。
const busy = computed(() => loading.value || sending.value || stopping.value || !!active.value || !!props.launching)
// 优先采用专家定义的名称，其次使用会话选项中的名称。
const displayName = computed(() => pinned.value?.display_name || agent.value?.name || options.value.agent_name || '专家')
// 把专家会话可选模型转换为通用模型配置。
const models = computed<ChatModel[]>(() => options.value.models.map(item => ({ ...item, model_name: item.name, provider: item.provider as ChatModel['provider'], is_available: true })))
// 已选模型不在当前可用列表时提示重新选择。
const unavailable = computed(() => !!modelId.value && !models.value.some(item => item.id === modelId.value))
let alive = true, loadEpoch = 0, modelEpoch = 0, follow = true
let initialSubmission = props.initialSubmission
let refreshTimer: ReturnType<typeof setTimeout> | undefined
const terminalSeen = new Map<string, number>()
const previewExpanded = ref(false), previewModal = ref(false)
const { documents: previewDocuments, availableDocuments: previewAvailable, activeKey: previewKey, opened: previewOpen, acceptRun: acceptPreviewRun, previewFile, addDocument, closeDocument } =
  useDocumentPreview(computed(/* 以会话标识隔离文稿预览状态。 */ () => props.conversation.id), messages, true)
// 将提交后的反馈结果写回对应回答，让界面反映服务端确认的评价。
function updateFeedback(id: string, feedback: MessageFeedback) { /* 按消息标识找到要更新的历史项。 */ const message = messages.value.find(item => item.id === id); if (message) Object.assign(message, feedback) }
// 把消息正文和来源标识暂存为个人记忆草稿，再打开记忆管理页。
function remember(message: ChatMessage) { useMemoryDraft().draft = { content: message.content, message_id: message.id }; void router.push('/memory') }

// 仅在用户保持跟随时滚动到新消息，避免打断其阅读历史。
function scroll() { if (follow) /* 等待消息渲染后滚动到底部，页面已卸载则忽略。 */ void nextTick(() => { if (alive) latest.value?.scrollIntoView({ block: 'end' }) }) }
// 根据当前滚动位置判断是否恢复后续消息的自动跟随。
function trackScroll(event: Event) { const element = event.target as HTMLElement; follow = element.scrollHeight - element.scrollTop - element.clientHeight < 140 }
// 分栏会改变换行和输入区高度，只在用户原本跟随最新消息时保持底部可见。
let listObserver: ResizeObserver | undefined
onMounted(() => {
  listObserver = new ResizeObserver(() => {
    if (messages.value.length || fallbackRun.value) scroll()
  })
  if (messageList.value) listObserver.observe(messageList.value)
})
onUnmounted(() => listObserver?.disconnect())
// 分页恢复导入专家的会话消息，并对齐活动任务与当前历史。
async function history(older = false, quiet = false) {
  if (older && olderLoading.value) return
  const operation = ++loadEpoch, nextPage = older ? page.value + 1 : 1
  if (older) olderLoading.value = true
  else if (!quiet) loading.value = true
  try {
    const result = await api<Page<ChatMessage>>(`/conversations/${props.conversation.id}/messages?page=${nextPage}`)
    if (!alive || operation !== loadEpoch) return
    historyError.value = ''
    page.value = nextPage; total.value = result.total
    // 只追加当前历史中还不存在的消息。
    messages.value = older ? [...result.items.filter(item => !messages.value.some(current => current.id === item.id)), ...messages.value] : result.items
    // 历史中出现已提交任务后即可撤下临时运行卡片。
    if (submittedRun.value && messages.value.some(item => item.run?.task_run_id === submittedRun.value?.id)) submittedRun.value = null
    activity.confirmView(props.conversation.id); scroll()
  } catch (e) { if (alive && operation === loadEpoch) historyError.value = (e as Error).message }
  finally { if (alive && operation === loadEpoch) { loading.value = false; olderLoading.value = false } }
}
// 刷新当前会话的可用模型列表，避免沿用失效的选择。
async function refreshModels() {
  const operation = ++modelEpoch; optionsLoading.value = true; optionsError.value = ''
  try { const value = await manuscriptOptions(props.conversation.agent_key || '', pinned.value ? props.conversation.id : undefined); if (alive && operation === modelEpoch) options.value = value }
  catch (e) { if (alive && operation === modelEpoch) optionsError.value = (e as Error).message }
  finally { if (alive && operation === modelEpoch) optionsLoading.value = false }
}
// 将新模型选择保存到当前会话，处理保存失败或迟到的响应。
async function changeModel(value: string | null) {
  if (busy.value || uploading.value || modelSaving.value) return
  const previous = modelId.value; modelId.value = value; modelSaving.value = true
  try { await api(`/conversations/${props.conversation.id}/model`, { method: 'PATCH', body: JSON.stringify({ model_config_id: value }) }) }
  catch (e) { if (alive) { modelId.value = previous; toast.error((e as Error).message) } }
  finally { if (alive) modelSaving.value = false }
}
// 向外层提交换专家请求，传递未发送草稿、模型和附件选择。
function changeAgent(key: string | null, releaseId?: string) {
  if (busy.value || uploading.value || modelSaving.value ||
      (key === props.conversation.agent_key && (!releaseId || releaseId === pinned.value?.release_id))) return
  emit('agent-change', key, draft.value, modelId.value, [...attachments.value], releaseId)
}
function taskSignature(content: string, attachmentIds: string[], source?: SourceRef) {
  const conversation = props.conversation
  return JSON.stringify([modelId.value, content, attachmentIds, conversation.project_workspace_id,
    conversation.workspace_revision ?? 0, pinned.value?.release_id, permissionFields(conversation.id), ...(source ? [source.connector ?? source.id] : [])])
}
function confirmSubmission(requestId: string, revision: number, source?: SourceRef) {
  workspace?.markSubmitted(props.conversation.id)
  clearPendingRequest(storageKey, requestId)
  savedDraft.consume(revision)
  if (source && externalSource.value === source) externalSource.value = undefined
}
// 提交导入专家任务时绑定草稿、附件和请求身份，成功才清理本次已提交内容。
async function run() {
  if (externalSource.value && attachments.value.length) { error.value = '一次只处理一份外部资料，请先移除附件'; return }
  if (externalSource.value && !externalSource.value.connector && !(Date.parse(externalSource.value.expires) > Date.now())) { error.value = '资料选择已过期，请重新选择'; return }
  if (busy.value || uploading.value || modelSaving.value) return
  initialSubmission = undefined
  if (!draft.value.trim()) { error.value = '请说明希望专家如何处理附件或提供任务要求。'; return }
  if (!modelId.value || unavailable.value) { error.value = '请先选择可用的对话模型。'; return }
  if (!options.value.agent_enabled || !options.value.can_create) { error.value = options.value.blocked_reason || '当前专家或关联能力不可用，请刷新配置或联系管理员。'; return }
  const submittedRevision = savedDraft.revision(), source = externalSource.value
  // 从附件草稿提取随任务提交的文件标识。
  const content = draft.value.trim(), attachmentIds = attachments.value.map(file => file.id)
  sending.value = true; error.value = ''; follow = true
  let requestId = ''
  try {
    await waitForPermissionRead(props.conversation.id)
    if (!alive) return
    requestId = pendingRequest(storageKey, taskSignature(content, attachmentIds, source), crypto.randomUUID())
    const created = await startTask(props.conversation.id, content, requestId, attachmentIds, undefined,
      props.conversation.workspace_revision ?? 0, pinned.value?.release_id, undefined, undefined, undefined, undefined, source?.connector ?? source?.id)
    if (!alive) return
    // 创建响应是持久任务凭据；历史暂时不可用时仍提供运行锁、进度和停止入口。
    submittedRun.value = created
    confirmSubmission(requestId, submittedRevision, source)
    await history(false, true); await chats.load(); void activity.refresh(); scroll()
  } catch (e) {
    if (alive) {
      error.value = (e as Error).message
      await history(false, true)
      if (alive && requestId && messages.value.some(item => item.client_request_id === requestId)) {
        confirmSubmission(requestId, submittedRevision, source)
        error.value = ''
      } else if (alive) workspace?.markSubmissionFailed(props.conversation.id)
    }
  }
  finally { if (alive) sending.value = false }
}
// 请求取消当前运行，让任务状态以服务端确认结果为准。
async function stop() {
  const id = activeId.value
  if (!id || stopping.value) return
  stopping.value = true
  try { taskChanged(await cancelTask(id)) }
  catch (e) { if (alive) toast.error((e as Error).message) }
  finally { if (alive) stopping.value = false }
}
// 将任务卡片的状态变化并入当前会话，过滤已卸载页面或其他会话的更新。
function taskChanged(value: TaskRun) {
  if (!alive || value.conversation_id !== props.conversation.id) return
  if (submittedRun.value?.id === value.id) submittedRun.value = value
  acceptPreviewRun(value)
  // 从历史消息定位运行状态更新的目标。
  const message = messages.value.find(item => item.run?.task_run_id === value.id)
  if (message) {
    message.status = ({ completed: 'complete', failed: 'failed', cancelled: 'cancelled' } as const)[value.status as 'completed' | 'failed' | 'cancelled'] || 'streaming'
    message.run = { ...message.run, error_code: value.last_error_code || undefined, error_message: value.last_error_message || undefined }
    if (value.status === 'completed' && value.state.final) message.content = value.state.final
  }
  void activity.refresh(); scroll()
  if (['completed', 'failed', 'cancelled'].includes(value.status) && terminalSeen.get(value.id) !== value.event_sequence) {
    terminalSeen.set(value.id, value.event_sequence)
    if (refreshTimer) clearTimeout(refreshTimer)
    // 延时更新前检查页面仍有效，再刷新消息与会话清单。
    refreshTimer = setTimeout(() => { if (alive) { void history(false, true); void chats.load() } }, 300)
  }
}
// 读取历史和专家目录，仅向仍在使用的页面写回结果。
onMounted(async () => {
  if (initialSubmission) emit('initial-submit-consumed')
  const revision = savedDraft.revision()
  await history()
  const permissionReady = await waitForPermissionRead(props.conversation.id).then(() => true, () => false)
  if (!alive) return
  if (permissionReady) {
    const content = draft.value.trim(), attachmentIds = attachments.value.map(file => file.id)
    try {
      const source = externalSource.value
      const pending = existingTaskRequest(storageKey, taskSignature(content, attachmentIds, source))
      if (pending && messages.value.some(item => item.client_request_id === pending)) confirmSubmission(pending, revision, source)
      if (initialSubmission && !total.value && !historyError.value && revision === savedDraft.revision()
          && initialSubmission.text === content && initialSubmission.attachmentIds.length === attachmentIds.length
          && initialSubmission.attachmentIds.every((id, i) => id === attachmentIds[i])) void run()
    } catch { /* 权限控件仍待确认时，保留草稿供用户读取权限后提交。 */ }
  }
  initialSubmission = undefined
  try {
    const result = await agentCatalog()
    if (!alive) return
    // 按会话绑定的专家键匹配定义。
    agent.value = result.items.find(item => item.key === props.conversation.agent_key) || null
    const example = Number(route.query.example)
    if (!messages.value.length && !draft.value && route.query.example !== undefined && Number.isInteger(example) && examples.value[example]) draft.value = examples.value[example]
  } catch { /* 已绑定会话可以继续使用当前专家选项。 */ }
})
// 废弃在途历史与模型选择请求，并取消延迟刷新。
onUnmounted(() => { alive = false; loadEpoch++; modelEpoch++; if (refreshTimer) clearTimeout(refreshTimer) })
</script>

<template>
  <section class="agent-chat imported-expert-chat" aria-label="专家会话" :inert="previewOpen && previewModal"
    :class="{ 'chat-start': !loading && !messages.length, 'preview-split': previewOpen && !previewModal }">
    <Teleport defer to="#conversation-header-slot">
      <header class="agent-chat-header">
        <div>
          <span class="agent-chat-kicker"><Bot :size="15" />{{ displayName }}<small v-if="pinned"> · v{{ pinned.release_no }}</small></span>
          <h1>{{ chats.items.find(item => item.id === conversation.id)?.title || conversation.title }}</h1>
        </div>
        <div class="row-actions">
          <button v-if="previewDocuments.length || previewAvailable.length" type="button" class="icon-button" aria-label="打开文档预览" title="打开文档预览" @click="previewOpen = true"><PanelRightOpen :size="17" /></button>
          <NButton text @click="router.push('/agents')"><ArrowLeft :size="15" />专家目录</NButton>
        </div>
      </header>
    </Teleport>
    <div ref="messageList" class="agent-chat-messages imported-expert-messages" :aria-busy="loading" @scroll="trackScroll">
      <p v-if="pinned?.revoked" role="status">{{ options.blocked_reason || '此专家版本已撤回' }}</p>
      <NButton v-if="pinned && options.current_release_id && pinned.release_id !== options.current_release_id" text :disabled="busy" @click="changeAgent(conversation.agent_key, options.current_release_id)">使用当前发布版</NButton>
      <p v-if="loading" class="agent-chat-loading">正在恢复专家会话…</p>
      <NButton v-if="messages.length < total" text :loading="olderLoading" @click="history(true)">加载更早对话</NButton>
      <div v-if="!loading && !messages.length && !fallbackRun" class="agent-chat-welcome"><span class="agent-avatar"><Bot :size="36" /></span><h2>{{ displayName }}</h2><p>{{ agent?.description || '描述目标与已有材料，专家会根据角色指令选择步骤和可用能力。' }}</p><small>运行记录和结果保存在本会话，离开页面后任务继续。</small></div>
      <ConversationMessage v-for="item in messages" :key="item.id" local-export-only :conversation-id="conversation.id" :message="item" :busy="busy" :can-regenerate="false" :task-title="item.run?.mode?.name || displayName" :active-file-id="previewOpen ? previewKey : undefined" @task-changed="taskChanged" @preview-file="previewFile" @remember="remember" @feedback-change="updateFeedback" @rendered="scroll" />
      <div v-if="fallbackRun" class="imported-run-recovery" aria-label="已提交的专家任务"><TaskRunCard :run-id="fallbackRun.id" :title="displayName" :active-file-id="previewOpen ? previewKey : undefined" @changed="taskChanged" @preview="previewFile" /><MarkdownReply v-if="fallbackRun.state.final" :content="fallbackRun.state.final" /></div>
      <div ref="latest" />
    </div>
    <div v-if="!loading && !messages.length && !fallbackRun && examples.length" class="agent-chat-suggestions" aria-label="专家示例"><button v-for="example in examples" :key="example" class="agent-chat-example" :disabled="busy" @click="draft = [draft, example].filter(Boolean).join('\n\n')">{{ example }}</button></div>
    <p v-if="error || historyError" class="agent-error" role="alert">{{ error || historyError }} <NButton text @click="error = ''; historyError = ''; history(false, true); refreshModels()">刷新</NButton></p>
    <p v-if="attachments.length" class="imported-attachment-notice" role="status">已添加 {{ attachments.length }} 个附件。运行后将读取文档正文；长文按需分段处理。</p>
    <ConversationComposer :connection-picker="!!pinned" v-model:source="externalSource" :allow-draft-while-busy="!loading && !launching" :conversation-id="conversation.id" v-model:draft="draft" v-model:attachments="attachments" :scope-key="conversation.id" :agent="{ name: displayName, key: conversation.agent_key || undefined }" agent-files attachment-submit-label="交给该专家分析" agent-settings-label="专家能力" :model-id="modelId" :models="models" :busy="busy" :generating="!!active" :stopping="stopping" :model-saving="modelSaving" :options-loading="optionsLoading" :options-error="optionsError" :unavailable-model="unavailable" hint="支持PDF、Word、表格、幻灯片、文本及图片附件；公开联网等操作按当前权限与组织策略确认。" @upload-state="uploading = $event" @model-change="changeModel" @refresh-models="refreshModels" @agent-change="changeAgent" @agent-remove="changeAgent(null)" @agent-settings="infoOpen = true" @save="run" @stop="stop" />
    <NModal v-model:show="infoOpen" preset="card" title="专家能力与材料" :style="{ width: '600px', maxWidth: 'calc(100vw - 28px)' }"><div class="imported-expert-info"><p>{{ agent?.description || '按导入的角色和技能规程处理当前目标。' }}</p><p>专家使用本系统原生执行器。包内脚本、Shell 命令、MCP 和常驻团队邮箱不会因为导入而自动执行；团队角色采用有界任务委派。</p><p>可直接上传或选择本人文件作为附件，支持PDF、DOCX、XLSX、PPTX、文本、CSV及常见图片；长文分段读取，解析失败会明确提示。单个文件最多20 MiB，每次最多10个。</p><NButton @click="infoOpen = false; router.push('/files')"><FolderOpen :size="16" />打开文件空间</NButton></div></NModal>
  </section>
  <DocumentPreviewPanel v-if="previewOpen" :documents="previewDocuments" :available-documents="previewAvailable"
    :active-key="previewKey" :expanded="previewExpanded" @select="previewKey = $event" @add="addDocument"
    @close-tab="closeDocument" @close="previewOpen = false; previewExpanded = false"
    @expand="previewExpanded = $event" @modal="previewModal = $event" />
</template>

<style scoped>
.imported-expert-messages .message-item{max-width:960px;margin-left:auto;margin-right:auto}.imported-expert-chat .agent-chat-welcome p{max-width:630px;margin-left:auto;margin-right:auto}.imported-expert-chat .agent-chat-welcome small{color:var(--text-muted);font-size:12px}.imported-attachment-notice{max-width:920px;margin:0 auto 10px;padding:9px 14px;color:var(--text-secondary);background:var(--surface-sunken);border-radius:8px;font-size:12px;line-height:1.8}.imported-expert-info{display:grid;gap:12px;line-height:1.85;color:var(--text-secondary)}.imported-expert-info p{margin:0}.imported-expert-info .n-button{justify-self:start}
.imported-run-recovery{max-width:960px;margin:0 auto}
/* 分栏时让专家选择和执行权限保持同排，空间不足时整组换行。 */
.preview-split :deep(.chat-composer-toolbar .composer-tools) {
  flex-basis: auto;
  flex-wrap: nowrap;
}
.preview-split :deep(.composer-context-anchor) { flex-shrink: 0; }
.preview-split :deep(.chat-composer-toolbar .composer-agent-context) { flex-shrink: 1; min-width: 0; }
@container composer (min-width: 621px) {
  .preview-split :deep(.composer-model-anchor) {
    max-width: min(258px, 20cqi);
  }
}
@media(max-width:600px){.imported-expert-messages{padding:15px 12px}.imported-attachment-notice{margin:0 12px 8px}.imported-expert-chat .agent-chat-welcome{padding:28px 12px}.imported-expert-chat .agent-chat-suggestions{padding:0 12px}}
</style>

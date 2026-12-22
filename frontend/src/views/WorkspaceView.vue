<!-- 协调工作台会话的消息历史、草稿、附件和模型选择，处理问答、规划与专家会话。 -->
<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, provide, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { NButton, NSpin, useMessage } from 'naive-ui'
import { FolderOpen, FileText, Pencil, Archive, ArrowUpRight, ArrowDown, ListChecks, PanelRightOpen } from 'lucide-vue-next'
import WorkspaceFolderButton from '../components/WorkspaceFolderButton.vue'
import ConversationComposer from '../components/ConversationComposer.vue'
import SkillArguments from '../components/SkillArguments.vue'
import CsvTaskSource from '../components/CsvTaskSource.vue'
import CsvAttachmentShortcut from '../components/CsvAttachmentShortcut.vue'
import { documentFormats, exportableReply } from '../lib/toolShortcuts'
import CodeDeliveryChecks from '../components/CodeDeliveryChecks.vue'
import { codeDeliveryChecks } from '../lib/codeTasks'
import TurnCapabilityPicker from '../components/TurnCapabilityPicker.vue'
import { codeInputError, initialCapabilityText, sameSkill, skillChoice, skillUnavailableReason, type TurnSelection, type CapabilityChoice } from '../api/turnCapabilities'
import ConversationWelcome from '../components/ConversationWelcome.vue'
import HomeExpertChoices from '../components/HomeExpertChoices.vue'
import ConversationMessage from '../components/ConversationMessage.vue'
import EvidenceHandoff from '../components/EvidenceHandoff.vue'
import TaskRunCard from '../components/TaskRunCard.vue'
import MarkdownReply from '../components/MarkdownReply.vue'
import ConversationMemoryPanel from '../components/ConversationMemoryPanel.vue'
import AgentConversationView from './agents/AgentConversationView.vue'
import DocumentPreviewPanel from '../components/DocumentPreviewPanel.vue'
import { useDocumentPreview } from '../composables/useDocumentPreview'
import { useConversationActions } from '../composables/useConversationActions'
import { startTask, cancelTask, getTask, type TaskRun } from '../api/tasks'
import { useMemoryDraft } from '../stores/memory'
import { api, ApiError, currentAuthGeneration, type Page } from '../api/client'
import { loadPermission, permissionFields, waitForPermissionRead } from '../api/executionPermissions'
import { streamConversation, type Attachment, type ChatMessage, type ChatMode, type ChatModel, type ChatSkill, type ComposerOptions, type MessageFeedback, type SkillValue } from '../api/conversation'
import { useAuth } from '../stores/auth'
import type { KnowledgeBase } from '../api/rag'
import { useConversations, type Conversation } from '../stores/conversations'
import { useConversationActivity } from '../stores/conversationActivity'
import { mergeChatStatus } from '../lib/execution'
import { draftKey, draftGeneration, readConversationDraft, writeConversationDraft, pendingRequest, clearPendingRequest, setFirstSubmissionFailed, type ConversationDraft, type DraftExpert, type EntryScene, type InitialExpertSubmission, type SkillArgumentDraft } from '../lib/conversationDrafts'
import { textLength } from '../lib/textLength'
import { rememberReplyWrite, type FeishuInput, type FeishuWrite } from '../lib/conversationDrafts'
import { bindFeishuInput, feishuDraftId, storeFeishuDraft } from '../lib/feishuInput'
import FeishuMark from '../components/FeishuMark.vue'

import type { Workspace, WorkspaceChoice, WorkspaceHost } from '../api/workspaces'

interface ConversationDetail extends Conversation { selected_model: ChatModel | null; selected_skill?: ChatSkill | null; has_messages?: boolean }
const auth = useAuth(), chats = useConversations(), route = useRoute(), router = useRouter(), toast = useMessage()
const actions = useConversationActions()
const activity = useConversationActivity()
const draft = ref(''), messages = ref<ChatMessage[]>([]), sending = ref(false), loading = ref(false), error = ref('')
const temporaryExpertTurn = ref(false)
const externalSource = ref<import('../lib/conversationDrafts').SourceRef>()
const feishuWrite = ref<FeishuWrite>()
const feishuInput = ref<FeishuInput>()
const connectorDraft = computed(() => route.path === '/' ? feishuDraftId(route.query) : '')
const turnChoice = ref<CapabilityChoice>(), pickerOpen = ref(false), pickerFilter = ref<'expert' | 'skill'>()
const codeChoice = computed(() => turnChoice.value?.selection.kind === 'tool' && turnChoice.value.selection.key === 'sandbox_code'
  ? turnChoice.value : undefined)
const csvDeliveryWorkspace = ref<string | null>(null)
const draftExpert = ref<DraftExpert>()
const entryScene = ref<EntryScene>('chat')
const pickerCommand = ref<{ draft: string; remaining: string }>()
function openCapabilities(filter?: 'expert' | 'skill', command?: { draft: string; remaining: string }) {
  pickerCommand.value = command
  pickerFilter.value = filter
  pickerOpen.value = true
}
function closeCapabilities() {
  pickerOpen.value = false
  pickerCommand.value = undefined
  void focusComposer()
}
function showConversationHistory(refresh: boolean | MouseEvent = true) {
  if (!detail.value?.agent_key || temporaryExpertTurn.value) return
  const saved = readConversationDraft(activeDraftKey)
  draft.value = saved.text
  attachments.value = [...saved.attachments]
  externalSource.value = saved.source
  feishuWrite.value = saved.feishuWrite
  temporaryExpertTurn.value = true
  if (refresh) void load(true, true)
}
function chooseCapability(choice: CapabilityChoice) {
  if (choice.reason) { toast.warning(choice.reason); return }
  if (codeChoice.value && !choice.codeMode) { toast.warning('请先移除沙箱编程，再更换本条能力'); return }
  if (choice.codeMode && codeBlockedReason.value) { toast.warning(codeBlockedReason.value); return }
  showConversationHistory()
  entryScene.value = 'chat'
  draftExpert.value = undefined
  if (choice.selection.release_id !== argumentDraft.value?.releaseId) argumentDraft.value = undefined
  // 显式选择要求本条执行，即使这一版碰巧也是会话默认方法。
  turnChoice.value = { ...choice, selection: { ...choice.selection } }
  if (pickerOpen.value && pickerCommand.value?.draft === draft.value) draft.value = pickerCommand.value.remaining
  if (pickerOpen.value) closeCapabilities()
  if (!draft.value.trim()) draft.value = initialCapabilityText(choice)
  if (choice.selection.key.startsWith('export-')) {
    if (exportSources.value.length === 1) selectExportSource(exportSources.value[0].value)
  }
}
const exportSources = computed(() => messages.value.flatMap(m => {
  if (!exportableReply(m)) return []
  const files = taskSnapshots.get(m.id)?.state.artifacts?.filter(f => /\.md$/i.test(f.name)) || []
  return [...files.map(f => ({ value: 'file/' + f.id, label: '稿件 · ' + f.name })),
    { value: 'reply/' + m.id, label: '回复 · ' + m.content.slice(0, 65) }]
}))
function selectExportSource(value: string) {
  if (!turnChoice.value) return
  const [kind, id] = value.split('/')
  turnChoice.value.selection.source_file_id = kind === 'file' ? id : undefined
  turnChoice.value.selection.source_message_id = kind === 'reply' ? id : undefined
}
let activeDraftKey = '', activeDraftGeneration = draftGeneration(), draftRevision = 0
const askFilesEnabled = ref(false)
const handoffMessage = ref(''), handoffEnabled = ref(false), academicHandoffEnabled = ref(false)
const handoffTarget = ref<'plan' | 'academic'>('plan')
// 离开当前路由后清除上次选择的移交消息。
watch(() => route.fullPath, () => { handoffMessage.value = '' })
const attachments = ref<Attachment[]>([]), uploading = ref(false), modelId = ref<string | null>(null)
const readAttachments = ref<boolean>()
watch(() => attachments.value.length, count => { if (!count) readAttachments.value = undefined }, { flush: 'sync' })
const models = ref<ChatModel[]>([]), selectedSnapshot = ref<ChatModel | null>(null), detail = ref<ConversationDetail | null>(null)
const draftWorkspace = ref<WorkspaceChoice>()
const draftFullAccess = ref(false)
const showFilesRequest = ref(0)
const knownEmptyHistory = ref(false)
// 首条消息的保存回执可能早于历史刷新，也可能由专家会话收到。
const submittedConversationId = ref<string>()
const showWorkspaceSelector = computed(() => !route.params.id || (knownEmptyHistory.value && !messages.value.length && !fallbackPlan.value
  && route.params.id !== submittedConversationId.value))
function recordFirstSubmission(conversationId: string, failed: boolean) {
  if (auth.user && auth.can('chat:use')) {
    setFirstSubmissionFailed(auth.user.org.id, auth.user.membership_id, conversationId, failed, activeDraftGeneration)
  }
}
function markSubmitted(conversationId: string) {
  if (route.params.id !== conversationId) return
  submittedConversationId.value = conversationId
  recordFirstSubmission(conversationId, false)
}
function markSubmissionFailed(conversationId: string) {
  if (route.params.id === conversationId && showWorkspaceSelector.value) recordFirstSubmission(conversationId, true)
}
function showSpaceFiles() {
  closePreview()
  showFilesRequest.value++
}
const workspaceChoice = computed<WorkspaceChoice | null>(() => route.params.id
  ? (detail.value?.project_workspace_id ? { id: detail.value.project_workspace_id, name: detail.value.project_workspace_name || '工作空间' } : null)
  : draftWorkspace.value || null)
provide<WorkspaceHost>('project-workspace', {
  selection: workspaceChoice, conversation: computed(() => detail.value),
  showSelector: showWorkspaceSelector,
  showFilesRequest: computed(() => showFilesRequest.value), markSubmitted, markSubmissionFailed,
  selectDraft: choice => { if (!route.params.id) draftWorkspace.value = choice || undefined },
  rebind: async (choice, artifacts) => {
    const current = detail.value
    if (!current || current.id !== route.params.id) throw new Error('会话仍在加载')
    const next = await api<Conversation>('/conversations/' + current.id + '/workspace', {
      method: 'PATCH', body: JSON.stringify({ project_workspace_id: choice?.id ?? null,
        expected_workspace_revision: current.workspace_revision ?? 0, artifact_ids: artifacts }),
    })
    if (detail.value?.id === current.id) Object.assign(detail.value, next)
    void chats.load().catch(() => {})
  },
})
const modelSaving = ref(false), optionsLoading = ref(false), optionsError = ref('')
const skills = ref<ChatSkill[]>([]), selectedSkill = ref<ChatSkill | null>(null), skillSaving = ref(false)
const argumentDraft = ref<SkillArgumentDraft>()
const turnSkill = computed(() => turnChoice.value?.selection.kind === 'skill' && !turnChoice.value.selection.parent_id
  ? turnChoice.value : undefined)
const workflow = computed(() => {
  const choice = turnChoice.value
  const releaseId = choice ? choice.selection.release_id : selectedSkill.value?.release_id
  const id = choice ? choice.selection.definition_id : selectedSkill.value?.id
  // 旧草稿也使用最新的输入方式，但只匹配原来选定的发布版本。
  const published = releaseId ? skills.value.find(item => item.id === id && item.release_id === releaseId) : undefined
  const runtime = published?.runtime ?? (choice ? choice.runtime : selectedSkill.value?.runtime)
  return runtime?.mode === 'tool_guided' && releaseId ? { runtime, releaseId } : undefined
})
const skillArguments = computed(() => argumentDraft.value && argumentDraft.value.releaseId === workflow.value?.releaseId
  ? argumentDraft.value.values : {})
const searchArgument = computed(() => workflow.value?.runtime.message_argument)
const customQuery = computed(() => !!searchArgument.value && !!skillArguments.value[searchArgument.value])
const searchPermission = computed(() => searchArgument.value
  ? workflow.value?.runtime.input_schema.properties?.external_search : undefined)
const searchHint = computed(() => {
  if (!searchPermission.value) return undefined
  if (attachments.value.length && workflow.value?.runtime.max_attachments === 0) return '此技能不接收附件，请先移除附件。'
  if (skillArguments.value.external_search !== true) return '勾选「联网检索」后才会申请查询公开资料。'
  return customQuery.value ? '本条将用自定义检索词申请联网查询。' : '本条消息将作为公开检索词，请勿输入敏感信息。'
})
function setSkillArgument(key: string, value: SkillValue | undefined) {
  if (!workflow.value) return
  const values = { ...skillArguments.value }
  if (value === undefined) delete values[key]
  else values[key] = value
  argumentDraft.value = { releaseId: workflow.value.releaseId, values }
}
const chatMode = ref<ChatMode>('ask'), modeSaving = ref(false)
const canPinSkill = computed(() => !!turnSkill.value?.selection.definition_id && !detail.value?.agent_key
  && (!workflow.value || chatMode.value === 'plan')
  && (!selectedSkill.value || !sameSkill(turnSkill.value.selection, selectedSkill.value)))
const knowledgeBases = ref<KnowledgeBase[]>([]), knowledgeIds = ref<string[]>([]), knowledgeSaving = ref(false)
const codeBlockedReason = computed(() => {
  if (!['execution:sandbox_code', 'files:read', 'files:write', 'agents:use'].every(key => auth.can(key))) return '当前角色没有沙箱编程权限'
  if (route.params.id && detail.value?.id !== route.params.id) return '请等待会话加载完成'
  if (workspaceChoice.value?.id || detail.value?.agent_key || expertSceneActive.value) return '仅支持普通个人会话'
  if (knowledgeIds.value.length || selectedSkill.value || detail.value?.skill_id) return '请先移除知识库或会话默认技能'
  return ''
})
let knowledgeRevision = 0
/** 每次编辑时同步保存，以免路由切换先于草稿持久化。 */
// 递增草稿修订，具备聊天权限时保存当前范围的文本与附件。
watch([draft, attachments, externalSource, feishuWrite, feishuInput, turnChoice, readAttachments, draftWorkspace, draftExpert, entryScene, argumentDraft], () => {
  draftRevision++
  if (auth.can('chat:use')) writeConversationDraft(activeDraftKey, { source: externalSource.value, feishuWrite: feishuWrite.value, feishuInput: feishuInput.value, text: draft.value, attachments: attachments.value, capability: turnChoice.value, defaultSkill: route.params.id ? undefined : selectedSkill.value || undefined, skillArguments: argumentDraft.value, readAttachments: readAttachments.value, workspace: route.params.id ? undefined : draftWorkspace.value, expert: draftExpert.value, entryScene: entryScene.value }, activeDraftGeneration)
}, { deep: true, flush: 'sync' })
// 使用创建回执接管草稿和会话归属，详情暂时不可读时仍可恢复选中的空间。
function handoffDraft(created: Conversation, initialExpertSubmission?: InitialExpertSubmission) {
  pendingConversationDraft.value = { conversationId: created.id, created, source: externalSource.value, feishuWrite: feishuWrite.value, text: draft.value, attachments: [...attachments.value], capability: turnChoice.value, skillArguments: argumentDraft.value, readAttachments: readAttachments.value, initialExpertSubmission }
  const targetKey = draftKey(auth.user?.org.id || '', auth.user?.membership_id || '', created.id)
  writeConversationDraft(targetKey, pendingConversationDraft.value, activeDraftGeneration)
  writeConversationDraft(activeDraftKey, { text: '', attachments: [] }, activeDraftGeneration)
  activeDraftKey = ''
}

const agentLaunching = ref(false), pendingConversationDraft = ref<(ConversationDraft & { conversationId: string; created?: Conversation; initialExpertSubmission?: InitialExpertSubmission }) | null>(null)
function consumeInitialExpertSubmission() {
  const pending = pendingConversationDraft.value
  if (pending && pending.conversationId === route.params.id) pending.initialExpertSubmission = undefined
}
let agentLaunchEpoch = 0
const generating = ref(false), runId = ref<string | null>(null), elapsedMs = ref(0)
const stopping = ref(false)
const submittedPlan = ref<TaskRun | null>(null)
const pendingPlans = new Map<string, string>()
const taskSnapshots = new Map<string, TaskRun>()
let refreshPending = false
/** 创建回执先留在本地，消息列表暂时不可读时仍可查看和停止任务。 */
const fallbackPlan = computed(() => submittedPlan.value?.conversation_id === route.params.id
  && !messages.value.some(/* 检查已提交计划是否已出现在服务端消息列表中。 */ item => item.role === 'assistant' && item.id === submittedPlan.value?.id && item.run?.task_run_id === submittedPlan.value?.id) ? submittedPlan.value : null)
// 仅为仍处于活动状态的计划保留回退显示。
const activeFallbackPlan = computed(() => fallbackPlan.value && !['completed', 'failed', 'cancelled'].includes(fallbackPlan.value.status) ? fallbackPlan.value : null)
let runController: AbortController | undefined, generationEpoch = 0
let elapsedTimer: ReturnType<typeof setInterval> | undefined, pollTimer: ReturnType<typeof setTimeout> | undefined
let scrollFrame = 0, followOutput = true
let viewportWidth = 0, viewportHeight = 0
/** runningMessage: 从最近消息查找仍生成中的普通回答，Agent 运行由独立流程负责。 */
const runningMessage = computed(() => [...messages.value].reverse().find(/** 只识别仍生成的普通回答，排除由专家持久运行管理的消息。 */ item => item.status === 'streaming' && !item.run?.agent_key))
/** busy: 合并提交、选择保存、专家切换及已有回答状态，防止并发编辑与生成。 */
const busy = computed(() => loading.value || sending.value || skillSaving.value || knowledgeSaving.value || modeSaving.value || agentLaunching.value || !!runningMessage.value || !!activeFallbackPlan.value)
/** lastUser: 定位最近问题，限定重新生成只能作用于当前最后一轮。 */
const lastUser = computed(() => [...messages.value].reverse().find(/** 按消息角色和问题关联定位当前轮次，重新生成不混用其他问题的回答。 */ item => item.role === 'user'))
/** lastAssistant: 定位最近问题对应的最新回答，用于重生成按钮及版本展示。 */
const lastAssistant = computed(() => [...messages.value].reverse().find(/** 按消息角色和问题关联定位当前轮次，重新生成不混用其他问题的回答。 */ item => item.role === 'assistant' && item.reply_to_id === lastUser.value?.id))
let modelTouched = false, optionsEpoch = 0
const messagePage = ref(1), total = ref(0)
const listEl = ref<HTMLElement>()
const viewportEl = ref<HTMLElement>(), composer = ref<InstanceType<typeof ConversationComposer>>()
const showLatest = ref(false)
const previewExpanded = ref(false), previewModal = ref(false)
const { documents: previewDocuments, availableDocuments: previewAvailable, activeKey: previewKey, opened: previewOpen, acceptRun: acceptPreviewRun, previewFile, addDocument, closeDocument } =
  useDocumentPreview(computed(/* 向文稿预览提供当前会话标识以隔离标签与产物。 */ () => String(route.params.id || '')), messages)
/** 关闭只改变展示状态；后续同一终态轮询不会重新打开。 */
function closePreview() { previewOpen.value = false; previewExpanded.value = false; previewModal.value = false }
// 监听路由中的会话标识。
watch(() => route.params.id, closePreview)
/** active: 优先采用会话详情，历史列表只作标题等加载间隙的回退。 */
const active = computed(() => detail.value || chats.items.find(/** 按稳定标识匹配或排除当前目标，避免标题重名造成错选。 */ c => c.id === route.params.id))
watch(() => chats.lastRename, change => {
  if (change && detail.value?.id === change.id) detail.value.title = change.title
})
/** empty: 仅在没有会话或已确认无消息且无错误时显示欢迎内容。 */
const empty = computed(() => !route.params.id || (!messages.value.length && !fallbackPlan.value && !loading.value && !error.value))
const canStageExpert = computed(() => auth.can('chat:use') && auth.can('agents:use') && empty.value
  && (!route.params.id || (showWorkspaceSelector.value && detail.value?.id === route.params.id && !detail.value?.agent_key)))
const expertSceneActive = computed(() => canStageExpert.value && entryScene.value === 'expert')
const entrySceneDisabled = computed(() => busy.value || uploading.value || modelSaving.value)
function changeEntryScene(scene: EntryScene) {
  if (!canStageExpert.value || entrySceneDisabled.value) return
  if (feishuInput.value && scene === 'expert') { toast.warning('请先移除飞书，再切换专家'); return }
  if (codeChoice.value && scene === 'expert') { toast.warning('请先移除沙箱编程，再切换专家'); return }
  entryScene.value = scene
}
function stageExpert(key: string, releaseId: string | undefined, name: string) {
  if (!expertSceneActive.value || entrySceneDisabled.value) return
  draftExpert.value = { key, name, releaseId }
  turnChoice.value = undefined
  argumentDraft.value = undefined
  temporaryExpertTurn.value = false
}
function useExpertExample(text: string) {
  if (!expertSceneActive.value || entrySceneDisabled.value) return
  if (!draft.value.trim()) draft.value = text
  void focusComposer()
}
watch(viewportEl, /** 监听源替换时释放上一视口观察器，防止旧 DOM 的尺寸事件残留。 */ (element, _, cleanup) => {
  if (!element) return
  viewportWidth = element.clientWidth; viewportHeight = element.clientHeight
  const observer = new ResizeObserver(/** 尺寸变化时更新实际视口或输入宽度，仅在需要时重排并尊重用户的滚动跟随选择。 */ () => {
    viewportWidth = element.clientWidth; viewportHeight = element.clientHeight
    if (followOutput) jumpToLatest()
  })
  observer.observe(element)
  cleanup(/** 响应式监听替换或卸载时断开旧观察器，避免持续监听失效节点。 */ () => observer.disconnect())
}, { flush: 'post' })
/** composerModels: 保留已选但失效模型的展示快照，让用户明确更换而非静默替代。 */
const composerModels = computed(() => {
  if (modelId.value && !models.value.some(/** 按稳定标识匹配或排除当前目标，避免标题重名造成错选。 */ model => model.id === modelId.value) && selectedSnapshot.value) {
    return [...models.value, { ...selectedSnapshot.value, is_available: false }]
  }
  return models.value
})
/** unavailableModel: 选项加载成功后才判断模型失效，避免网络失败被误报为配置停用。 */
const unavailableModel = computed(() => !optionsLoading.value && !optionsError.value && !!modelId.value && !models.value.some(/** 按稳定标识匹配或排除当前目标，避免标题重名造成错选。 */ model => model.id === modelId.value))
/** prompts: 按账号权限提供实际可进入的建议入口，填入草稿不等于自动发送。 */
const prompts = computed(() => [
  { icon: FileText, title: '整理资料', text: '梳理项目资料的重点与待办', draft: '请帮我梳理海工项目资料中的重点，并列出下一步待办事项。', show: auth.can('chat:use') },
  { icon: ListChecks, title: '工作计划', text: '把工作目标拆解成可执行步骤', draft: '请帮我制定一份海工项目工作计划，按阶段列出目标、任务和需要确认的事项。', show: auth.can('chat:use') },
  { icon: FolderOpen, title: '文件空间', text: '查找和管理已有项目文件', path: '/files', show: auth.can('files:read') },
  { icon: FileText, title: '查看操作日志', text: '了解团队的实际操作记录', path: '/logs', show: !auth.can('chat:use') && auth.can('logs:read') },
  { icon: FileText, title: '了解使用情况', text: '查看团队用量与接口请求趋势', path: '/stats', show: !auth.can('chat:use') && auth.can('stats:read') },
].filter(/** 仅保留满足当前账号展示条件的导航或建议项。 */ p => p.show))
/** 等待输入区完成 DOM 更新后聚焦文本框，支持欢迎页快捷入口。 */
async function focusComposer() { await nextTick(); composer.value?.focus() }
/** 把建议填入草稿或导航到对应模块，填入草稿本身不自动发送。 */
function choosePrompt(prompt: typeof prompts.value[number]) {
  if (prompt.path) { void router.push(prompt.path); return }
  draft.value = [draft.value, prompt.draft].filter(Boolean).join('\n\n')
  void focusComposer()
}
let loadId = 0
/** 取得当前授权模型和技能，以请求代次拒绝过期响应；默认模型仅用于尚未手动选择的新会话。 */
async function loadOptions() {
  if (!auth.can('chat:use')) return
  const epoch = ++optionsEpoch
  optionsLoading.value = true; optionsError.value = ''
  try {
    const data = await api<ComposerOptions>('/conversations/options')
    if (epoch !== optionsEpoch) return
    askFilesEnabled.value = data.ask_file_qa === true
    academicHandoffEnabled.value = data.knowledge_academic_handoff === true
    handoffEnabled.value = data.knowledge_plan_handoff === true
    models.value = data.models
    skills.value = data.skills || []
    knowledgeBases.value = data.knowledge.items || []
    if (!route.params.id && !modelTouched) modelId.value = data.models.find(/** 选择服务端标记的默认模型，仅在外层允许默认选择时采用。 */ model => model.is_default)?.id || null
  } catch (e) { if (epoch === optionsEpoch) optionsError.value = (e as Error).message }
  finally { if (epoch === optionsEpoch) optionsLoading.value = false }
}
// 仅在当前草稿和附件为空时复用旧规划消息的内容，避免覆盖未提交输入。
async function reusePlanFiles(message: ChatMessage) {
  if (busy.value || draft.value || attachments.value.length) { toast.warning('请先保存或清空当前草稿'); return }
  // 从旧任务重新拟定时保留代码模式。原授权不随草稿迁移，也不把附件静默切换到普通问答。
  const taskId = message.run?.task_run_id
  if (taskId) {
    const epoch = generationEpoch, revision = draftRevision
    let prior: TaskRun
    try { prior = taskSnapshots.get(taskId) || await getTask(taskId) }
    catch { if (epoch === generationEpoch) toast.warning('无法核对原任务的执行方式，请刷新后再试'); return }
    if (epoch !== generationEpoch || revision !== draftRevision || busy.value || prior.conversation_id !== route.params.id) return
    if (prior.code) {
      if (prior.code.unknown || prior.sandbox_reconcile) { toast.warning('请先核查原沙箱任务的执行结果'); return }
      if (codeBlockedReason.value) { toast.warning(codeBlockedReason.value); return }
      if (turnChoice.value && !codeChoice.value) { toast.warning('请先移除本条已选能力'); return }
      if (message.attachments.some(file => file.status !== 'ready')) { toast.warning('原任务附件未全部就绪，请重新选择'); return }
      const delivery = codeDeliveryChecks(prior.code.checks ?? prior.state.pending?.arguments?.checks, true)
      if (delivery.error) { toast.warning('无法核对原任务的交付要求，请重新选择'); return }
      chooseCapability({ label: '沙箱编程', selection: { kind: 'tool', key: 'sandbox_code' }, codeMode: prior.code.mode, codeChecks: delivery.checks })
    }
  }
  draft.value = message.content
  // 仅保留服务端已标为就绪的文件。
  attachments.value = message.attachments.filter(file => file.status === 'ready')
  if (attachments.value.length && !codeChoice.value) readAttachments.value = true
  void focusComposer()
}
// 先复核原任务是否仍可访问，避免其他标签页已继续执行或用户已经换号。
async function redraftFeishu(previous: TaskRun) {
  const user = auth.user, scope = generationEpoch, epoch = draftGeneration()
  if (!user || busy.value || previous.conversation_id !== route.params.id) return
  const current = () => user === auth.user && scope === generationEpoch && epoch === draftGeneration()
  try {
    const run = await getTask(previous.id)
    if (!current() || busy.value) return
    const input = run.feishu_redraft
    if (!input || run.status !== 'failed' || run.id !== previous.id || run.conversation_id !== route.params.id
        || run.revision !== previous.revision || run.actions.length || run.rounds
        || input.binding_id !== previous.feishu_redraft?.binding_id || input.skill !== previous.feishu_redraft.skill) {
      toast.warning('任务或飞书连接已变化，请刷新后核对执行记录。'); return
    }
    const message = messages.value.find(m => m.role === 'user' && m.run?.task_run_id === run.id)
    if (!message?.content.trim()) { toast.warning('请先加载原任务的提问。'); return }
    const workspace = workspaceChoice.value ?? undefined
    if (input.workspace_id !== (workspace?.id ?? null) || detail.value?.project_workspace_archived) {
      toast.warning('原任务的工作空间已变化，请核对后新建任务。'); return
    }
    const id = storeFeishuDraft(user.org.id, user.membership_id, {
      text: message.content, feishuInput: { binding_id: input.binding_id, skill: input.skill,
        model_id: input.model_changed ? input.model_id : null },
    }, workspace, epoch)
    if (id) await router.push({ path: '/', query: { draft: id } })
  } catch (e) { if (current()) toast.warning((e as Error).message) }
}
provide('redraft-feishu', redraftFeishu)

// 将服务端任务快照合并到对应会话消息，处理完成与重试后的历史刷新。
function applyTaskSnapshot(message: ChatMessage, value: TaskRun) {
  if (message.role !== 'assistant' || message.id !== value.id || message.run?.task_run_id !== value.id) return
  message.status = ({ completed: 'complete', failed: 'failed', cancelled: 'cancelled' } as const)[value.status as 'completed' | 'failed' | 'cancelled'] || 'streaming'
  message.run = { ...message.run, error_code: value.last_error_code || undefined, error_message: value.last_error_message || undefined }
  if (value.status === 'completed' && value.state.final) message.content = value.state.final
}
/** 任务卡是持久运行的状态来源；历史首次快照只同步展示，状态变化才核对消息。 */
function taskChanged(value: TaskRun) {
  if (value.conversation_id !== route.params.id) return
  const previous = taskSnapshots.get(value.id)
  if (previous && (previous.revision > value.revision || previous.event_sequence > value.event_sequence)) return
  taskSnapshots.set(value.id, value)
  if (submittedPlan.value?.id === value.id) submittedPlan.value = value
  // 查找与运行标识对应的任务消息。
  const message = messages.value.find(item => item.id === value.id && item.run?.task_run_id === value.id)
  const before = message?.status
  if (message) applyTaskSnapshot(message, value)
  acceptPreviewRun(value)
  if ((previous && previous.status !== value.status) || (message && before !== message.status)) {
    void activity.refresh()
    if (pollTimer) clearTimeout(pollTimer)
    const operation = generationEpoch
    // 延迟补查前核对生成代次和会话，避免刷新新页面。
    pollTimer = setTimeout(() => { if (operation === generationEpoch && route.params.id === value.conversation_id) void load(true, true) }, 300)
  }
  scrollAnswer()
}
/** 页偏移可能因新消息而重叠，以稳定 ID 合并并保留用户已经加载的历史。 */
function mergeMessages(first: ChatMessage[], second: ChatMessage[]) {
  // 用户问题与任务回复的创建时间可只差 1 微秒；保留 Date.parse 截去的精度。
  const submillisecond = (timestamp: string) => Number((timestamp.match(/\.(\d+)/)?.[1] || '').padEnd(9, '0').slice(3, 9))
  // 按消息标识合并新旧结果。
  return [...new Map([...first, ...second].map(item => [item.id, item])).values()]
    .sort(/* 按创建时间排序，毫秒相同时继续比较更细的时间精度。 */ (a, b) => Date.parse(a.created_at) - Date.parse(b.created_at)
      || submillisecond(a.created_at) - submillisecond(b.created_at) || a.id.localeCompare(b.id))
}
/** 分页或静默恢复本人消息及会话选择，运行中刷新采用轮询核对真实终态。 */
async function load(reset = true, quiet = false) {
  if (quiet && loading.value) { refreshPending = true; return }
  const epoch = ++loadId, id = route.params.id, knowledgeSnapshot = knowledgeRevision
  error.value = ''
  if (!id) { messages.value = []; total.value = 0; loading.value = false; return }
  if (!quiet) loading.value = true
  try {
    const page = reset ? 1 : messagePage.value + 1
    const [history, conversation] = await Promise.allSettled([
      api<Page<ChatMessage>>(`/conversations/${id}/messages?page=${page}`),
      reset ? api<ConversationDetail>(`/conversations/${id}`) : Promise.resolve(null),
    ])
    if (epoch !== loadId || route.params.id !== id) return
    const current = conversation.status === 'fulfilled' ? conversation.value : null
    if (current) {
      detail.value = current; modelId.value = current.model_config_id; selectedSnapshot.value = current.selected_model
      if (!current.agent_key) activity.confirmView(String(id))
      selectedSkill.value = current.selected_skill || null; chatMode.value = current.chat_mode || 'ask'
      if (knowledgeSnapshot === knowledgeRevision && !knowledgeSaving.value) knowledgeIds.value = current.knowledge_base_ids || []
      else current.knowledge_base_ids = [...knowledgeIds.value]
      if (current.has_messages !== undefined) knownEmptyHistory.value = !current.has_messages
    }
    if (history.status === 'fulfilled') {
      const data = history.value
      if (!reset || !quiet) messagePage.value = page
      if (reset) knownEmptyHistory.value = current?.has_messages !== true && data.total === 0
      total.value = data.total
      messages.value = !reset ? mergeMessages(data.items, messages.value)
        : quiet ? mergeMessages(messages.value, data.items) : data.items
      for (const message of messages.value) {
        const snapshot = message.run?.task_run_id && taskSnapshots.get(message.run.task_run_id)
        if (snapshot) applyTaskSnapshot(message, snapshot)
      }
    }
    if (current?.has_messages || messages.value.length) recordFirstSubmission(String(id), false)
    if (history.status === 'rejected') throw history.reason
    if (conversation.status === 'rejected') throw conversation.reason
    if (reset && !quiet) { followOutput = true; await nextTick(); scrollAnswer() }
  } catch (e) { if (epoch === loadId) error.value = (e as Error).message }
  finally {
    if (epoch === loadId) {
      loading.value = false
      if (refreshPending) {
        refreshPending = false
        void load(true, true)
      } else if (reset && runningMessage.value && !runningMessage.value.run?.task_run_id && !generating.value) {
        if (pollTimer) clearTimeout(pollTimer)
        pollTimer = setTimeout(/** 只为仍停留的目标会话静默核对运行终态，不把轮询描述为原流重连。 */ () => { if (route.params.id === id) void load(true, true) }, 1500)
      }
    }
  }
}
watch([() => route.params.id, connectorDraft], () => {
  cancelLocal()
  draftFullAccess.value = false
  submittedPlan.value = null; taskSnapshots.clear(); refreshPending = false; messagePage.value = 1
  agentLaunchEpoch++; agentLaunching.value = false
  if (pendingConversationDraft.value?.conversationId !== route.params.id) pendingConversationDraft.value = null
  showLatest.value = false
  activeDraftKey = ''
  activeDraftGeneration = draftGeneration()
  const key = draftKey(auth.user?.org.id || '', auth.user?.membership_id || '', String(route.params.id || connectorDraft.value))
  const created = pendingConversationDraft.value?.created
  const restored = pendingConversationDraft.value || readConversationDraft(key)
  draftWorkspace.value = route.params.id ? undefined : restored.workspace
  draftExpert.value = restored.expert
  entryScene.value = restored.entryScene ?? (restored.expert ? 'expert' : 'chat')
  draft.value = restored.text
  externalSource.value = restored.source
  feishuWrite.value = restored.feishuWrite
  feishuInput.value = connectorDraft.value ? restored.feishuInput : undefined
  turnChoice.value = restored.capability
  argumentDraft.value = restored.skillArguments
  temporaryExpertTurn.value = !!restored.capability
  pickerOpen.value = false
  pickerCommand.value = undefined
  attachments.value = [...restored.attachments]
  readAttachments.value = restored.readAttachments
  activeDraftKey = key
  writeConversationDraft(key, { ...restored, attachments: attachments.value }, activeDraftGeneration)
  messages.value = []; total.value = 0
  knownEmptyHistory.value = !!created
  detail.value = created ? { ...created, selected_model: null } : null; selectedSnapshot.value = null
  selectedSkill.value = (!route.params.id ? restored.defaultSkill : skills.value.find(skill =>
    skill.id === created?.skill_id && skill.release_id === (created?.skill_release_id ?? undefined))) || null
  skillSaving.value = false
  knowledgeIds.value = created?.knowledge_base_ids || []; knowledgeSaving.value = false
  chatMode.value = created?.chat_mode ?? (!route.params.id && (route.query.mode === 'plan' || restored.source || feishuInput.value || selectedSkill.value?.runtime?.mode === 'tool_guided') ? 'plan' : 'ask'); modeSaving.value = false
  const chosen = feishuInput.value?.model_id
  modelTouched = chosen !== undefined
  modelId.value = route.params.id ? created?.model_config_id ?? null
    : chosen !== undefined ? chosen : models.value.find(model => model.is_default)?.id || null
  void load().then(locateSourceMessage)
  if (feishuInput.value) void focusComposer()
}, { immediate: true })
watch(() => route.hash, () => { if (!loading.value && detail.value?.id === route.params.id) void locateSourceMessage() })
async function locateSourceMessage() {
  const messageId = route.hash?.match(/^#message-([\w-]+)$/)?.[1]
  const path = route.fullPath
  if (!messageId || !detail.value || error.value) return
  if (detail.value.agent_key) showConversationHistory(false)
  followOutput = false
  cancelAnimationFrame(scrollFrame); scrollFrame = 0
  while (!messages.value.some(row => row.id === messageId) && messages.value.length < total.value) {
    const previousPage = messagePage.value
    await load(false)
    if (route.fullPath !== path || error.value || messagePage.value === previousPage) return
  }
  await nextTick()
  if (route.fullPath !== path) return
  const target = document.getElementById('message-' + messageId)
  if (target) { target.focus({preventScroll:true}); target.scrollIntoView({block:'center'}) }
  else toast.info('来源消息当前不可用')
}
function refreshFileAnswers() {
  if (route.params.id && !generating.value && messages.value.some(m => m.run?.file_sources)) void load(true)
}
function selectNewWorkspace(event: Event) {
  // A sidebar action must not reassign an existing conversation or its pending draft.
  if (route.params.id || busy.value || uploading.value || draft.value.trim() || attachments.value.length
      || turnChoice.value || draftExpert.value || argumentDraft.value || externalSource.value) return
  const { id, name } = (event as CustomEvent<Workspace>).detail
  draftWorkspace.value = { id, name }
}
function updateWorkspace(event: Event) {
  const changed = (event as CustomEvent<Workspace>).detail
  if (!changed || workspaceChoice.value?.id !== changed.id) return
  if (detail.value) {
    detail.value.project_workspace_name = changed.name
    detail.value.project_workspace_archived = !!changed.archived_at
  } else if (!route.params.id) {
    draftWorkspace.value = changed.archived_at ? undefined : { id: changed.id, name: changed.name }
  }
}
onMounted(() => {
  window.addEventListener('focus', refreshFileAnswers)
  window.addEventListener('sidebar-workspace-created', selectNewWorkspace)
  window.addEventListener('project-workspaces-changed', updateWorkspace)
  void loadOptions()
})
onUnmounted(() => {
  window.removeEventListener('focus', refreshFileAnswers)
  window.removeEventListener('sidebar-workspace-created', selectNewWorkspace)
  window.removeEventListener('project-workspaces-changed', updateWorkspace)
})
onUnmounted(cancelLocal)
/** 清除等待耗时和恢复轮询，避免切换会话后旧计时器继续工作。 */
function clearRunTimers() { if (elapsedTimer) clearInterval(elapsedTimer); if (pollTimer) clearTimeout(pollTimer) }
/** 离页仅解除本地订阅；后台执行属于会话，显式停止才发送取消请求。 */
function cancelLocal() {
  generationEpoch++; loadId++
  runController?.abort(); runController = undefined
  clearRunTimers(); cancelAnimationFrame(scrollFrame); scrollFrame = 0
  runId.value = null; generating.value = false; sending.value = false; stopping.value = false
}
/** 识别用户主动阅读历史与视口尺寸变化，只有仍跟随时才继续自动滚动。 */
function trackScroll(event: Event) {
  const element = event.target as HTMLElement
  if (element.clientWidth !== viewportWidth || element.clientHeight !== viewportHeight) {
    viewportWidth = element.clientWidth; viewportHeight = element.clientHeight
    if (followOutput) { jumpToLatest(); return }
  }
  followOutput = element.scrollHeight - element.scrollTop - element.clientHeight < 100
  showLatest.value = !followOutput
}
/** 合并同一动画帧的滚动请求，降低流式逐字更新引起的布局开销。 */
function scrollAnswer() {
  if (!followOutput || scrollFrame) return
  scrollFrame = requestAnimationFrame(/** 将本轮文本或滚动更新合并到下一动画帧，完成后清空帧标识以允许后续更新。 */ () => {
    if (viewportEl.value) viewportEl.value.scrollTop = viewportEl.value.scrollHeight
    showLatest.value = false
    scrollFrame = 0
  })
}
/** 显式恢复跟随并滚动到底部，供用户从历史阅读回到当前回答。 */
function jumpToLatest() {
  followOutput = true; showLatest.value = false
  viewportEl.value?.scrollTo({ top: viewportEl.value.scrollHeight, behavior: 'auto' })
}
/** 请求服务端停止当前回答并关闭上游订阅，保留已收到正文。 */
async function stopGeneration() {
  if (stopping.value) return
  const epoch = generationEpoch, id = route.params.id as string
  const autonomous = runningMessage.value?.run?.task_run_id || activeFallbackPlan.value?.id
  const current = runId.value || runningMessage.value?.id || activeFallbackPlan.value?.id
  if (!id || !current) return
  stopping.value = true
  try {
    if (autonomous) {
      const cancelled = await cancelTask(autonomous)
      if (epoch === generationEpoch && route.params.id === id) taskChanged(cancelled)
    }
    else await api(`/conversations/${id}/runs/${current}/cancel`, { method: 'POST' })
    if (epoch !== generationEpoch || route.params.id !== id) return
    if (runController && !autonomous) runController.abort()
    else await load(true, true)
  } catch (e) { if (epoch === generationEpoch) toast.error((e as Error).message) }
  finally { if (epoch === generationEpoch) stopping.value = false }
}
/** 保存当前会话模型选择，失败或路由已变化时不把旧响应覆盖到新会话。 */
async function changeModel(value: string | null) {
  const previous = modelId.value, previousSnapshot = selectedSnapshot.value, id = route.params.id, epoch = loadId
  modelId.value = value; modelTouched = true
  if (feishuInput.value) feishuInput.value.model_id = value
  selectedSnapshot.value = models.value.find(/** 按稳定标识匹配或排除当前目标，避免标题重名造成错选。 */ model => model.id === value) || null
  if (!id) return
  modelSaving.value = true
  try {
    await api(`/conversations/${id}/model`, { method: 'PATCH', body: JSON.stringify({ model_config_id: value }) })
    if (epoch === loadId && detail.value) detail.value.model_config_id = value
  } catch (e) {
    if (epoch === loadId) { modelId.value = previous; selectedSnapshot.value = previousSnapshot }
    toast.error((e as Error).message)
  } finally { modelSaving.value = false }
}
/** 更换/移除只为后续输入创建新会话，保留草稿和未发送附件，不改变原项目或运行。 */
async function changeAgent(key: string | null, text = draft.value, selectedModel = modelId.value, files: Attachment[] = attachments.value, releaseId?: string) {
  if (busy.value || uploading.value || modelSaving.value) return
  if (detail.value && key === detail.value.agent_key && (!releaseId || releaseId === detail.value.expert_release_id)) return
  if (textLength(text) > (key ? 6000 : 20000)) { toast.warning(key ? '专家会话的输入最多 6000 字，请先精简当前草稿。' : '普通问答的输入最多 20000 字，请先精简当前草稿。'); return }
  const source = route.fullPath, generation = generationEpoch, operation = ++agentLaunchEpoch
  // 复制待移交附件，避免后续修改影响原草稿。
  const handoff = { text, attachments: files.map(file => ({ ...file })) }
  const sourceKey = activeDraftKey, space = workspaceChoice.value?.id
  const fullAccess = !route.params.id && draftFullAccess.value
  const org = auth.user?.org.id || '', member = auth.user?.membership_id || '', draftEpoch = activeDraftGeneration
  agentLaunching.value = true
  try {
    const result = key ? await chats.summonExpert({ key, releaseId, scope: sourceKey, modelId: selectedModel, workspaceId: space, fullAccess }) : await (async () => {
      const requestId = pendingRequest(sourceKey, JSON.stringify(['remove-expert', selectedModel, space, fullAccess]), crypto.randomUUID(), 'create')
      return { conversation: await chats.create(selectedModel, undefined, 'ask', [], space, requestId, { agentKey: null, fullAccess }), requestId }
    })()
    const { conversation, requestId } = result
    if (draftEpoch !== draftGeneration()) return
    const targetKey = draftKey(org, member, conversation.id)
    const existing = readConversationDraft(targetKey)
    if (!existing.text && !existing.attachments.length) writeConversationDraft(targetKey, handoff, draftEpoch)
    if (handoff.text || handoff.attachments.length) setFirstSubmissionFailed(org, member, conversation.id, true, draftEpoch)
    if (generation !== generationEpoch || route.fullPath !== source) return
    pendingConversationDraft.value = { conversationId: conversation.id, ...handoff }
    await router.push(`/chat/${conversation.id}`)
    clearPendingRequest(sourceKey, requestId, 'create')
    if (route.params.id === conversation.id) toast.success(key ? '已进入专家会话，草稿和附件已保留' : '已移除专家，草稿和附件已带入普通问答；原会话保留')
  } catch (e) { if (operation === agentLaunchEpoch && generation === generationEpoch) toast.error((e as Error).message) }
  finally { if (operation === agentLaunchEpoch) agentLaunching.value = false }
}
function chooseComposerExpert(key: string, releaseId: string | undefined, name: string) {
  if (codeChoice.value) { toast.warning('请先移除沙箱编程，再切换专家'); return }
  if (expertSceneActive.value) {
    stageExpert(key, releaseId, name)
    return
  }
  void changeAgent(key, undefined, undefined, undefined, releaseId)
}
/** 持久切换 Ask/Plan；忙碌时拒绝更换，只有保存成功才更新本地及历史状态。 */
async function changeMode(value: ChatMode) {
  if (busy.value || loading.value || uploading.value || modelSaving.value || value === chatMode.value) return
  if (value === 'ask' && feishuInput.value) { toast.warning('使用飞书需要规划模式，移除飞书后可切换'); return }
  if (value === 'plan' && knowledgeIds.value.length) { toast.warning('请先移除知识库，再切换规划模式'); return }
  if (value === 'ask' && selectedSkill.value?.runtime?.mode === 'tool_guided') {
    toast.warning('请先取消需要规划执行的会话默认技能')
    return
  }
  const id = route.params.id, epoch = loadId
  if (!id) { chatMode.value = value; return }
  modeSaving.value = true
  try {
    const data = await api<Conversation>(`/conversations/${id}/mode`, { method: 'PATCH', body: JSON.stringify({ chat_mode: value }) })
    if (epoch === loadId) {
      chatMode.value = data.chat_mode
      if (detail.value) detail.value.chat_mode = data.chat_mode
      const stored = chats.items.find(/** 按稳定标识匹配或排除当前目标，避免标题重名造成错选。 */ item => item.id === id)
      if (stored) stored.chat_mode = data.chat_mode
    }
  } catch (e) { if (epoch === loadId) toast.error((e as Error).message) }
  finally { if (epoch === loadId) modeSaving.value = false }
}
/** 统一保存完整数组；拒绝时交给弹层保留草稿，旧会话响应不能写入新会话。 */
async function applyKnowledge(ids: string[]): Promise<void> {
  if (ids.length && codeChoice.value) throw new Error('沙箱编程不读取知识库，请先移除本条能力')
  if (busy.value || uploading.value || modelSaving.value) throw new Error('当前会话忙碌，请稍后应用选择')
  if (!auth.can('chat:use') || !auth.can('rag:read')) throw new Error('当前没有知识库问答权限')
  if (ids.length > 20) throw new Error('最多选择 20 个知识库')
  if (ids.length && (chatMode.value !== 'ask' || detail.value?.agent_key)) throw new Error('知识库用于普通 Ask 对话')
  const selected = [...new Set(ids)], id = route.params.id, epoch = generationEpoch
  knowledgeRevision++
  if (!id) { knowledgeIds.value = selected; return }
  knowledgeSaving.value = true
  try {
    const data = await api<Conversation>(`/conversations/${id}/knowledge`, { method: 'PATCH', body: JSON.stringify({ knowledge_base_ids: selected }) })
    if (epoch !== generationEpoch || route.params.id !== id) throw new DOMException('会话已切换', 'AbortError')
    knowledgeIds.value = data.knowledge_base_ids || []
    if (detail.value) detail.value.knowledge_base_ids = [...knowledgeIds.value]
  } catch (error) {
    if (epoch === generationEpoch && error instanceof ApiError && error.code === 'KNOWLEDGE_NOT_FOUND') await loadOptions()
    throw error
  } finally { if (epoch === generationEpoch) { knowledgeRevision++; knowledgeSaving.value = false } }
}
/** 标签的单项移除沿用相同保存边界；失败时标签不提前消失。 */
async function changeKnowledge(ids: string[]) {
  const epoch = generationEpoch
  try { await applyKnowledge(ids) }
  catch (error) { if (epoch === generationEpoch && (error as Error).name !== 'AbortError') toast.error((error as Error).message) }
}
/** 只移除本条选择，保留用户正文及原会话默认。 */
function removeTurnChoice() {
  turnChoice.value = undefined
  argumentDraft.value = undefined
  void focusComposer()
}
function chooseSkillThisTurn(value: string | null) {
  if (!value) { void changeSkill(null); return }
  const skill = skills.value.find(item => item.id === value)
  if (skill && auth.can('skills:use')) chooseCapability(skillChoice(skill, auth.can('agents:use')))
}
function pinTurnSkill() {
  const picked = turnSkill.value?.selection
  if (!canPinSkill.value || !picked?.definition_id) return
  void changeSkill(picked.definition_id, picked)
}
async function changeSkill(value: string | null, picked?: TurnSelection) {
  if (busy.value) return
  const chosen = value ? skills.value.find(/** 按稳定标识匹配或排除当前目标，避免标题重名造成错选。 */ item => item.id === value) : null
  if (value) {
    const reason = chosen && auth.can('skills:use') ? skillUnavailableReason(chosen, auth.can('agents:use')) : '此技能当前不可用于对话'
    if (reason) { toast.warning(reason); return }
  }
  if (picked && (picked.release_id !== chosen?.release_id || picked.version !== chosen?.version)) {
    toast.warning('技能版本已变化，请重新选择后设置会话默认')
    void loadOptions()
    return
  }
  const id = route.params.id, epoch = loadId
  if (!id) {
    selectedSkill.value = chosen || null
    if (!value) argumentDraft.value = undefined
    writeConversationDraft(activeDraftKey, { ...readConversationDraft(activeDraftKey), defaultSkill: chosen || undefined }, activeDraftGeneration)
    if (picked && turnChoice.value?.selection === picked) turnChoice.value = undefined
    void focusComposer()
    return
  }
  skillSaving.value = true
  try {
    const data = await api<ConversationDetail>(`/conversations/${id}/skill`, { method: 'PATCH', body: JSON.stringify({ skill_id: value, skill_version: chosen?.version, skill_release_id: chosen?.release_id }) })
    if (epoch === loadId) {
      selectedSkill.value = data.selected_skill || null
      if (!value) argumentDraft.value = undefined
      if (detail.value) { detail.value.skill_id = data.skill_id; detail.value.skill_release_id = data.skill_release_id; detail.value.selected_skill = data.selected_skill }
      if (picked && turnChoice.value?.selection === picked) turnChoice.value = undefined
      void focusComposer()
    }
  } catch (e) {
    if (epoch === loadId) {
      toast.error((e as Error).message)
      if (e instanceof ApiError && e.status === 409) void loadOptions()
    }
  }
  finally { if (epoch === loadId) skillSaving.value = false }
}
async function createFromHome(model: string | null, skill: ChatSkill | null, mode: ChatMode, kb: string[]) {
  const space = draftWorkspace.value?.id
  const fullAccess = draftFullAccess.value
  const key = activeDraftKey
  const signature = JSON.stringify(['conversation', model, skill?.id, skill?.version, skill?.release_id, mode, kb, space, fullAccess])
  const request = pendingRequest(key, signature, crypto.randomUUID(), 'create')
  const conversation = await chats.create(model, skill?.id, mode, kb, space, request, {
    fullAccess, skillReleaseId: skill?.release_id, skillVersion: skill?.version,
  })
  clearPendingRequest(key, request, 'create')
  return conversation
}
/** 首次运行时创建绑定会话，并把已确认的输入交给对应专家执行器。 */
async function submitDraftExpert(expert: DraftExpert) {
  if (busy.value || uploading.value || modelSaving.value || !auth.can('agents:use') || !auth.user) return
  const text = draft.value.trim()
  if (!text) { toast.warning('请填写本次专家任务要求'); return }
  if (textLength(text) > 6000) { toast.warning('专家会话的输入最多 6000 字，请先精简当前草稿。'); return }
  const model = modelId.value
  if (!model || unavailableModel.value) { toast.warning('请先选择可用的对话模型'); return }
  const user = auth.user, sourceKey = activeDraftKey, draftEpoch = activeDraftGeneration, revision = draftRevision
  const source = route.fullPath, operation = ++agentLaunchEpoch
  const sourceId = detail.value?.id, workspaceId = workspaceChoice.value?.id
  const handoff = { text: draft.value, attachments: [...attachments.value] }
  const initial = { text, attachmentIds: handoff.attachments.map(file => file.id) }
  agentLaunching.value = true
  try {
    let fullAccess = draftFullAccess.value
    if (sourceId) {
      const expected = permissionFields(sourceId).expected_permission_revision
      const permission = await loadPermission(sourceId)
      if (permission.permission_revision !== expected) throw new Error('执行权限已变化，请确认当前权限后再运行。')
      fullAccess = permission.permission_mode === 'full_access'
    }
    if (operation !== agentLaunchEpoch || draftEpoch !== draftGeneration() || source !== route.fullPath) return
    const { conversation, requestId } = await chats.summonExpert({ key: expert.key, releaseId: expert.releaseId,
      scope: sourceKey, modelId: model, workspaceId, fullAccess })
    if (draftEpoch !== draftGeneration()) return
    const { id } = conversation
    if (operation !== agentLaunchEpoch || source !== route.fullPath) {
      const targetKey = draftKey(user.org.id, user.membership_id, id)
      const existing = readConversationDraft(targetKey)
      if (!existing.text && !existing.attachments.length) writeConversationDraft(targetKey, handoff, draftEpoch)
      setFirstSubmissionFailed(user.org.id, user.membership_id, id, true, draftEpoch)
      return
    }
    handoffDraft(conversation, revision === draftRevision ? initial : undefined)
    if (sourceId) recordFirstSubmission(sourceId, false)
    recordFirstSubmission(id, true)
    await router.push(`/chat/${id}`)
    if (route.params.id === id) clearPendingRequest(sourceKey, requestId, 'create')
  } catch (e) {
    if (operation === agentLaunchEpoch && draftEpoch === draftGeneration()) toast.error((e as Error).message)
  } finally {
    if (operation === agentLaunchEpoch) agentLaunching.value = false
  }
}
/** 根据用户选择，将附件随规划任务提交，或将原件关联到会话消息。 */
const sourceBlocked = computed(() => {
  if (route.query.integration === 'feishu') {
    if (expertSceneActive.value) return '当前处于专家模式。请返回草稿切换到问答，再选择飞书。'
    if (codeChoice.value) return '当前已选择沙箱编程。请返回草稿移除沙箱编程，再选择飞书。'
  }
  if (expertSceneActive.value) return '请先进入已发布的专家会话，再选择来源。'
  if (selectedSkill.value || knowledgeIds.value.length || (turnChoice.value && turnChoice.value.selection.kind !== 'expert'))
    return '请先移除技能、知识库或单条工具，再选择外部来源。'
  if (attachments.value.length) return '一次只处理一份外部资料，请先移除附件。'
  return ''
})
async function save(onlyStore = false) {
  if (feishuInput.value) {
    if (busy.value || uploading.value || modelSaving.value) return
    if (!draft.value.trim() || onlyStore || !modelId.value || unavailableModel.value) {
      toast.warning('请填写飞书任务并选择可用的模型'); return
    }
    if (sourceBlocked.value || turnChoice.value || externalSource.value || chatMode.value !== 'plan') {
      toast.warning(sourceBlocked.value || '请单独使用飞书，或先移除飞书'); return
    }
    const revision = draftRevision, scope = generationEpoch, authEpoch = currentAuthGeneration(), model = modelId.value
    const current = () => scope === generationEpoch && authEpoch === currentAuthGeneration()
      && revision === draftRevision && modelId.value === model && !sourceBlocked.value && !turnChoice.value
    sending.value = true
    try {
      const source = await bindFeishuInput(feishuInput.value, model, current)
      if (!current() || !source) return
      externalSource.value = source
      feishuInput.value = undefined
    } catch (e) {
      if (current()) toast.warning((e as Error).message)
      return
    } finally {
      if (scope === generationEpoch) sending.value = false
    }
  }
  if (feishuWrite.value && (sourceBlocked.value || turnChoice.value || externalSource.value || detail.value?.agent_key
      || chatMode.value !== 'ask' || onlyStore || !modelId.value)) {
    toast.warning('请使用普通问答拟稿，或先移除飞书操作提示')
    return
  }
  if (externalSource.value) {
    if (sourceBlocked.value || onlyStore || !modelId.value) { toast.warning(sourceBlocked.value || '请先选择模型或移除本次来源'); return }
    if (!externalSource.value.connector && !(Date.parse(externalSource.value.expires) > Date.now())) { toast.warning('资料选择已过期，请重新选择'); return }
    if (chatMode.value !== 'plan' && !turnChoice.value) { toast.warning('外部来源需要切换至规划模式'); return }
  }
  if (codeChoice.value && onlyStore) { toast.warning('如需仅保存到会话，请先移除沙箱编程'); return }
  if (expertSceneActive.value) {
    if (!onlyStore && draftExpert.value) await submitDraftExpert(draftExpert.value)
    return
  }
  if (!onlyStore && detail.value?.agent_key && !turnChoice.value) { openCapabilities(); return }
  if (!onlyStore && turnChoice.value) {
    if (!draft.value.trim() && turnChoice.value.selection.key !== 'csv_statistics') { toast.warning('请填写本次任务要求'); return }
    if (turnChoice.value.selection.key.startsWith('export-') && !turnChoice.value.selection.source_message_id && !turnChoice.value.selection.source_file_id) {
      toast.warning('请先选择本会话要导出的稿件或回复'); return
    }
    await send()
    return
  }
  if ((!draft.value.trim() && !attachments.value.length) || busy.value || uploading.value || modelSaving.value) return
  if (!onlyStore && modelId.value && (!attachments.value.length || (chatMode.value === 'ask' && askFilesEnabled.value && auth.can('files:read')) || (chatMode.value === 'plan' && auth.can('files:read') && auth.can('agents:use')))) { await send(); return }
  sending.value = true
  let operation = ++generationEpoch
  let submittedRevision = draftRevision
  const content = draft.value.trim(), attachmentIds = attachments.value.map(/** 仅提取稳定 ID 作为提交或选择值，不把显示名称当作关联键。 */ file => file.id)
  const originalPath = route.fullPath, chosenModel = modelId.value, authGeneration = currentAuthGeneration()
  let workspaceRevision = detail.value?.workspace_revision ?? 0
  const workspaceId = workspaceChoice.value?.id
  try {
    let id = route.params.id as string | undefined
    if (!id) {
      const created = await createFromHome(chosenModel, selectedSkill.value, chatMode.value, [...knowledgeIds.value])
      if (operation !== generationEpoch || route.fullPath !== originalPath || currentAuthGeneration() !== authGeneration) return
      id = created.id
      workspaceRevision = created.workspace_revision ?? 0
      const unchanged = draftRevision === submittedRevision
      handoffDraft(created)
      await router.push(`/chat/${id}`)
      if (route.params.id !== id || currentAuthGeneration() !== authGeneration) return
      submittedRevision = unchanged ? draftRevision : -1
      pendingConversationDraft.value = null
      operation = ++generationEpoch
      sending.value = true
    }
    const key = activeDraftKey
    const requestId = pendingRequest(key, JSON.stringify([content, attachmentIds, workspaceRevision, workspaceId]), crypto.randomUUID(), 'note')
    await api(`/conversations/${id}/messages`, { method: 'POST', body: JSON.stringify({ content, attachment_ids: attachmentIds, client_request_id: requestId, expected_workspace_revision: workspaceRevision }) })
    if (operation !== generationEpoch || currentAuthGeneration() !== authGeneration) return
    markSubmitted(id)
    clearPendingRequest(key, requestId, 'note')
    if (draftRevision === submittedRevision) { draft.value = ''; attachments.value = [] }
    toast.success('内容与附件已保存到会话')
    await Promise.all([load(), chats.load().catch(() => {})])
    if (operation !== generationEpoch) return
    await nextTick()
    jumpToLatest()
  } catch (e) {
    if (operation === generationEpoch && currentAuthGeneration() === authGeneration) {
      if (typeof route.params.id === 'string') markSubmissionFailed(route.params.id)
      toast.error((e as Error).message)
    }
  }
  finally { if (operation === generationEpoch) sending.value = false }
}
/** 规划创建持久后台循环，离页仍继续，人工回答通过运行卡片提交。 */
async function sendPlanned(userMessageId?: string, replyExport?: CapabilityChoice) {
  if (busy.value || modelSaving.value) return
  if (!auth.can('agents:use')) { toast.warning('规划执行需要智能体使用权限'); return }
  // 回复下方直接发起的导出只使用这条回复，不消费正在编辑的输入、技能参数和附件。
  if (replyExport) {
    const source = replyExport.selection
    if (!route.params.id || detail.value?.id !== route.params.id || source.kind !== 'tool'
        || !documentFormats.includes(source.key) || !messages.value.some(m => m.id === source.source_message_id && exportableReply(m))) {
      toast.warning('回复来源已变化，请重新选择'); return
    }
    if (!modelId.value || unavailableModel.value) { toast.warning('请先选择可用的对话模型'); return }
  }
  // 按本次提交的用户消息查找原始正文。
  const chosen = replyExport ?? (userMessageId ? undefined : turnChoice.value)
  const csv = chosen?.selection.key === 'csv_statistics' ? chosen.selection : undefined
  const content = replyExport ? replyExport.label : userMessageId ? messages.value.find(item => item.id === userMessageId)?.content || '' : draft.value.trim() || (csv ? 'CSV 统计' : '')
  // 按同一用户消息恢复其关联附件。
  const files = replyExport ? [] : userMessageId ? messages.value.find(item => item.id === userMessageId)?.attachments || [] : attachments.value
  const code = !userMessageId && !replyExport ? codeChoice.value : undefined
  const codeMode = code?.codeMode
  const delivery = codeDeliveryChecks(code?.codeChecks)
  if (code) {
    const issue = codeBlockedReason.value || codeInputError(files) || delivery.error
    if (issue) { toast.warning(issue); return }
    if (codeMode !== 'requested' && codeMode !== 'propose') { toast.warning('请重新选择沙箱编程模式'); return }
  }
  // 仅向运行请求发送附件标识。
  const fileIds = files.map(file => file.id)
  if (csv && workspaceChoice.value?.id && !turnChoice.value?.csvScope?.projects) {
    toast.warning('当前工具仅支持个人会话；如项目试点已开放，请重新选择 CSV 统计')
    return
  }
  if (csv?.source?.kind === 'local_node' && !turnChoice.value?.csvScope?.devices) {
    toast.warning('当前部署未开放设备文件，请选择会话附件或项目文件')
    return
  }
  if (csv?.delivery_mode === 'create_only' && (!workspaceChoice.value?.id || csvDeliveryWorkspace.value !== workspaceChoice.value.id)) {
    toast.warning('无法确认目标设备支持新建副本，请核对项目绑定或选择仅服务器')
    return
  }
  if (csv && (csv.source ? files.length !== 0 : files.length !== 1 || !/\.csv$/i.test(files[0].name))) {
    toast.warning('请单独选择一份 CSV 附件、项目文件或设备文件')
    return
  }
  if (!content) { toast.warning('请填写希望依据附件完成的任务，或选择仅保存'); return }
  const model = modelId.value!, skill = replyExport ? null : selectedSkill.value, scope = route.fullPath, authGeneration = currentAuthGeneration()
  const runtime = userMessageId || code || replyExport ? undefined : workflow.value?.runtime
  const args = runtime ? Object.fromEntries(Object.entries(skillArguments.value).sort(([a], [b]) => a.localeCompare(b))) : undefined
  if (runtime && (fileIds.length < runtime.min_attachments || fileIds.length > runtime.max_attachments)) {
    toast.warning(runtime.max_attachments === 0 ? '此技能不接收附件，请先移除附件' : '请按技能参数区要求选择附件')
    return
  }
  const fields = runtime?.input_schema.properties || {}
  const fromMessage = runtime?.message_argument
  if (fromMessage && args?.[fromMessage] === undefined && textLength(content) > (fields[fromMessage]?.maxLength ?? Infinity)) {
    composer.value?.showSkillSettings()
    toast.warning('本条消息超过检索词长度，请填写较短的公开检索词')
    return
  }
  if (runtime?.input_schema.required?.some(key => key !== fromMessage && args?.[key] === undefined && fields[key]?.default === undefined)) {
    toast.warning('请填写技能必填参数')
    return
  }
  const selectedSource = replyExport || userMessageId ? undefined : externalSource.value
  const source = selectedSource?.connector ?? selectedSource?.id
  const originalDraft = draft.value
  let submittedRevision = draftRevision
  sending.value = true
  let operation = generationEpoch
  let id = route.params.id as string | undefined
  try {
    if (!id) {
      const created = await createFromHome(model, skill, chosen ? chatMode.value : 'plan', [...knowledgeIds.value]); id = created.id
      if (scope !== route.fullPath || authGeneration !== currentAuthGeneration()) return
      const unchanged = draftRevision === submittedRevision
      handoffDraft(created)
      await router.push(`/chat/${id}`); await load()
      if (route.params.id !== id || authGeneration !== currentAuthGeneration()) return
      // 草稿跟随新会话迁移后修订号会变化；若等待建会话时已有编辑，用无效修订号保护新内容。
      submittedRevision = unchanged ? draftRevision : -1
      operation = generationEpoch; sending.value = true
      await waitForPermissionRead(id)
    }
    if (route.params.id !== id || operation !== generationEpoch || authGeneration !== currentAuthGeneration()) return
    // 不确定是否已创建时，用户再次提交相同请求必须恢复同一后台任务。
    // 权限字段与 startTask 同步读取；待保存的权限仍由 permissionFields 阻止提交。
    if (code && codeBlockedReason.value) throw new Error(codeBlockedReason.value)
    const selection = code ? undefined : chosen?.selection
    const key = JSON.stringify([id, content, fileIds, model, skill?.id, skill?.version, skill?.release_id, selection, detail.value?.workspace_revision, workspaceChoice.value?.id, permissionFields(id), ...(args ? [args] : []), ...(codeMode ? [codeMode] : []), ...(delivery.checks.length ? [delivery.checks] : []), ...(source ? [source] : [])])
    const localKey = authGeneration + '/' + key
    const requestScope = replyExport ? activeDraftKey + '/reply-export' : activeDraftKey
    const requestId = pendingRequest(requestScope, key, pendingPlans.get(localKey) || crypto.randomUUID())
    pendingPlans.set(localKey, requestId)
    const created = await startTask(id, content, requestId, fileIds, selection, detail.value?.workspace_revision ?? 0,
      undefined, chosen ? undefined : skill?.release_id, args, codeMode, delivery.checks, source)
    if (operation !== generationEpoch || route.params.id !== id || authGeneration !== currentAuthGeneration()) return
    markSubmitted(id)
    pendingPlans.delete(localKey)
    clearPendingRequest(requestScope, requestId)
    submittedPlan.value = created
    taskChanged(created)
    void activity.refresh()
    // 仅清除本次从输入框提交的原稿。等待响应期间即使用户改回相同文字，修订号也能识别出新的编辑。
    const unchanged = !replyExport && !userMessageId && draft.value === originalDraft && draftRevision === submittedRevision
    if (unchanged) { draft.value = ''; attachments.value = [] }
    // 等待接单时允许继续编辑正文，上一条的检索词和联网申请不能随新正文再次提交。
    if (runtime && argumentDraft.value?.releaseId === workflow.value?.releaseId) argumentDraft.value = undefined
    if (chosen && (unchanged || turnChoice.value === chosen)) turnChoice.value = undefined
    if (selectedSource && externalSource.value === selectedSource) externalSource.value = undefined
    if (!replyExport) pendingConversationDraft.value = null
    followOutput = true
    // 任务已经创建，侧栏会话清单刷新失败时仍可继续更新当前会话的进度卡片。
    await Promise.all([load(true, true), chats.load().catch(() => {})])
    if (operation !== generationEpoch || route.params.id !== id) return
    await nextTick(); jumpToLatest()
  } catch (e) {
    if (operation === generationEpoch && route.params.id === id && authGeneration === currentAuthGeneration()) {
      if (id) markSubmissionFailed(id)
      toast.error((e as Error).message)
      // 只读核对持久记录；不会因网络失败自动创建或重放任务。
      await load(true, true)
    }
  }
  finally { if (operation === generationEpoch) sending.value = false }
}
/** 冻结当前模型、模式和技能，必要时先建会话，再消费 SSE 更新真实问题及回答。以生成代次隔离旧流，结束后重新核对持久记录。 */
async function send(userMessageId?: string, retryFrom?: string) {
  if (busy.value || modelSaving.value) return
  if (!modelId.value || unavailableModel.value) { toast.warning('请先选择可用的对话模型'); return }
  if (!retryFrom && !turnChoice.value && selectedSkill.value && !selectedSkill.value.chat_available) { toast.warning(selectedSkill.value.chat_unavailable_reason || '请移除或更换 Skill'); return }
  const originalDraft = draft.value
  let submittedRevision = draftRevision
  const content = draft.value.trim(), chosenModel = modelId.value, originalPath = route.fullPath
  const authGeneration = currentAuthGeneration()
  const submittedFiles = userMessageId ? [] : [...attachments.value]
  const fileIds = submittedFiles.map(file => file.id)
  const sourceEntries = Object.fromEntries(submittedFiles.flatMap(file =>
    file.workspace_source_id === workspaceChoice.value?.id && file.workspace_entry_id ? [[file.id,file.workspace_entry_id]] : []))
  let clearedRevision: number | undefined
  const chosenSkill = selectedSkill.value
  const chosenKnowledge = [...knowledgeIds.value]
  const chosenMode = chatMode.value
  const writeHint = userMessageId ? undefined : feishuWrite.value
  const explicit = userMessageId ? undefined : turnChoice.value?.selection
  if (!retryFrom && (chosenMode === 'plan' || workflow.value || (explicit && (!!detail.value?.agent_key || explicit.kind === 'tool' || explicit.kind === 'expert' || (fileIds.length && !askFilesEnabled.value))))) {
    await sendPlanned(userMessageId); return
  }
  if (!userMessageId && !content) return
  sending.value = true
  let epoch = ++generationEpoch
  let id = route.params.id as string | undefined
  try {
    if (!id) {
      const created = await createFromHome(chosenModel, chosenSkill, chosenMode, chosenKnowledge); id = created.id
      if (route.fullPath !== originalPath || authGeneration !== currentAuthGeneration()) return
      const unchanged = draftRevision === submittedRevision
      handoffDraft(created)
      await router.push(`/chat/${id}`)
      await load()
      if (route.params.id !== id || authGeneration !== currentAuthGeneration()) return
      submittedRevision = unchanged ? draftRevision : -1
      epoch = ++generationEpoch
      sending.value = true
      await waitForPermissionRead(id)
    }
    if (route.params.id !== id || epoch !== generationEpoch || authGeneration !== currentAuthGeneration()) return
    runController = new AbortController(); generating.value = true
    const controller = runController, began = Date.now()
    elapsedMs.value = 0; followOutput = true
    elapsedTimer = setInterval(/** 周期更新显示用日期或等待时长，不把计时器经过时间当作模型实际生成进度。 */ () => { elapsedMs.value = Date.now() - began }, 250)
    const signature = JSON.stringify(['ask', id, userMessageId ? null : content, fileIds, sourceEntries, userMessageId, retryFrom, chosenModel, chosenSkill?.id, chosenSkill?.version, chosenSkill?.release_id, explicit, chosenKnowledge, detail.value?.workspace_revision, workspaceChoice.value?.id, permissionFields(id)])
    const requestKey = currentAuthGeneration() + '/' + signature
    const requestId = pendingRequest(activeDraftKey, signature, pendingPlans.get(requestKey) || crypto.randomUUID())
    pendingPlans.set(requestKey, requestId)
    const conversationId = id
    await streamConversation(conversationId, { client_request_id: requestId, expected_workspace_revision: detail.value?.workspace_revision ?? 0, chat_mode: chosenMode, skill_id: chosenSkill?.id || null, skill_version: chosenSkill?.version, skill_release_id: chosenSkill?.release_id, retry_from_assistant_message_id: retryFrom, selection: explicit,
      ...(Object.keys(sourceEntries).length ? {attachment_entry_ids:sourceEntries} : {}),
      ...(userMessageId ? { user_message_id: userMessageId } : { content, attachment_ids: fileIds }) }, controller.signal, /** 按生成代次接收真实 SSE，分别处理开始、上下文、增量和终态，过期流不写入新会话。 */ event => {
      if (epoch !== generationEpoch) return
      if (event.type === 'started' || event.type === 'accepted') {
        if (writeHint) rememberReplyWrite(activeDraftKey, event.run_id, writeHint)
        markSubmitted(conversationId)
        clearPendingRequest(activeDraftKey, requestId)
        pendingPlans.delete(requestKey)
      }
      if (event.type === 'accepted') {
        const unchanged = draft.value === originalDraft && draftRevision === submittedRevision
        if (unchanged) { draft.value = ''; attachments.value = []; feishuWrite.value = undefined }
        if (unchanged || turnChoice.value?.selection === explicit) turnChoice.value = undefined
        void activity.refresh()
        return
      }
      if (event.type === 'started') {
        void activity.refresh()
        runId.value = event.run_id
        const existing = messages.value.some(/** 按稳定标识匹配或排除当前目标，避免标题重名造成错选。 */ item => item.id === event.user_message.id)
        if (!existing) messages.value.push(event.user_message)
        const selected = models.value.find(/** 按稳定标识匹配或排除当前目标，避免标题重名造成错选。 */ model => model.id === chosenModel)
        messages.value.push({ id: event.run_id, role: 'assistant', content: '', created_at: new Date().toISOString(), status: 'streaming',
          reply_to_id: event.user_message.id, attachments: [], run: { model_name: event.model_name, model_label: selected?.name, ...(event.skill ? { skill: event.skill } : {}), ...(event.mode ? { mode: event.mode } : {}) } })
        const unchanged = !userMessageId && draft.value === originalDraft && draftRevision === submittedRevision
        if (unchanged) { draft.value = ''; feishuWrite.value = undefined }
        if (fileIds.length) attachments.value = attachments.value.filter(file => !fileIds.includes(file.id))
        if (explicit && (unchanged || turnChoice.value?.selection === explicit)) turnChoice.value = undefined
        if (unchanged && fileIds.length) clearedRevision = draftRevision
        pendingConversationDraft.value = null
        total.value += (existing ? 0 : 1) + 1
        if (detail.value?.title === '新会话') detail.value.title = event.user_message.content.slice(0, 32)
        void chats.load().catch(/** 忽略离页取消或次要历史刷新的收尾失败，主运行状态仍由持久记录核对。 */ () => {})
      } else if (event.type === 'status') {
        // 按运行标识查找当前回答消息。
        const row = messages.value.find(item => item.id === runId.value)
        if (row) row.run = mergeChatStatus(row.run, event)
      } else if (event.type === 'delta') {
        const row = messages.value.find(/** 按稳定标识匹配或排除当前目标，避免标题重名造成错选。 */ item => item.id === runId.value)
        if (row) { row.content += event.text; row.run = { ...row.run, first_content_ms: event.first_content_ms } }
      } else if (event.type === 'completed' || event.type === 'failed' || event.type === 'cancelled') {
        void activity.refresh()
        const index = messages.value.findIndex(/** 按稳定标识匹配或排除当前目标，避免标题重名造成错选。 */ item => item.id === event.message.id)
        if (index >= 0) messages.value[index] = event.message
        if (event.type === 'failed' && clearedRevision === draftRevision) {
          draft.value = originalDraft
          attachments.value = submittedFiles
          readAttachments.value = true
        }
        runId.value = null
      }
      scrollAnswer()
    })
  } catch (e) {
    if (epoch === generationEpoch && authGeneration === currentAuthGeneration() && (e as Error).name !== 'AbortError') {
      if (id) markSubmissionFailed(id)
      toast.error((e as Error).message)
    }
  } finally {
    if (epoch === generationEpoch) {
      clearRunTimers(); runController = undefined; runId.value = null
      generating.value = false
      if (auth.can('chat:use')) {
        try { await chats.load(); if (route.params.id === id) await load(true, true) }
        catch (e) { toast.error((e as Error).message) }
      }
      // 终态同步完成前保持输入区忙碌，避免旧详情响应覆盖刚修改的 Skill/模型。
      if (epoch === generationEpoch) sending.value = false
      scrollAnswer()
    }
  }
}
/** 将指定消息的服务端评价结果合并到内存列表，不改变回答内容。 */
function updateFeedback(id: string, feedback: MessageFeedback) {
  const message = messages.value.find(/** 按稳定标识匹配或排除当前目标，避免标题重名造成错选。 */ item => item.id === id)
  if (message) Object.assign(message, feedback)
}
/** 把选中消息作为个人记忆草稿来源，再导航到记忆管理确认保存。 */
function remember(message: ChatMessage) { useMemoryDraft().draft = { content: message.content, message_id: message.id }; void router.push('/memory') }
</script>
<template>
  <div class="workspace qa-workspace" :class="{ 'has-conversation': route.params.id, 'is-empty-chat': empty }">
    <TurnCapabilityPicker v-if="pickerOpen" :filter="pickerFilter" :code-blocked-reason="codeBlockedReason" @select="chooseCapability" @close="closeCapabilities" />
    <EvidenceHandoff v-if="handoffMessage && route.params.id" :key="String(route.params.id)" :conversation-id="String(route.params.id)" :target="handoffTarget" :initial-message="handoffMessage" :messages="messages" @close="handoffMessage = ''" />
    <div v-if="detail?.agent_key" class="turn-expert-actions"><NButton size="small" @click="temporaryExpertTurn ? (removeTurnChoice(), temporaryExpertTurn = false) : openCapabilities()">{{ temporaryExpertTurn ? '返回专家工作区' : '当前对话使用其他能力' }}</NButton><NButton v-if="!temporaryExpertTurn" size="small" text @click="showConversationHistory">查看对话记录</NButton></div>
    <AgentConversationView v-if="detail?.agent_key && !temporaryExpertTurn" :key="detail.id" :conversation="detail" :launching="agentLaunching" :initial-draft="pendingConversationDraft?.conversationId === detail.id ? pendingConversationDraft.text : ''" :initial-attachments="pendingConversationDraft?.conversationId === detail.id ? pendingConversationDraft.attachments : []" :initial-submission="pendingConversationDraft?.conversationId === detail.id ? pendingConversationDraft.initialExpertSubmission : undefined" @initial-submit-consumed="consumeInitialExpertSubmission" @agent-change="changeAgent" />
    <template v-else>
    <Teleport defer to="#conversation-header-slot">
      <div v-if="route.params.id" class="conversation-header"><div><h2 :title="active?.title">{{ active?.title || '我的会话' }}</h2><span>个人会话，仅自己可见</span></div><div class="row-actions">
        <WorkspaceFolderButton v-if="workspaceChoice && auth.can('files:read')" :space="workspaceChoice" @manage="showSpaceFiles" />
        <button v-if="previewDocuments.length || previewAvailable.length" type="button" class="icon-button" aria-label="打开文档预览" title="打开文档预览" @click="previewOpen = true"><PanelRightOpen :size="17" /></button><ConversationMemoryPanel :conversation-id="String(route.params.id)" :busy="busy" /><button class="icon-button" :disabled="busy" aria-label="重命名会话" title="重命名" @click="active && actions.rename(active)"><Pencil :size="17" /></button><button class="icon-button" :disabled="busy" aria-label="归档会话" title="归档" @click="active && actions.archive(active)"><Archive :size="17" /></button></div></div>
    </Teleport>
    <div class="conversation-main" :class="{ 'chat-start': empty }" :inert="previewOpen && previewModal">
    <div v-if="!route.params.id" class="chat-landing"><ConversationWelcome animate-entrance :can-chat="auth.can('chat:use')" :can-use-agents="canStageExpert" :scene="expertSceneActive ? 'expert' : 'chat'" :scene-disabled="entrySceneDisabled" @scene-change="changeEntryScene" /></div>
    <template v-else>
      <NSpin class="conversation-content" :show="loading"><div ref="viewportEl" class="message-list" :class="{ 'empty-message-list': empty }" @scroll="trackScroll"><div class="message-thread"><div v-if="error" class="inline-error">{{ error }} <NButton text @click="load(true, true)">重试</NButton></div><ConversationWelcome v-else-if="!messages.length && !fallbackPlan && !loading" class="conversation-empty" :can-chat="auth.can('chat:use')" :can-use-agents="canStageExpert" :scene="expertSceneActive ? 'expert' : 'chat'" :scene-disabled="entrySceneDisabled" @scene-change="changeEntryScene" /><ConversationMessage v-for="item in messages" :key="item.id" :id="'message-' + item.id" tabindex="-1" :conversation-id="String(route.params.id)" :message="item" :handoff-enabled="handoffEnabled" :academic-handoff-enabled="academicHandoffEnabled" :can-reuse-files="(chatMode === 'plan' || askFilesEnabled) && auth.can('files:read')" :reuse-files-label="chatMode === 'ask' && !item.run?.task_run_id ? '用这些附件提问' : undefined" @refresh-sources="load(true)" @export-document="sendPlanned(undefined, $event)" @reuse-files="reusePlanFiles" :busy="busy" :elapsed-ms="generating && item.id === runId ? elapsedMs : undefined" :active-file-id="previewOpen ? previewKey : undefined" :can-stop="item.status === 'streaming' && !item.run?.task_run_id && item.id === runningMessage?.id" :stopping="stopping" @stop="stopGeneration" :can-regenerate="!item.run?.file_unavailable && !item.run?.knowledge_unavailable && !item.run?.task_run_id && !!modelId && (item.role === 'user' ? item.id === lastUser?.id && !lastAssistant : item.id === lastAssistant?.id)" @handoff="/* 将用户选定的消息与目标传给证据移交面板。 */ (id, target) => { handoffMessage = id; handoffTarget = target }" @regenerate="send" @remember="remember" @feedback-change="updateFeedback" @task-changed="taskChanged" @preview-file="previewFile" @rendered="scrollAnswer" /><div v-if="fallbackPlan" class="message assistant"><TaskRunCard :run-id="fallbackPlan.id" :active-file-id="previewOpen ? previewKey : undefined" @changed="taskChanged" @preview="previewFile" /><MarkdownReply v-if="fallbackPlan.state.final" :content="fallbackPlan.state.final" @rendered="scrollAnswer" /></div><NButton v-if="messages.length < total" :disabled="busy" :loading="loading" @click="load(false)">继续加载（{{ messages.length }}/{{ total }}）</NButton><div ref="listEl" /></div></div><button v-if="showLatest" type="button" class="jump-to-latest" aria-label="回到最新消息" title="回到最新消息" @click="jumpToLatest"><ArrowDown :size="18" /></button></NSpin>
    </template>
    <HomeExpertChoices v-if="expertSceneActive" :key="[route.path, auth.user?.membership_id].join(':')" :selected="draftExpert" :disabled="entrySceneDisabled"
      @select="stageExpert" @example="useExpertExample" @show-all="composer?.browseExperts()" />
    <section v-else-if="empty && prompts.length" class="chat-suggestions" aria-label="为你推荐"><p>为你推荐</p><button v-for="prompt in prompts" :key="prompt.title" type="button" @click="choosePrompt(prompt)"><component :is="prompt.icon" :size="15" /><span>{{ prompt.title }}</span><span>{{ prompt.text }}</span><ArrowUpRight :size="13" /></button></section>
    <ConversationComposer :connection-picker="!expertSceneActive && !codeChoice && !feishuInput" v-model:source="externalSource" v-model:feishu-write="feishuWrite"
      :source-blocked="sourceBlocked" :source-plan="chatMode !== 'plan' && !turnChoice" :landing="empty" :agent="expertSceneActive ? draftExpert : undefined" :expert-draft="expertSceneActive" :agent-files="expertSceneActive"
      :turn-skill="expertSceneActive ? undefined : turnSkill" :custom-query="customQuery"
      :can-pin-skill="canPinSkill"
      @remove-turn-skill="removeTurnChoice" @pin-skill="pinTurnSkill"
      :code-task="!!codeChoice" :placeholder="codeChoice ? '描述要处理的数据、统计规则和交付文件…'
        : !expertSceneActive && searchArgument ? (customQuery ? '描述希望如何整理检索结果…' : '输入公开检索词，点技能选择资料源…') : undefined"
      :hint="codeChoice ? '仅本条按规划任务执行。程序离线运行，原件只读。' : expertSceneActive ? (draftExpert ? '可随任务附加需要处理的文件。' : '选择专家后即可运行任务。') : searchHint"
      :draft-full-access="route.params.id ? undefined : draftFullAccess" @update:draft-full-access="draftFullAccess = $event"
      v-model:read-attachments="readAttachments" :turn-picker="!expertSceneActive" :turn-label="expertSceneActive ? undefined : turnChoice?.label" @turn-picker="openCapabilities" :ask-files-enabled="askFilesEnabled" :allow-draft-while-busy="!loading && !agentLaunching" :conversation-id="detail?.id" v-if="auth.can('chat:use')" ref="composer" v-model:draft="draft" v-model:attachments="attachments" :scope-key="route.fullPath" :model-id="modelId" :models="composerModels" :skills="skills" :selected-skill="turnChoice || expertSceneActive ? null : selectedSkill" :mode="expertSceneActive ? 'ask' : chatMode" :knowledge="knowledgeBases" :knowledge-ids="knowledgeIds" :apply-knowledge="applyKnowledge" @knowledge-change="changeKnowledge" :busy="busy" :generating="generating || !!runningMessage || !!activeFallbackPlan" :model-saving="modelSaving" :options-loading="optionsLoading" :options-error="optionsError" :unavailable-model="unavailableModel" @agent-change="chooseComposerExpert" @agent-remove="draftExpert = undefined" @skill-change="chooseSkillThisTurn" @mode-change="changeMode" @model-change="changeModel" @refresh-models="loadOptions" @upload-state="uploading = $event" @save="save()" @save-only="save(true)" :stopping="stopping" @stop="stopGeneration">
      <template #skill-settings>
        <SkillArguments v-if="workflow && searchArgument" :key="workflow.releaseId" :runtime="workflow.runtime"
          :values="skillArguments" :message-text="draft" :disabled="busy" @change="setSkillArgument" />
      </template>
      <template #tools>
        <button v-if="feishuInput" type="button" class="feishu-input" :disabled="busy" aria-label="移除飞书连接器"
          title="本次使用飞书，点击移除" @click="feishuInput = undefined; focusComposer()">
          <FeishuMark />飞书<span aria-hidden="true">×</span>
        </button>
        <RouterLink v-if="connectorDraft && !busy" class="original-draft" to="/">返回原草稿</RouterLink>
        <label v-if="!expertSceneActive && searchPermission" class="search-permission"
          title="勾选后仅本条可申请使用公开资料源，执行仍受权限和审批限制。关闭时不会联网检索。">
          <input type="checkbox" :disabled="busy || uploading || modelSaving"
            :aria-label="searchPermission.title || '允许申请公开资料检索'" :checked="skillArguments.external_search === true"
            @change="setSkillArgument('external_search', ($event.target as HTMLInputElement).checked)" />
          联网检索
        </label>
      </template>
      <template #turn-selection>
        <CsvAttachmentShortcut v-if="!externalSource && !expertSceneActive && !turnChoice && !detail?.agent_key && auth.can('agents:use') && attachments.length === 1 && /\.csv$/i.test(attachments[0].name)"
          :key="attachments[0].id" :file="attachments[0]" :in-project="!!workspaceChoice?.id"
          :disabled="busy || uploading || modelSaving" @select="chooseCapability" />
        <div v-if="turnChoice && !turnSkill && !expertSceneActive" class="turn-selection">
          <span class="turn-choice-chip"><strong>{{ turnChoice.label }}</strong><small v-if="turnChoice.releaseNo">发布 v{{ turnChoice.releaseNo }}</small><small v-else-if="turnChoice.selection.kind === 'skill' && turnChoice.selection.version">v{{ turnChoice.selection.version }}</small></span>仅本条
          <button type="button" :disabled="busy" @click="removeTurnChoice">移除</button>
          <template v-if="codeChoice">
            <label>执行方式
              <select v-model="codeChoice.codeMode" :disabled="busy || uploading">
                <option value="requested">使用沙箱处理文件</option>
                <option value="propose">允许智能体建议用代码</option>
              </select>
            </label>
            <small v-if="codeBlockedReason" role="alert">{{ codeBlockedReason }}</small>
            <small v-else>请添加 1–10 个 CSV、XLSX、TXT 或 MD 文件，合计最多 50 MiB。发送后核对范围并授权。</small>
            <CodeDeliveryChecks v-model="codeChoice.codeChecks" :disabled="busy || uploading" />
          </template>
          <label v-if="turnChoice.selection.key === 'web_search'">检索来源
            <select :value="turnChoice.selection.search_source || 'crossref'" :disabled="busy" @change="turnChoice.selection.search_source = ($event.target as HTMLSelectElement).value as TurnSelection['search_source']">
              <option value="crossref">Crossref</option><option value="arxiv">arXiv</option>
              <option value="wikipedia">Wikipedia</option><option value="github">GitHub</option>
            </select>
          </label>
          <label v-if="turnChoice.selection.key.startsWith('export-')">导出来源
            <select :value="turnChoice.selection.source_file_id ? 'file/' + turnChoice.selection.source_file_id : turnChoice.selection.source_message_id ? 'reply/' + turnChoice.selection.source_message_id : ''" :disabled="busy" @change="selectExportSource(($event.target as HTMLSelectElement).value)">
              <option value="">选择本会话的稿件或回复</option>
              <option v-if="turnChoice.selection.source_message_id && !exportSources.some(s => s.value === 'reply/' + turnChoice?.selection.source_message_id)"
                :value="'reply/' + turnChoice.selection.source_message_id">已选择历史回复，提交时复核来源</option>
              <option v-for="source in exportSources" :key="source.value" :value="source.value">{{ source.label }}</option>
            </select>
          </label>
          <small v-if="turnChoice.selection.key === 'read_file'">请添加一个要读取的文件。</small>
          <CsvTaskSource v-if="turnChoice.selection.key === 'csv_statistics'" :workspace="workspaceChoice?.id"
            :allow-projects="turnChoice.csvScope?.projects" :allow-devices="turnChoice.csvScope?.devices"
            :source="turnChoice.selection.source" :delivery-mode="turnChoice.selection.delivery_mode" :disabled="busy"
            @available="csvDeliveryWorkspace = $event"
            @delivery="delivery_mode => turnChoice && (turnChoice = { ...turnChoice, selection: { ...turnChoice.selection, delivery_mode } })"
            @change="source => turnChoice && (turnChoice = { ...turnChoice, selection: { ...turnChoice.selection, source } })" />
        </div>
        <small v-if="!expertSceneActive && knowledgeIds.length && turnChoice && (workflow || turnChoice.selection.kind === 'tool' || turnChoice.selection.kind === 'expert' || (attachments.length && !askFilesEnabled))">本条任务使用所选材料。会话知识库用于普通问答。</small>
        <SkillArguments v-if="workflow && !searchArgument && !expertSceneActive" :key="workflow.releaseId" :runtime="workflow.runtime" :values="skillArguments" :message-text="draft"
          :disabled="busy" @change="setSkillArgument" />
      </template>
    </ConversationComposer>
    <div v-else class="workspace-readonly">当前角色可从侧栏进入获授权的功能。</div>
    </div>
    <DocumentPreviewPanel v-if="previewOpen" :key="String(route.params.id)" :documents="previewDocuments" :available-documents="previewAvailable" @add="addDocument" @close-tab="closeDocument" :active-key="previewKey" :expanded="previewExpanded" @select="previewKey = $event" @close="closePreview" @expand="previewExpanded = $event" @modal="previewModal = $event"><template #workspace-files><button v-if="workspaceChoice && auth.can('files:read')" type="button" class="icon-button" aria-label="查看空间文件与产物" title="空间文件与产物" @click="showSpaceFiles"><FolderOpen :size="17"/></button></template></DocumentPreviewPanel>
    </template>
  </div>
</template>

<style scoped>
.feishu-input { display:inline-flex; align-items:center; gap:6px; padding:0 8px; height:30px; flex-shrink:0; border:1px solid var(--border-accent); border-radius:9px; background:var(--accent-soft); color:var(--text-primary); font:inherit; font-size:13px; cursor:pointer }
.feishu-input svg { width:19px; height:19px }
.feishu-input span { color:var(--text-secondary); font-size:16px }
.original-draft { color:var(--text-secondary); font-size:12px; white-space:nowrap; text-decoration:none }
.original-draft:hover { color:var(--accent); text-decoration:underline }
.turn-selection,.turn-expert-actions{display:flex;align-items:center;flex-wrap:wrap;gap:8px;margin:4px 0 8px;color:var(--text-secondary);font-size:13px}
.search-permission { display: inline-flex; align-items: center; gap: 6px; min-height: 32px; padding: 0 7px; font-size: 12px; color: var(--text-secondary); cursor: pointer; white-space: nowrap; }
.search-permission input { margin: 0; width: 14px; height: 14px; accent-color: var(--accent); }
.search-permission:has(:checked) { color: var(--accent); }
.turn-expert-actions{flex:none;padding-inline:var(--chat-gutter,16px)}
.turn-expert-actions ~ :deep(.agent-chat){flex:1;min-height:0;width:100%}
.turn-selection strong{color:var(--text-primary)}.turn-selection select{max-width:min(44vw,360px)}
.turn-choice-chip{display:inline-flex;align-items:center;gap:6px;padding:4px 8px;background:var(--accent-soft);border-radius:7px}
.turn-selection button,.turn-selection select{font:inherit;color:inherit;border:1px solid var(--border-soft);border-radius:6px;background:var(--surface);padding:3px 8px}
.workspace.qa-workspace{flex-direction:row;min-width:0;overflow:hidden}
.workspace.qa-workspace:has(>.turn-expert-actions){flex-direction:column}
.conversation-main{display:flex;flex-direction:column;flex:1;min-width:0;min-height:0;height:100%}
/* 普通任务、专家会话及其历史记录共用分栏。专家操作只占左栏首行。 */
.workspace.qa-workspace:has(> .document-preview[role="complementary"]) {
  display: grid;
  grid-template-columns: minmax(0, 1fr) max(360px, 49%);
  grid-template-rows: auto minmax(0, 1fr);
  --chat-gutter: 20px;
}
.qa-workspace > :deep(.conversation-main),
.qa-workspace > :deep(.agent-chat) { grid-area: 2 / 1; }
.qa-workspace > :deep(.document-preview) { grid-area: 1 / 2 / -1; width: 100%; }
.qa-workspace:has(> .document-preview[aria-modal]) > .turn-expert-actions,
.qa-workspace:has(> .preview-is-expanded) > :deep(.agent-chat),
.qa-workspace:has(> .preview-is-expanded) > .conversation-main { display: none; }
</style>

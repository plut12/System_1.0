<!-- 在专家会话中管理学术写作项目、参考材料、生成步骤和文档版本。 -->
<script setup lang="ts">
import { permissionFields, permissionLabel } from '../../api/executionPermissions'
import { computed, inject, nextTick, onMounted, onUnmounted, ref } from 'vue'
import { NButton, NDrawer, NDrawerContent, NInput, NInputNumber, NModal, NSelect, useMessage } from 'naive-ui'
import { BookOpen, Check, FilePenLine, Files, Paperclip, RefreshCw, X } from 'lucide-vue-next'
import ConversationComposer from '../../components/ConversationComposer.vue'
import { useConversationDraft } from '../../composables/useConversationDraft'
import AgentRecoveryActions from '../../components/AgentRecoveryActions.vue'
import MarkdownReply from '../../components/MarkdownReply.vue'
import ExecutionTimeline from '../../components/ExecutionTimeline.vue'
import ArtifactCard from '../../components/ArtifactCard.vue'
import AcademicEvidenceText from '../../components/academic/AcademicEvidenceText.vue'
import AcademicSectionEditor from '../../components/academic/AcademicSectionEditor.vue'
import AcademicSourceDialog from '../../components/academic/AcademicSourceDialog.vue'
import { api, ApiError, formatTime, type Page } from '../../api/client'
import { downloadAttachment, type Attachment, type ChatMessage, type ChatModel } from '../../api/conversation'
import { agentExecutionSteps, executionState } from '../../lib/execution'
import { manuscriptOptions, manuscriptHistory, readAgentEvents, retryManuscript, stopManuscript, type ManuscriptOptions, type ManuscriptRun } from '../../api/agents'
import { academicTemplates, academicEvidence, createAcademicProject, addAcademicSource, addAcademicAttachments, academicPreflight, runAcademic,
  saveAcademicProject, saveAcademicOutline, saveAcademicSection, acceptAcademicDocument, selectAcademicSource,
  academicVersion, stateLabels, type AcademicVersion, type AcademicTemplate, type AcademicProject, type AcademicEvidence, type AcademicOutline, type AcademicSection, type AcademicCommand } from '../../api/academic'
import { useConversations, type Conversation } from '../../stores/conversations'
import { useConversationActivity } from '../../stores/conversationActivity'
import { useAuth } from '../../stores/auth'
import type { WorkspaceHost } from '../../api/workspaces'
import '../../styles/academic-chat.css'

const props = defineProps<{ conversation: Conversation; initialDraft?: string; initialAttachments?: Attachment[]; launching?: boolean; options: ManuscriptOptions }>()
const emit = defineEmits<{ 'agent-change': [key: string | null, draft: string, modelId: string | null, attachments: Attachment[], releaseId?: string] }>()
const chats = useConversations(), auth = useAuth(), toast = useMessage()
const workspace = inject<WorkspaceHost>('project-workspace')
const project = ref<AcademicProject | null>(null), templates = ref<AcademicTemplate[]>([]), selected = ref<AcademicTemplate | null>(null)
const messages = ref<ChatMessage[]>([]), runs = ref<ManuscriptRun[]>([]), evidence = ref<AcademicEvidence[]>([])
const draft = ref(props.initialDraft || ''), attachments = ref<Attachment[]>([...(props.initialAttachments || [])]), loading = ref(true), action = ref(''), error = ref('')
const savedDraft = useConversationDraft(props.conversation.id, draft, attachments)
const modelId = ref<string | null>(props.conversation.model_config_id), modelSaving = ref(false), uploading = ref(false)
const agentOptions = ref(props.options), optionsLoading = ref(false), optionsError = ref('')
const settingsOpen = ref(false), materialOpen = ref(false), sourceOpen = ref(false), inspectorOpen = ref(false), inspectTab = ref('document')
const title = ref(''), fields = ref<Record<string, string>>({}), targetLength = ref(6000), rewriteTarget = ref('all')
type Original = { number: number; chunk_id: string; locator: string; page: number | null; text: string }
const original = ref<{ evidenceId: string; passage: Original } | null>(null)
let originalLookupSequence = 0, accessGeneration = 0, restoredWorkspaceRequest = false
// 按所选来源读取原文信息，避免页面或证据切换后显示旧请求结果。
async function inspectOriginal(item: AcademicEvidence) {
  if (!project.value || !item.chunk_id) return
  const request = ++originalLookupSequence
  original.value = null
  try {
    const source = await api<{ passages: Original[] }>('/academic/projects/' + project.value.id + '/sources/' + item.source_id)
    // 同时匹配分块标识和选段编号，定位证据实际引用的摘录。
    const passage = source.passages.find(p => p.chunk_id === item.chunk_id && p.number === item.selected_number)
    if (alive && request === originalLookupSequence && passage) original.value = { evidenceId: item.id, passage }
  } catch (e) { if (alive) { toast.error((e as Error).message); await refresh() } }
}
const sourceTitle = ref(''), sourceText = ref(''), pendingMaterial = ref<{ title: string; text: string } | null>(null)
const settingsBase = ref(0), editBase = ref<AcademicProject | null>(null), editing = ref<AcademicSection | null>(null)
const viewedVersion = ref<AcademicVersion | null>(null), versionLoading = ref(false), selectedEvidence = ref('')
const outlineOpen = ref(false), outlineDraft = ref<AcademicOutline>({ sections: [], gaps: [] }), outlineBase = ref<AcademicProject | null>(null)
const messageTotal = ref(0), messagePage = ref(1), nextAction = ref<'send' | null>(null), end = ref<HTMLElement>(), historyEl = ref<HTMLElement>()
const task = props.options.executor_key?.replace('academic_', '')
// 仅展示适用于当前写作任务的模板。
const choices = computed(() => templates.value.filter(item => item.task === task))
// 先从运行清单寻找排队或执行中的任务，再检查项目携带的运行。
const active = computed(() => runs.value.find(run => ['queued', 'running'].includes(run.status)) || (project.value?.run && ['queued', 'running'].includes(project.value.run.status) ? project.value.run : null))
const composeRun = computed(() => project.value?.run?.brief?.command === 'compose' ? project.value.run : null)
const interruptedCompose = computed(() => {
  const run = composeRun.value
  return run && ['failed', 'cancelled'].includes(run.status) && ['failed', 'cancelled'].includes(project.value!.state) ? run : null
})
const resumeCompose = computed(() => {
  const run = interruptedCompose.value
  return run?.can_retry && run.model_config_id === modelId.value ? run : null
})
const composeStatus = computed(() => {
  if (action.value === 'confirm') return '正在提交撰写任务…'
  if (composeRun.value?.status === 'queued') return '已排队，等待撰写正文…'
  if (composeRun.value?.status === 'running') return composeRun.value.stage_label || '正在撰写正文…'
  return ''
})
// 打开模型菜单时会刷新选项，刷新期间选择框仍应可操作。
const busy = computed(() => !!action.value || !!active.value || !!props.launching || loading.value || modelSaving.value)
// 创建写作任务须同时满足服务端创建条件与聊天、专家、技能和文件权限。
const canWrite = computed(() => agentOptions.value.can_create && ['chat:use', 'agents:use', 'skills:use', 'files:read', 'files:write'].every(code => auth.can(code)))
// 将专家可用的模型转换为输入框通用的模型选项。
const models = computed<ChatModel[]>(() => agentOptions.value.models.map(item => ({ ...item, model_name: item.name, provider: item.provider as 'ollama' | 'api', is_available: true })))
// 已绑定模型不在当前列表时显示不可用状态。
const unavailable = computed(() => !!modelId.value && !models.value.some(item => item.id === modelId.value))
const statuses: Record<string, string> = { queued: '等待执行', running: '正在写作', completed: '已完成', failed: '未完成', cancelled: '已停止' }
const evidenceLabels: Record<string, string> = { abstract: '摘要材料', fulltext: '全文材料', user_provided: '用户提供材料' }
let alive = true, fetching = false, refreshAgain = false, follow = true, poll: ReturnType<typeof setInterval> | undefined
let stream: AbortController | null = null, streamId = '', cursor = 0, evidenceKey = ''
let pendingRun: { signature: string; body: Parameters<typeof runAcademic>[1] } | null = null
// 根据证据与原始来源的对应关系计算全文引用编号。
const numbering = computed(() => {
  // 将证据映射到具体摘录或来源，供不同章节使用一致的编号。
  const byEvidence = new Map(evidence.value.map(item => [item.id, item.chunk_id ? [item.source_id, item.chunk_id, item.selected_number].join('/') : item.source_id])), sources = new Map<string, number>(), result: Record<string, number> = {}
  for (const section of project.value?.document?.sections || []) for (const match of JSON.stringify(section.blocks).matchAll(/\[\[evidence:([0-9a-fA-F-]{36})\]\]/g)) {
    const id = match[1]!.toLowerCase(), source = byEvidence.get(id)
    if (source) { if (!sources.has(source)) sources.set(source, sources.size + 1); result[id] = sources.get(source)! }
  }
  return result
})
// 根据消息中的运行标识查找对应的专家执行记录。
function runFor(message: ChatMessage) { /* 按消息记录的专家运行标识找到对应历史运行。 */ return runs.value.find(run => run.run_id === message.run?.agent_run_id) }
// 从持久消息或其历史数据恢复可读文本，供过去的写作轮次展示。
const historicText = (value: string) => value.replace(/\[\[evidence:[0-9a-fA-F-]{36}\]\]/g, '[引用]')
// 刷新学术专家的可用模型等选项，保留用户正在进行的选择。
async function refreshOptions() {
  if (optionsLoading.value) return
  optionsLoading.value = true; optionsError.value = ''
  try { const value = await manuscriptOptions(props.conversation.agent_key!); if (alive) agentOptions.value = value }
  catch (e) { if (alive) optionsError.value = (e as Error).message }
  finally { if (alive) optionsLoading.value = false }
}
// 切换写作模板，并同步更新相应的字段和任务配置。
function selectTemplate(item: AcademicTemplate) {
  if (project.value || busy.value) return
  selected.value = item; /* 为模板的各输入字段建立空草稿。 */ fields.value = Object.fromEntries(item.fields.map(field => [field.key, ''])); targetLength.value = item.target_length
  // 等待页面更新后聚焦会话输入框。
  void nextTick(() => document.getElementById('chat-input')?.focus())
}
// 将最新项目数据装入页面，更新修订号、材料和文档版本。
function apply(value: AcademicProject | null) {
  project.value = value
  if (value?.state === 'draft' && pendingRun?.body.expected_revision !== value.revision) pendingRun = null
  if (value) {
    // 按冻结的模板版本定位项目引用的模板。
    selected.value = templates.value.find(item => item.version_id === value.template_version_id) || { ...value.template, version_id: value.template_version_id }
    if (!settingsOpen.value) { title.value = value.title; fields.value = { ...value.fields }; targetLength.value = value.target_length }
    // 检查项目携带的运行是否已在历史列表中。
    if (value.run && !runs.value.some(run => run.run_id === value.run!.run_id)) runs.value.push(value.run)
  }
}
// 同步当前会话的项目、消息和执行状态，使刷新页面后仍能恢复写作。
async function refresh() {
  if (fetching) { refreshAgain = true; return }
  fetching = true
  try {
    const [state, history, jobs] = await Promise.all([
      api<{ project: AcademicProject | null }>(`/academic/conversations/${props.conversation.id}`),
      api<Page<ChatMessage>>(`/conversations/${props.conversation.id}/messages?page_size=50`),
      manuscriptHistory(1, props.conversation.id),
    ])
    if (!alive) return
    apply(state.project); runs.value = jobs.items.reverse(); messageTotal.value = history.total
    // 以标识为键建立已有记录索引。
    const merged = new Map(messages.value.map(item => [item.id, item])); /* 将新记录按标识并入，避免同一项出现两次。 */ history.items.forEach(item => merged.set(item.id, item))
    // 按创建时间排序，相同时用标识稳定排序。
    messages.value = [...merged.values()].sort((a, b) => a.created_at.localeCompare(b.created_at) || a.id.localeCompare(b.id))
    if (!restoredWorkspaceRequest && !state.project) {
      const seed = messages.value.find(m => m.run?.workspace_request)
      if (seed && !draft.value && !attachments.value.length) {
        draft.value = seed.content; attachments.value = seed.attachments.filter(f => f.status === 'ready')
      }
      restoredWorkspaceRequest = true
    }
    const key = (state.project?.synthesis.evidence_ids || []).join(',')
    if (project.value && evidenceKey !== key) {
      try { const result = await academicEvidence(project.value.id); if (alive) { evidence.value = result.items; evidenceKey = key } }
      catch (e) {
        if (alive) { evidence.value = []; original.value = null; viewedVersion.value = null; error.value = (e as Error).message }
        if (alive && e instanceof ApiError && [401, 403, 404].includes(e.status)) {
          originalLookupSequence++
          // 个人文件被移除后，对应证据可能无法读取，但项目仍允许编辑。
          const current = await api<{ project: AcademicProject | null }>(`/academic/conversations/${props.conversation.id}`)
          if (alive) apply(current.project)
        }
      }
    }
    useConversationActivity().confirmView(props.conversation.id)
    subscribe(); if (follow) { await nextTick(); end.value?.scrollIntoView({ block: 'end' }) }
  } catch (e) {
    if (alive) {
      if (e instanceof ApiError && [401, 403, 404].includes(e.status)) {
        accessGeneration++; originalLookupSequence++; original.value = null; project.value = null; evidence.value = []; messages.value = []; runs.value = []; viewedVersion.value = null
        editing.value = null; editBase.value = null; outlineBase.value = null; settingsOpen.value = false
        inspectorOpen.value = false; outlineOpen.value = false; sourceOpen.value = false; selected.value = null
        fields.value = {}; title.value = ''; evidenceKey = ''; stream?.abort()
      }
      error.value = (e as Error).message
    }
  }
  finally { fetching = false; if (alive) { loading.value = false; if (refreshAgain) { refreshAgain = false; void refresh() } } }
}
// 订阅指定运行的后续事件，推进界面状态并在适当阶段刷新项目。
function subscribe() {
  if (!active.value) { stream?.abort(); stream = null; streamId = ''; return }
  if (streamId === active.value.run_id) return
  stream?.abort(); stream = new AbortController(); streamId = active.value.run_id; cursor = active.value.event_sequence
  const current = stream
  // 推进事件游标，且只在页面仍有效时刷新项目。
  void readAgentEvents(streamId, cursor, current.signal, event => {
    cursor = event.sequence; if (alive) void refresh()
  }).catch(/* 事件订阅中断时由已有刷新机制继续同步状态。 */ () => {}).finally(/* 仅清理当前订阅对应的标识，避免旧流结束时覆盖新订阅。 */ () => { if (alive && current === stream) streamId = '' })
}
// 向前加载一页会话历史，合并时保留已显示的消息。
async function older() {
  const generation = accessGeneration
  try { const data = await api<Page<ChatMessage>>(`/conversations/${props.conversation.id}/messages?page_size=50&page=${messagePage.value + 1}`); if (!alive || generation !== accessGeneration) return; messagePage.value++; /* 按标识保留已加载的消息以便增量合并。 */ const merged = new Map([...data.items, ...messages.value].map(item => [item.id, item])); messages.value = [...merged.values()]; messageTotal.value = data.total }
  catch (e) { toast.error((e as Error).message) }
}
// 统一控制写作操作的互斥、权限检查和错误提示，结束时恢复可用状态。
async function perform(name: string, work: () => Promise<void>) {
  if (action.value) return
  if (name !== 'stop' && !canWrite.value) { toast.error('当前账号或专家配置不允许写作，请核对专家、技能和文件权限'); return }
  action.value = name; error.value = ''
  try { await work(); if (name !== 'send') pendingRun = null; void useConversationActivity().refresh(); if (alive) { await refresh(); await chats.load() } }
  catch (e) {
    if (alive) {
      if (name === 'send') workspace?.markSubmissionFailed(props.conversation.id)
      error.value = (e as Error).message; toast.error(error.value); await refresh()
    }
  }
  finally { if (alive) action.value = '' }
}
// 复用已绑定的写作项目；首次提交时用当前模板和会话创建，并在必要时恢复已创建的结果。
async function ensureProject(): Promise<AcademicProject> {
  if (project.value) return project.value
  if (!selected.value) throw new Error('请先选择写作模板')
  try {
    const value = await createAcademicProject({ template_version_id: selected.value.version_id, conversation_id: props.conversation.id,
      agent_key: props.conversation.agent_key || undefined, title: title.value.trim() || draft.value.trim().split('\n')[0]?.slice(0, 120) || selected.value.name,
      fields: fields.value, target_length: targetLength.value })
    apply(value); return value
  } catch (e) {
    const data = await api<{ project: AcademicProject | null }>(`/academic/conversations/${props.conversation.id}`)
    if (data.project) { apply(data.project); return data.project }
    throw e
  }
}
// 按命令提交准备、起草、审校或导出运行，绑定项目版本并跟踪后台进度。
async function launch(command: AcademicCommand, text: string, sectionId?: string) {
  if (!modelId.value || unavailable.value) throw new Error('请先选择可用的写作模型')
  const current = project.value!
  const check = await academicPreflight(current.id)
  if (!check.ready) throw new Error(check.issues.join('；'))
  const signature = JSON.stringify([current.id, command, text, sectionId, modelId.value, props.conversation.project_workspace_id, props.conversation.workspace_revision])
  if (!pendingRun || pendingRun.signature !== signature) pendingRun = { signature, body: { expected_revision: current.revision, expected_workspace_revision: props.conversation.workspace_revision ?? 0,
    client_request_id: crypto.randomUUID(), ...permissionFields(props.conversation.id), model_config_id: modelId.value, command, message: text, ...(sectionId ? { section_id: sectionId } : {}) } }
  try {
    await runAcademic(current.id, pendingRun.body)
    if (alive) workspace?.markSubmitted(props.conversation.id)
    pendingRun = null
    void useConversationActivity().refresh()
  }
  catch (e) { if (e instanceof ApiError && e.status >= 400 && e.status < 500) pendingRun = null; throw e }
}
// 将用户草稿作为本次写作请求提交，完成后同步消息和运行状态。
async function send() {
  if (busy.value || uploading.value || !draft.value.trim()) return
  if (!canWrite.value) { toast.error('当前账号或专家配置不允许写作，请核对专家、技能和文件权限'); return }
  if (!selected.value) { toast.info('先选择一个模板，再告诉我你的写作要求'); return }
  // 判断当前模板是否声明了研究问题字段。
  if (!project.value && selected.value.fields.some(field => field.key === 'research_question') && !fields.value.research_question?.trim()) fields.value.research_question = draft.value.trim()
  // 找出仍为空的必填字段，阻止不完整输入进入后续阶段。
  const missing = selected.value.fields.filter(field => field.required && !fields.value[field.key]?.trim())
  if (missing.length) { nextAction.value = 'send'; openSettings(); return }
  const submittedRevision = savedDraft.revision()
  const text = draft.value.trim()
  // 提交前确保项目存在，补入尚未纳入项目的附件并检查材料条件。
  await perform('send', async () => {
    await ensureProject()
    // 筛出尚未作为有效来源加入项目的附件。
    const pending = attachments.value.filter(file => !project.value!.sources.some(source => source.file_id === file.id && source.included))
    if (pending.length) /* 把待加入的附件转换为文件标识。 */ apply(await addAcademicAttachments(project.value!, pending.map(file => file.id)))
    if (pendingMaterial.value) {
      apply(await addAcademicSource(project.value!, { ...pendingMaterial.value, authors: '', year: '', doi: '', evidence_level: 'user_provided' })); pendingMaterial.value = null
    }
    // 核对项目中至少有一个已选来源。
    if (selected.value!.requires_sources && !project.value!.sources.some(source => source.included)) { sourceOpen.value = true; throw new Error('请先添加至少一份原文材料，再发送写作要求') }
    const command = project.value!.outline_confirmed ? (project.value!.document?.complete && rewriteTarget.value !== 'all' ? 'rewrite' : 'compose') : 'prepare'
    await launch(command, text, command === 'rewrite' ? rewriteTarget.value : undefined)
    if (alive) { savedDraft.consume(submittedRevision); follow = true }
  })
}
// 将所选个人文件绑定为项目材料，保存后刷新项目来源。
async function attachFiles() {
  if (busy.value || uploading.value || !attachments.value.length) return
  if (!selected.value) { toast.info('先选择写作模板'); return }
  const files = [...attachments.value]
  // 项目就绪后提交附件绑定，并用返回的项目状态刷新界面。
  await perform('attach', async () => {
    await ensureProject()
    // 只提交本批要绑定的附件标识。
    apply(await addAcademicAttachments(project.value!, files.map(file => file.id)))
    if (alive) /* 从本地待提交列表移除已完成绑定的文件。 */ attachments.value = attachments.value.filter(item => !files.some(file => file.id === item.id))
  })
}
// 从当前草稿或已有问题恢复交接要求，继续依据选定引文准备大纲。
async function prepareHandoff() {
  if (!draft.value.trim()) /* 从历史中查找用户提问，供恢复场景使用。 */ draft.value = messages.value.find(item => item.role === 'user')?.content || '依据已选片段准备提纲'
  await send()
}
// 记录打开设置时的项目版本，用现有字段填充可编辑表单。
function openSettings() {
  settingsBase.value = project.value?.revision || 0
  if (project.value) { title.value = project.value.title; fields.value = { ...project.value.fields }; targetLength.value = project.value.target_length }
  settingsOpen.value = true
}
// 依据打开设置时保存的修订号更新写作参数，避免覆盖他人或后台的新修改。
async function saveSettings() {
  if (project.value) /* 按设置面板打开时的修订号保存，便于服务端拒绝覆盖他人更新。 */ await perform('settings', async () => { apply(await saveAcademicProject(project.value!.id, { expected_revision: settingsBase.value, title: title.value, fields: fields.value, target_length: targetLength.value })); settingsOpen.value = false })
  else settingsOpen.value = false
  if (!settingsOpen.value && nextAction.value === 'send') { nextAction.value = null; void send() }
}
// 检查模板和项目状态，选择创建项目材料或为现有项目打开来源表单。
async function addMaterial() {
  if (!selected.value) { toast.info('请先选择模板'); return }
  if (!project.value) { sourceTitle.value = ''; sourceText.value = ''; materialOpen.value = true }
  else sourceOpen.value = true
}
// 进入参考来源的详细管理入口，供补充或调整材料。
async function advancedSources() {
  // 先确保项目已经建立，再打开添加来源窗口。
  await perform('sources', async () => { await ensureProject(); sourceOpen.value = true })
}
// 提交用户对当前大纲的确认，以当前项目版本推进写作阶段。
async function confirmOutline() {
  const current = project.value
  if (!current || busy.value) return
  await perform('confirm', async () => {
    follow = true
    if (resumeCompose.value) {
      await retryManuscript(resumeCompose.value.run_id)
      return
    }
    if (!current.outline_confirmed) apply(await saveAcademicOutline(current, current.outline as AcademicOutline))
    await launch('compose', '确认当前提纲，请按此提纲撰写正文。')
  })
}
// 复制当前大纲并记录编辑基线版本，打开大纲编辑界面。
function editOutline() { outlineBase.value = JSON.parse(JSON.stringify(project.value)); outlineDraft.value = JSON.parse(JSON.stringify(project.value!.outline)); outlineOpen.value = true }
// 按编辑基线保存修改后的大纲，成功后关闭表单并替换项目状态。
async function saveOutline() { /* 用编辑开始时的项目版本保存大纲，成功后关闭编辑器。 */ await perform('outline', async () => { apply(await saveAcademicOutline(outlineBase.value!, outlineDraft.value)); outlineOpen.value = false }) }
// 对当前文档版本提交验收决定，更新项目的后续可执行操作。
async function accept() { /* 先接受当前正文版本，再为该版本发起导出。 */ await perform('accept', async () => { apply(await acceptAcademicDocument(project.value!)); await launch('export', `接受正文 v${project.value!.document_revision}，请导出此版本。`) }) }
// 从已验收文档重新提交导出运行，继续跟踪生成的交付文件。
async function exportAgain() { /* 为已经接受的正文版本发起导出。 */ await perform('export', () => launch('export', `导出已接受的正文 v${project.value!.document_revision}。`)) }
// 启动面向当前全文的审校，复核证据、逻辑和表述。
async function review() { /* 请求对当前全文的证据、逻辑与表述进行评审。 */ await perform('review', () => launch('review', '请检查当前全文的证据、逻辑与表述。')) }
// 取消当前活动运行，随后按服务端的真实状态更新页面。
async function stop() { if (active.value) /* 向服务端请求停止当前活动的文稿运行。 */ await perform('stop', async () => { await stopManuscript(active.value!.run_id) }) }
// 对失败且可恢复的运行发起重试，从持久检查点继续跟踪进度。
async function retry(run: ManuscriptRun) { /* 针对选中的原运行发起显式重试。 */ await perform('retry', async () => { await retryManuscript(run.run_id) }) }
// 从历史运行及消息还原原始要求，供需要重新执行时使用。
function originalRequest(message: ChatMessage) { /* 按回复关联标识找回原始用户请求。 */ return messages.value.find(item => item.id === message.reply_to_id && item.role === 'user')?.content || '' }
// 旧检查点已不适用时，依据保存的原始要求创建新执行，避免覆盖当前草稿。
async function restart(run: ManuscriptRun, message: ChatMessage) {
  if (busy.value || modelSaving.value || !run.restart_required || !project.value) return
  const text = originalRequest(message), command = run.brief?.command
  if (!text || !command) { toast.info('请先加载原始请求，或在输入框发起新的写作任务'); return }
  // 按选定命令和章节创建后续运行，并在成功后跟踪它。
  await perform('restart', async () => { await launch(command, text, run.brief?.section_id || undefined); follow = true })
}
// 保存当前会话选择的模型，失败时保留先前模型与未发送输入。
async function changeModel(id: string | null) {
  const previous = modelId.value; modelSaving.value = true
  try { await api(`/conversations/${props.conversation.id}/model`, { method: 'PATCH', body: JSON.stringify({ model_config_id: id }) }); if (alive) modelId.value = id }
  catch (e) { if (alive) modelId.value = previous; toast.error((e as Error).message) }
  finally { if (alive) modelSaving.value = false }
}
// 复制指定章节及当前修订号，打开可独立修改的章节草稿。
function editSection(section: AcademicSection) { editBase.value = JSON.parse(JSON.stringify(project.value)); editing.value = JSON.parse(JSON.stringify(section)) }
// 校验并提交章节新版本，成功后关闭编辑器并刷新当前文档。
async function saveSection(section: AcademicSection) { /* 以编辑开始时的版本保存章节，成功后清除编辑状态。 */ await perform('section', async () => { apply(await saveAcademicSection(editBase.value!, section)); editing.value = null }) }
// 按证据标识读取当前项目授权可见的引文与出处，防止旧请求覆盖新选择。
async function showEvidence(id: string) {
  if (!project.value) return
  const request = ++originalLookupSequence
  original.value = null
  try {
    const result = await academicEvidence(project.value.id)
    if (!alive || request !== originalLookupSequence) return
    evidence.value = result.items
    // 检查给定标识是否存在于当前列表。
    if (!result.items.some(item => item.id === id)) return
    selectedEvidence.value = id; inspectorOpen.value = true; inspectTab.value = 'evidence'
    await nextTick(); locateEvidence()
  } catch (e) { if (alive) { toast.error((e as Error).message); await refresh() } }
}
// 从正文引用定位对应的证据条目，方便用户核对来源。
function locateEvidence() { document.getElementById(`academic-evidence-${selectedEvidence.value}`)?.scrollIntoView({ block: 'center' }) }
// 按指定修订号载入历史文档，供回看当时的正文和审校结果。
async function showVersion(revision: number) {
  if (!project.value || versionLoading.value) return
  versionLoading.value = true
  const generation = accessGeneration
  try {
    const value = await academicVersion(project.value.id, revision)
    if (alive && generation === accessGeneration) viewedVersion.value = value
  } catch (e) {
    if (alive) { viewedVersion.value = null; toast.error((e as Error).message); await refresh() }
  }
  finally { if (alive) versionLoading.value = false }
}
// 切换专家前交接当前草稿和附件，交由外层会话决定目标执行界面。
function changeAgent(key: string | null, releaseId?: string) {
  if (busy.value || uploading.value || key === props.conversation.agent_key) return
  if (pendingMaterial.value) { toast.info('请先发送或移除待发送原文资料，再更换或移除专家'); return }
  emit('agent-change', key, draft.value, modelId.value, [...attachments.value], releaseId)
}
// 记录材料排除原因，将来源从当前写作范围移出并刷新项目。
async function excludeSource(source: AcademicProject['sources'][number]) {
  const reason = source.included ? window.prompt('请填写排除原因') : ''
  if (reason === null || (source.included && !reason.trim())) return
  // 切换材料是否纳入项目，并同时保存选择原因。
  await perform('source', async () => { apply(await selectAcademicSource(project.value!, source, !source.included, reason)) })
}
// 根据视口与底部的距离判断是否继续跟随新消息滚动。
function trackScroll() { const el = historyEl.value; if (el) follow = el.scrollHeight - el.scrollTop - el.clientHeight < 120 }
// 页面关闭前若有未提交草稿或正在编辑的内容，请浏览器提示确认。
function leaveWarning(event: BeforeUnloadEvent) { if (draft.value.trim() || editing.value) { event.preventDefault(); event.returnValue = '' } }
// 进入写作页时注册焦点及离页监听，并启动状态同步。
onMounted(async () => {
  window.addEventListener('focus', refresh)
  window.addEventListener('beforeunload', leaveWarning)
  try { const result = await academicTemplates(); if (!alive) return; templates.value = result.items; await refresh() }
  catch (e) { if (alive) { error.value = (e as Error).message; loading.value = false } }
  if (alive) /* 仅在有活动运行时执行定时刷新。 */ poll = setInterval(() => { if (active.value) void refresh() }, 2000)
})
// 离开时停止事件流与轮询，并解除窗口监听。
onUnmounted(() => { alive = false; stream?.abort(); if (poll) clearInterval(poll); window.removeEventListener('focus', refresh); window.removeEventListener('beforeunload', leaveWarning) })
</script>

<template>
  <section class="academic-conversation" :class="{ 'academic-conversation-empty': !agentOptions.agent_retired && !messages.length && !project }" aria-label="学术智能体会话">
    <Teleport defer to="#conversation-header-slot"><header class="academic-conversation-header"><div><span><FilePenLine :size="14" />{{ options.agent_name }}</span><strong>{{ chats.items.find(/* 按会话标识定位当前历史项。 */ item => item.id === conversation.id)?.title || conversation.title }}</strong></div><div><RouterLink v-if="conversation.source_conversation_id" :to="'/chat/' + conversation.source_conversation_id">返回原对话</RouterLink><NButton v-if="project" quaternary size="small" @click="inspectorOpen = true; inspectTab = 'document'"><Files :size="16" />资料与稿件</NButton><NButton quaternary circle aria-label="刷新写作会话" @click="refresh"><RefreshCw :size="16" /></NButton></div></header></Teleport>
    <div ref="historyEl" class="academic-conversation-scroll" @scroll="trackScroll">
      <div v-if="loading" class="academic-chat-loading">正在恢复会话…</div>
      <div v-if="!agentOptions.agent_retired && !messages.length && !project && !loading" class="academic-chat-welcome"><FilePenLine :size="32" :stroke-width="1.4" /><h1>今天，写点什么？</h1><p>选择一份模板，告诉我你的研究问题。<br />我们在这里整理材料、确认提纲，再逐步完成正文。</p></div>
      <div v-if="messages.length || project" class="academic-chat-transcript">
        <NButton v-if="messages.length < messageTotal" text @click="older">加载更早对话</NButton>
        <article v-for="message in messages" :key="message.id" class="academic-chat-message" :class="message.role">
          <template v-if="message.role === 'user'"><div class="academic-chat-user-text">{{ message.content }}</div><div v-if="message.attachments.length" class="academic-chat-attachments"><ArtifactCard v-for="file in message.attachments" :key="file.id" :file="file" /></div></template>
          <template v-else><div class="academic-chat-assistant-label"><FilePenLine :size="17" /><strong>{{ options.agent_name }}</strong><small>{{ message.run?.model_label }} · {{ permissionLabel(message.run?.permission_snapshot) }}</small></div><ExecutionTimeline v-if="runFor(message)" title="写作过程" :status="executionState(runFor(message)!.status)" :status-text="runFor(message)!.status === 'running' ? runFor(message)!.stage_label : statuses[runFor(message)!.status]" :steps="agentExecutionSteps(runFor(message)!)" /><MarkdownReply v-if="message.content" :content="message.content" /><p v-else-if="message.status === 'streaming'" class="academic-chat-waiting">正在整理和写作，离开页面后仍会继续…</p><AgentRecoveryActions v-if="runFor(message)" :run="runFor(message)!" :disabled="busy || modelSaving" :restart-disabled="!canWrite || unavailable || !modelId || !originalRequest(message)" :model-name="models.find(/* 按已选标识查找当前模型。 */ item => item.id === modelId)?.name" :request-text="originalRequest(message)" @retry="retry(runFor(message)!)" @restart="restart(runFor(message)!, message)" /></template><time>{{ formatTime(message.created_at) }}</time>
        </article>
        <section v-if="project?.state === 'awaiting_outline' || (project?.outline_confirmed && (!project.document?.complete || composeStatus || interruptedCompose))" class="academic-chat-stage-card" aria-label="提纲确认">
          <div><BookOpen :size="19" /><strong>{{ project.outline_confirmed ? '提纲已确认' : '先确认这份提纲' }}</strong><span>{{ project.template.name }}</span></div>
          <template v-if="!project.document || !project.outline_confirmed">
            <ol><li v-for="section in (project.outline as AcademicOutline).sections" :key="section.id"><strong>{{ section.heading }}</strong><p>{{ section.purpose }}</p></li></ol>
            <p v-for="gap in (project.outline as AcademicOutline).gaps" :key="gap" class="academic-chat-warning">{{ gap }}</p>
          </template>
          <p v-if="composeStatus" role="status">{{ composeStatus }}</p>
          <p v-else-if="interruptedCompose" class="inline-error" role="alert">{{ interruptedCompose.status === 'cancelled' ? '正文撰写已停止。' : '正文撰写未完成。' }}{{ interruptedCompose.error_message }}</p>
          <NButton v-if="!agentOptions.agent_retired" type="primary" :loading="!!composeStatus" :disabled="busy || !canWrite" @click="confirmOutline">{{ resumeCompose ? '继续撰写正文' : project.outline_confirmed ? '开始撰写正文' : '确认提纲并开始撰写' }}</NButton>
          <NButton v-if="!agentOptions.agent_retired && (!project.document || !project.outline_confirmed)" text :disabled="busy" @click="editOutline">调整提纲</NButton>
        </section>
        <section v-if="project?.document" class="academic-chat-stage-card academic-chat-document-card" aria-label="当前稿件"><div><Files :size="19" /><strong>当前稿件 · v{{ project.document_revision }}</strong><span>{{ stateLabels[project.state] }}</span></div><p v-if="project.document_stale" class="academic-chat-warning">材料或提纲已变化，当前稿件需要重新生成。</p><details v-for="section in project.document.sections" :key="section.id" class="academic-chat-section"><summary>{{ section.heading }}<small v-if="section.locked">已锁定</small></summary><template v-for="(block, index) in section.blocks" :key="index"><p v-if="block.type === 'paragraph'"><AcademicEvidenceText :text="block.text" :numbers="numbering" @evidence="showEvidence" /></p><ul v-else-if="block.type === 'list'"><li v-for="(item, i) in block.items" :key="i"><AcademicEvidenceText :text="item" :numbers="numbering" @evidence="showEvidence" /></li></ul><div v-else class="academic-chat-table"><table><thead><tr><th v-for="(column, c) in block.columns" :key="c">{{ column }}</th></tr></thead><tbody><tr v-for="(row, r) in block.rows" :key="r"><td v-for="(cell, c) in row" :key="c"><AcademicEvidenceText :text="cell" :numbers="numbering" @evidence="showEvidence" /></td></tr></tbody></table></div></template><NButton v-if="!agentOptions.agent_retired" text :disabled="busy" @click="editSection(section)">编辑与锁定章节</NButton></details><p class="academic-chat-warning">{{ project.review.summary }}</p><NButton v-if="!agentOptions.agent_retired" :disabled="busy || !project.document.complete || project.document_stale" @click="review">检查全文</NButton><NButton v-if="!agentOptions.agent_retired && project.accepted_revision !== project.document_revision" type="primary" :disabled="busy || !project.document.complete || project.document_stale" @click="accept">接受此版本并导出</NButton><NButton v-else-if="!agentOptions.agent_retired" :disabled="busy || project.document_stale" @click="exportAgain">重新导出此版本</NButton></section>
        <div v-if="project?.exports.length" class="academic-chat-downloads" aria-label="写作产物"><ArtifactCard v-for="file in project.exports" :key="file.file_id" :file="{ id: file.file_id, name: file.name, size_bytes: file.size_bytes, status: file.available ? 'ready' : 'unavailable' }" :preview-enabled="false" :label="file.format.toUpperCase()" /></div>
        <div ref="end" />
      </div>
    </div>
    <p v-if="error" class="inline-error academic-chat-error" role="alert">{{ error }}</p>
    <div v-if="agentOptions.agent_retired" class="inline-error academic-chat-error" role="status">此专家已下线。<NButton v-if="draft || attachments.length" text :disabled="busy" @click="changeAgent(null)">将草稿带入普通问答</NButton></div>
    <ConversationComposer v-else :allow-draft-while-busy="!loading && !action && !launching" :conversation-id="conversation.id" v-model:draft="draft" v-model:attachments="attachments" :agent="{ name: options.agent_name, key: conversation.agent_key || undefined }" agent-files :scope-key="conversation.id" :model-id="modelId" :models="models" :busy="busy" :generating="!!active" :model-saving="modelSaving" :options-loading="loading || optionsLoading" :options-error="optionsError" :unavailable-model="unavailable" :stopping="action === 'stop'" :placeholder="project?.document ? '继续提出修改意见；可选择修改全文或指定章节…' : '告诉我研究题目、写作目标和需要包含的重点…'" hint="模板、材料、提纲和稿件均保存在本会话。引用与事实请结合原文核对。" :agent-change-disabled-reason="pendingMaterial ? '请先发送或移除待发送原文资料，再更换或移除专家。' : undefined" @save="send" @stop="stop" @agent-settings="openSettings" @agent-change="changeAgent" @agent-remove="changeAgent(null)" @model-change="changeModel" @refresh-models="refreshOptions" @upload-state="uploading = $event">
      <template #context><button v-if="attachments.length" type="button" :disabled="busy || uploading" @click="attachFiles">加入本项目材料</button><button v-if="project?.state === 'draft' && project.sources.some(/* 识别仅移交选中摘录的材料。 */ source => source.scope === 'selected_excerpts')" type="button" :disabled="busy" @click="prepareHandoff">根据选定片段准备提纲</button><div v-if="selected" class="academic-chat-template-chip"><FilePenLine :size="15" /><strong>{{ selected.name }}</strong><span>v{{ selected.version }}</span><button v-if="!project" aria-label="移除写作模板" :disabled="busy" @click="selected = null"><X :size="13" /></button></div><div v-if="pendingMaterial" class="academic-chat-pending-source"><Paperclip :size="14" />{{ pendingMaterial.title }}<button aria-label="移除待提交原文" @click="pendingMaterial = null"><X :size="13" /></button></div></template>
      <template #tools><button type="button" class="academic-chat-tool" :disabled="busy" @click="addMaterial"><BookOpen :size="16" />原文资料<span v-if="project">{{ project.sources.filter(/* 只统计当前已纳入写作的材料。 */ item => item.included).length }}</span></button><NSelect v-if="project?.document" v-model:value="rewriteTarget" class="academic-chat-rewrite-target" :consistent-menu-width="false" :menu-props="{ style: { maxWidth: 'calc(100vw - 24px)' } }" :disabled="busy" :options="[{ value: 'all', label: '修改全文' }, ...project.document.sections.filter(/* 仅允许选择未锁定的章节。 */ item => !item.locked).map(/* 将可修订章节转换为包含章节标题的选择项。 */ item => ({ value: item.id, label: `修改：${item.heading}` }))]" :input-props="{ 'aria-label': '选择修订范围' }" /></template>
    </ConversationComposer>
    <section v-if="!agentOptions.agent_retired && !project && !loading" class="academic-chat-templates" aria-label="写作模板"><div><strong>从模板开始</strong><span>选择后直接在上方描述你的要求</span></div><div class="academic-chat-template-grid"><button v-for="item in choices" :key="item.version_id" :class="{ selected: selected?.version_id === item.version_id }" :disabled="busy" class="academic-chat-template-card" @click="selectTemplate(item)"><div><span>内容模板 · v{{ item.version }}</span><span>Word</span></div><h3>{{ item.name }}</h3><p v-for="section in item.sections.slice(0, 3)" :key="section.id">{{ section.heading }}</p><footer>{{ selected?.version_id === item.version_id ? '已选择' : '使用此模板' }}<Check v-if="selected?.version_id === item.version_id" :size="15" /></footer></button></div></section>
    <NModal v-model:show="settingsOpen" preset="card" title="补充写作信息" :style="{ width: '680px', maxWidth: 'calc(100vw - 24px)' }"><p v-if="!selected">请先在输入区下方选择模板。</p><template v-else><p class="academic-chat-warning">{{ selected.name }} · 这些信息会作为用户提供的事实和要求。填写真实内容，缺少结果时请明确说明。</p><label class="academic-chat-field">稿件题目<NInput v-model:value="title" :maxlength="200" placeholder="可留空，使用首次写作要求作为题目" :input-props="{ 'aria-label': '稿件题目' }" /></label><label v-for="field in selected.fields" :key="field.key" class="academic-chat-field">{{ field.label }}{{ field.required ? ' *' : '' }}<NInput v-model:value="fields[field.key]" type="textarea" :maxlength="field.max_length" :placeholder="field.hint" :autosize="{ minRows: 2, maxRows: 6 }" :input-props="{ 'aria-label': field.label }" /></label><label class="academic-chat-field">目标字数<NInputNumber v-model:value="targetLength" :min="1000" :max="18000" :step="1000" /></label><NButton type="primary" :loading="action === 'settings'" @click="saveSettings">{{ nextAction === 'send' ? '保存并发送' : '保存信息' }}</NButton></template></NModal>
    <NModal v-model:show="materialOpen" preset="card" title="添加原文资料" :style="{ width: '640px', maxWidth: 'calc(100vw - 24px)' }"><label class="academic-chat-field">资料题名<NInput v-model:value="sourceTitle" :maxlength="500" :input-props="{ 'aria-label': '资料题名' }" /></label><label class="academic-chat-field">资料原文<NInput v-model:value="sourceText" type="textarea" :maxlength="100000" :autosize="{ minRows: 7, maxRows: 16 }" :input-props="{ 'aria-label': '资料原文' }" /></label><p class="academic-chat-warning">此处按用户材料记录；也可以通过“＋”上传文件。</p><NButton type="primary" :disabled="!sourceTitle.trim() || !sourceText.trim()" @click="pendingMaterial = { title: sourceTitle, text: sourceText }; materialOpen = false">加入待发送资料</NButton><NButton text @click="materialOpen = false; advancedSources()">选择文件或已授权知识库</NButton></NModal>
    <AcademicSourceDialog v-if="project" v-model:show="sourceOpen" :project="project" @saved="/* 应用服务端回传的项目数据并重新同步。 */ value => { apply(value); void refresh() }" />
    <NModal :show="!!editing" @update:show="/* 章节编辑窗口关闭时清除正在编辑的目标。 */ value => { if (!value) editing = null }" preset="card" title="编辑当前章节" :style="{ width: '840px', maxWidth: 'calc(100vw - 24px)' }"><AcademicSectionEditor v-if="editing" :key="`${editing.id}-${editBase?.document_revision}`" :section="editing" :evidence="evidence" :saving="action === 'section'" @save="saveSection" @cancel="editing = null" /></NModal>
    <NModal v-model:show="outlineOpen" preset="card" title="调整写作提纲" :style="{ width: '720px', maxWidth: 'calc(100vw - 24px)' }"><div v-for="section in outlineDraft.sections" :key="section.id" class="academic-chat-field"><NInput v-model:value="section.heading" :maxlength="160" :input-props="{ 'aria-label': '章节标题' }" /><NInput v-model:value="section.purpose" type="textarea" :maxlength="1000" :input-props="{ 'aria-label': '章节目标' }" /></div><NButton type="primary" :loading="action === 'outline'" @click="saveOutline">保存提纲</NButton></NModal>
    <NModal :show="!!viewedVersion" @update:show="/* 版本查看窗口关闭时清除当前历史版本。 */ value => { if (!value) viewedVersion = null }" preset="card" :title="`稿件历史版本 v${viewedVersion?.revision || ''}`" :style="{ width: '840px', maxWidth: 'calc(100vw - 24px)' }"><template v-if="viewedVersion"><p class="academic-chat-warning">{{ viewedVersion.change_note }} · {{ formatTime(viewedVersion.created_at) }}{{ viewedVersion.accepted_at ? ' · 已接受' : '' }}</p><h2>{{ viewedVersion.document.title }}</h2><section v-for="section in viewedVersion.document.sections" :key="section.id" class="academic-chat-section"><h3>{{ section.heading }}</h3><template v-for="(block, i) in section.blocks" :key="i"><p v-if="block.type === 'paragraph'">{{ historicText(block.text) }}</p><ul v-else-if="block.type === 'list'"><li v-for="(item, index) in block.items" :key="index">{{ historicText(item) }}</li></ul><div v-else class="academic-chat-table"><table><thead><tr><th v-for="(column, c) in block.columns" :key="c">{{ column }}</th></tr></thead><tbody><tr v-for="(row, r) in block.rows" :key="r"><td v-for="(cell, c) in row" :key="c">{{ historicText(cell) }}</td></tr></tbody></table></div></template></section><p class="academic-chat-warning">{{ viewedVersion.review.summary }}</p></template></NModal>
    <NDrawer v-model:show="inspectorOpen" @after-enter="locateEvidence" placement="right" :width="'min(760px, 100vw)'"><NDrawerContent title="本会话的资料与稿件" closable><div class="academic-chat-inspector-tabs"><NButton v-for="tab in [{ key: 'document', label: '稿件与版本' }, { key: 'sources', label: '原文材料' }, { key: 'evidence', label: '证据与审校' }]" :key="tab.key" :type="inspectTab === tab.key ? 'primary' : 'default'" @click="inspectTab = tab.key">{{ tab.label }}</NButton></div><template v-if="project"><template v-if="inspectTab === 'sources'"><NButton v-if="!agentOptions.agent_retired" :disabled="busy" @click="sourceOpen = true">添加材料</NButton><article v-for="source in project.sources" :key="source.id" class="academic-chat-inspector-item"><strong>{{ source.title }}</strong><p>{{ source.included ? '已纳入' : `已排除：${source.exclusion_reason}` }}<template v-if="source.scope === 'selected_excerpts'"> · 选定片段 {{ source.selected_count }} 条 · v{{ source.document_version }}</template> · 书目未联网核验</p><p v-for="coverage in (project.synthesis.source_coverage || []).filter(/* 按来源标识筛选对应证据。 */ item => item.source_id === source.id)" :key="coverage.source_id">使用 {{ coverage.selected_characters }} / {{ coverage.available_characters }} 字符</p><NButton v-if="!agentOptions.agent_retired" text :disabled="busy" @click="excludeSource(source)">{{ source.included ? '排除材料' : '重新纳入' }}</NButton></article></template><template v-else-if="inspectTab === 'evidence'"><p>{{ project.review.summary }}</p><p v-for="(finding, index) in project.review.findings || []" :key="index">{{ finding.message }}</p><article v-for="item in evidence" :id="`academic-evidence-${item.id}`" :key="item.id" class="academic-evidence-card academic-chat-inspector-item" :class="{ 'academic-evidence-selected': selectedEvidence === item.id }"><strong>{{ item.finding }}</strong><blockquote>{{ item.quote }}</blockquote><p>{{ item.source_title }} <template v-if="item.chunk_id">· v{{ item.document_version }} · 片段 {{ item.chunk_id }} </template>· {{ item.locator }}</p><button v-if="item.chunk_id" type="button" @click="inspectOriginal(item)">核对所选原文</button><blockquote v-if="original?.evidenceId === item.id" aria-label="选定片段原文">{{ original.passage.text }}</blockquote><small>{{ evidenceLabels[item.evidence_level] || '指定材料' }} · {{ item.limitation }}</small></article></template><template v-else><p>{{ project.title }} · 当前 v{{ project.document_revision }}</p><div v-for="version in project.versions" :key="version.revision" class="academic-chat-inspector-item"><strong>v{{ version.revision }} · {{ version.change_note }}</strong><span v-if="version.accepted_at"> · 已接受</span><p>{{ formatTime(version.created_at) }}</p><NButton text :loading="versionLoading" @click="showVersion(version.revision)">查看此版本</NButton></div><NButton v-for="file in project.exports" :key="file.file_id" :disabled="!file.available" @click="downloadAttachment({ id: file.file_id, name: file.name, size_bytes: file.size_bytes, status: file.available ? 'ready' : 'unavailable' })">{{ file.name }}</NButton></template></template></NDrawerContent></NDrawer>
  </section>
</template>

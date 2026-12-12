<!-- 在会话中收集文稿需求、选择模型和发起生成，展示执行过程与导出结果。 -->
<script setup lang="ts">
import { permissionLabel } from '../../api/executionPermissions'
import { computed, inject, nextTick, onMounted, onUnmounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { NButton, NForm, NFormItem, NInput, NInputNumber, NModal, NSelect, useMessage } from 'naive-ui'
import { ArrowLeft, FilePenLine, Settings2 } from 'lucide-vue-next'
import ConversationComposer from '../../components/ConversationComposer.vue'
import { useConversationDraft } from '../../composables/useConversationDraft'
import AgentRecoveryActions from '../../components/AgentRecoveryActions.vue'
import MarkdownReply from '../../components/MarkdownReply.vue'
import ExecutionTimeline from '../../components/ExecutionTimeline.vue'
import ArtifactCard from '../../components/ArtifactCard.vue'
import { agentExecutionSteps, executionState } from '../../lib/execution'
import AnswerActions from '../../components/AnswerActions.vue'
import { api, formatTime } from '../../api/client'
import { agentCatalog, generateManuscript, manuscriptDetail, manuscriptHistory, manuscriptOptions, readAgentEvents, retryManuscript, stopManuscript, type AgentDefinition, type AgentEvent, type ManuscriptBrief, type ManuscriptOptions, type ManuscriptRun } from '../../api/agents'
import type { ChatModel, Attachment } from '../../api/conversation'
import type { WorkspaceHost } from '../../api/workspaces'
import { useConversations, type Conversation } from '../../stores/conversations'
import { useConversationActivity } from '../../stores/conversationActivity'

const props = defineProps<{ conversation: Conversation; initialDraft?: string; initialAttachments?: Attachment[]; launching?: boolean }>()
const emit = defineEmits<{ 'agent-change': [key: string | null, draft: string, modelId: string | null, attachments: Attachment[], releaseId?: string] }>()
const router = useRouter(), route = useRoute(), chats = useConversations(), toast = useMessage()
const workspace = inject<WorkspaceHost>('project-workspace')
const agent = ref<AgentDefinition | null>(null), options = ref<ManuscriptOptions | null>(null), runs = ref<ManuscriptRun[]>([])
const draft = ref(props.initialDraft || ''), attachments = ref<Attachment[]>([...(props.initialAttachments || [])]), loading = ref(true), sending = ref(false), error = ref(''), settingsOpen = ref(false)
const savedDraft = useConversationDraft(props.conversation.id, draft, attachments)
// 存在附件时说明当前文稿专家的读取限制及可行操作。
const attachmentNotice = computed(() => attachments.value.some(file => !file.workspace_source_id || file.workspace_source_id !== props.conversation.project_workspace_id)
  ? '当前文稿专家支持从绑定的工作空间选取参考材料。请移除附件后从空间文件重新引用，或切换到支持附件的专家。' : '')
const academicTarget = ref('')
const stopping = ref(false)
const modelId = ref<string | null>(props.conversation.model_config_id), optionsLoading = ref(false), modelSaving = ref(false)
const config = ref({ title: '', kind: 'report', audience: '相关工作负责人', tone: 'formal', target_length: 1800, reference_text: '' })
const notes = ref<Record<string, string>>({}), latest = ref<HTMLElement>(), pages = ref(1), total = ref(0)
/** active: 查找本会话仍排队或运行的任务，历史失败记录不算活动任务。 */
const active = computed(() => runs.value.find(/** 依据服务端持久状态筛选当前任务或阶段，不从界面文本推断完成。 */ r => ['queued', 'running'].includes(r.status)))
/** busy: 合并发送、专家切换和活动任务状态，避免重复创建运行。 */
const busy = computed(() => sending.value || stopping.value || !!props.launching || !!active.value)
/** models: 把专家支持的模型适配给共用输入区，显示参数不包含密钥。 */
const models = computed<ChatModel[]>(() => options.value?.models.map(/** 把持久专家会话记录适配为所需列表或选项，保留稳定标识及真实状态。 */ m => ({ ...m, model_name: m.name, provider: m.provider as 'ollama' | 'api', is_available: true })) || [])
/** unavailable: 确认已选模型是否仍在可用目录中，不悄悄替换失效选择。 */
const unavailable = computed(() => !!modelId.value && !models.value.some(/** 按稳定标识匹配或排除当前目标，避免标题重名造成错选。 */ m => m.id === modelId.value))
// 在会话可编辑且目标确有变化时，把当前草稿与附件移交给新专家。
function changeAgent(key: string | null, releaseId?: string) {
  if (busy.value || loading.value || modelSaving.value || key === props.conversation.agent_key) return
  emit('agent-change', key, draft.value, modelId.value, [...attachments.value], releaseId)
}
const statuses: Record<string, string> = { queued: '等待执行', running: '运行中', completed: '已完成', failed: '未完成', cancelled: '已停止' }
/** displayName: 优先显示当前专家定义名称，旧记录或加载间隙才使用安全回退名称。 */
const displayName = computed(() => agent.value?.name || options.value?.agent_name || runs.value.at(-1)?.agent_name || '文稿生成')
let controller: AbortController | null = null, poll: ReturnType<typeof setInterval> | undefined, reconnect: ReturnType<typeof setTimeout> | undefined
let alive = true, subscribed = '', sequence = 0, pollBusy = false, follow = true, pendingKey = '', pendingId = ''

/** 按运行 ID 合并服务端状态，保留会话内已有文稿与产物引用。 */
function update(run: ManuscriptRun) {
  const index = runs.value.findIndex(/** 按持久运行 ID 匹配任务，事件只能更新其所属运行。 */ r => r.run_id === run.run_id)
  if (index < 0 || runs.value[index]?.status !== run.status) void useConversationActivity().refresh()
  if (index >= 0) runs.value[index] = run
  else runs.value.push(run)
}
/** DOM 更新后仅在仍跟随且组件存活时滚动到底部，避免卸载后操作节点。 */
async function scroll() { await nextTick(); if (follow && alive) latest.value?.scrollIntoView({ block: 'end', behavior: 'auto' }) }
/** 根据用户距底部的距离决定是否跟随，阅读旧结果时不强制跳回最新。 */
function trackScroll(event: Event) { const el = event.target as HTMLElement; follow = el.scrollHeight - el.scrollTop - el.clientHeight < 120 }
/** 读取当前专家的实际可用模型与运行能力，保留明确的失效选择提示。 */
async function refreshModels() {
  optionsLoading.value = true
  try {
    const data = await manuscriptOptions(props.conversation.agent_key || 'manuscript')
    if (alive) options.value = data
  }
  catch (e) { if (alive) error.value = (e as Error).message }
  finally { if (alive) optionsLoading.value = false }
}
/** 分页恢复本会话的文稿任务，加载更早历史时保持已有记录。 */
async function history(older = false) {
  const data = await manuscriptHistory(older ? pages.value + 1 : 1, props.conversation.id)
  if (!alive) return
  total.value = data.total
  runs.value = older ? [...data.items.reverse(), ...runs.value] : data.items.reverse()
  pages.value = older ? pages.value + 1 : 1
}
/** 获取指定运行最新事实，供事件终态或重连后核对正文和产物。 */
async function refreshRun(id: string) {
  const run = await manuscriptDetail(id)
  if (!alive) return
  update(run)
  if (!['queued', 'running'].includes(run.status)) {
    notes.value[id] = ''; controller?.abort(); subscribed = ''
    await chats.load()
  }
  void scroll()
}
/** 应用真实阶段与文本事件，并按序号推进恢复游标，不把心跳当成内容输出。 */
function applyEvent(event: AgentEvent) {
  if (!alive || event.sequence <= sequence) return
  sequence = event.sequence
  const run = runs.value.find(/** 按持久运行 ID 匹配任务，事件只能更新其所属运行。 */ r => r.run_id === event.run_id)
  if (!run) return
  if (event.type === 'status') {
    notes.value[run.run_id] = String(event.data.message || '')
    const stage = String(event.data.stage || '')
    if (stage && stage !== 'queued') {
      run.status = 'running'; run.stage = stage
      const completed = String(event.data.message || '').endsWith('完成')
      for (const step of run.steps || []) if (step.name === stage) step.status = completed ? 'completed' : 'running'
      if (event.data.phase) {
        const step = run.steps?.find(/** 按稳定标识匹配或排除当前目标，避免标题重名造成错选。 */ step => step.name === stage)
        if (step) {
          const history = (step.details.history || []) as Record<string, unknown>[]
          if (!history.some(/** 按事件时间标识检查阶段记录是否已合并，避免恢复订阅重复展示同一过程。 */ entry => entry.at === event.data.at)) history.push(event.data)
          step.details = { ...step.details, history: history.slice(-32), message: event.data.message,
            ...(event.data.skill ? { skill: event.data.skill } : {}) }
        }
      }
    }
  } else if (event.type === 'delta') run.document_markdown = String(event.data.text || '')
  else if (['completed', 'failed', 'cancelled'].includes(event.type)) void refreshRun(run.run_id).catch(/** 将运行刷新失败保存到页面错误状态，等待用户重试或下一次状态核对。 */ e => { error.value = (e as Error).message })
  void scroll()
}
/** 按已有游标订阅运行事件，处理断开恢复并关闭旧订阅，避免多路流重复写入。 */
async function subscribe(run: ManuscriptRun, resume = false) {
  if (!alive) return
  if (reconnect) clearTimeout(reconnect)
  controller?.abort(); controller = new AbortController(); const current = controller
  subscribed = run.run_id
  if (!resume) sequence = run.event_sequence
  try {
    await readAgentEvents(run.run_id, sequence, current.signal, applyEvent)
    if (alive && current === controller) await refreshRun(run.run_id)
  } catch (e) {
    if (!alive || current !== controller || (e as Error).name === 'AbortError') return
    notes.value[run.run_id] = '流程连接已断开，正在恢复…'
  } finally {
    if (alive && current === controller && active.value?.run_id === run.run_id) {
      reconnect = setTimeout(/** 延迟恢复仍活动的运行订阅，组件存活和任务状态满足时才重连。 */ () => { if (alive && active.value) void subscribe(active.value, true) }, 1500)
    }
  }
}
/** 保存专家会话模型选择，失败时恢复原选择，运行中禁止更换。 */
async function changeModel(id: string | null) {
  const previous = modelId.value; modelId.value = id; modelSaving.value = true
  try { await api(`/conversations/${props.conversation.id}/model`, { method: 'PATCH', body: JSON.stringify({ model_config_id: id }) }) }
  catch (e) { modelId.value = previous; toast.error((e as Error).message) }
  finally { modelSaving.value = false }
}
/** 用当前写作设置和草稿提交幂等文稿任务；成功建立运行后才清空已提交输入。 */
async function runAgent() {
  if (busy.value || loading.value || modelSaving.value) return
  if (attachmentNotice.value) { toast.warning(attachmentNotice.value); return }
  if (!draft.value.trim()) return
  if (!options.value?.agent_enabled) { error.value = '当前智能体或关联 Skill 不可用，请联系管理员调整启用状态。'; return }
  if (!options.value.can_create || !options.value.export_ready) { error.value = '请确认智能体、Skill、文件读写权限和 PDF 字体已就绪。'; return }
  if (!modelId.value || unavailable.value) { toast.warning('请先选择可用的对话模型'); return }
  sending.value = true; error.value = ''; follow = true
  const submittedRevision = savedDraft.revision()
  const body: ManuscriptBrief = { ...config.value, title: config.value.title.trim() || draft.value.trim().split('\n')[0].slice(0, 80),
    requirements: draft.value.trim(), model_config_id: modelId.value, conversation_id: props.conversation.id,
    expected_workspace_revision: props.conversation.workspace_revision ?? 0, ...(attachments.value.length ? {workspace_file_ids: attachments.value.map(f=>f.id)} : {}) }
  const key = JSON.stringify(body)
  if (key !== pendingKey || !pendingId) { pendingKey = key; pendingId = crypto.randomUUID() }
  try {
    const run = await generateManuscript({ ...body, client_request_id: pendingId })
    if (!alive) return
    workspace?.markSubmitted(props.conversation.id)
    pendingKey = ''; pendingId = ''; savedDraft.consume(submittedRevision); config.value.title = body.title
    update(run); total.value++; void useConversationActivity().refresh(); void subscribe(run); await chats.load(); void scroll()
  } catch (e) {
    if (alive) { workspace?.markSubmissionFailed(props.conversation.id); error.value = (e as Error).message }
  }
  finally { if (alive) sending.value = false }
}
/** 持久请求运行取消，继续以服务端终态为准保留已完成检查点。 */
async function stop() {
  if (!active.value || stopping.value) return
  const id = active.value.run_id
  stopping.value = true
  try { const current = await stopManuscript(id); if (alive) update(current) }
  catch (e) { if (alive) toast.error((e as Error).message) }
  finally { if (alive) stopping.value = false }
}
/** 请求恢复指定未完成运行并重新订阅，不把前序成果全部丢弃重来。 */
async function retry(run: ManuscriptRun) {
  if (busy.value) return
  sending.value = true
  try { const current = await retryManuscript(run.run_id); if (alive) { update(current); void subscribe(current) } }
  catch (e) { toast.error((e as Error).message) }
  finally { if (alive) sending.value = false }
}
// 按旧文稿的已保存要求重新启动执行，保留尚未提交的新草稿。
async function restart(run: ManuscriptRun) {
  if (busy.value || loading.value || modelSaving.value || !run.restart_required || !options.value?.can_create || !modelId.value || unavailable.value || !run.brief?.requirements) return
  sending.value = true; error.value = ''
  try {
    const brief = run.brief
    const submittedRevision = savedDraft.revision()
  const body: ManuscriptBrief = { title: brief.title || run.title, requirements: brief.requirements,
      kind: brief.kind || 'report', audience: brief.audience || '相关工作负责人', tone: brief.tone || 'formal',
      target_length: brief.target_length || 1800, reference_text: brief.reference_text || '',
      expected_workspace_revision: props.conversation.workspace_revision ?? 0,
      workspace_file_ids: brief.workspace_file_ids, model_config_id: modelId.value, conversation_id: props.conversation.id }
    const key = JSON.stringify(body)
    if (key !== pendingKey || !pendingId) { pendingKey = key; pendingId = crypto.randomUUID() }
    const current = await generateManuscript({ ...body, client_request_id: pendingId })
    if (!alive) return
    pendingKey = ''; pendingId = ''
    update(current); total.value++; void subscribe(current); await chats.load(); void scroll()
  } catch (e) { if (alive) { error.value = (e as Error).message; await history() } }
  finally { if (alive) sending.value = false }
}
onMounted(/** 挂载时恢复当前模块数据并启动状态或日期轮询，卸载路径负责清理计时器。 */ async () => {
  try {
    const [, catalog] = await Promise.all([refreshModels(), agentCatalog(), history()])
    if (!alive) return
    // 按学术提案执行器定位可用专家。
    academicTarget.value = catalog.items.find(item => item.executor_key === 'academic_proposal')?.key || ''
    agent.value = catalog.items.find(/** 按稳定标识匹配或排除当前目标，避免标题重名造成错选。 */ a => a.key === props.conversation.agent_key) || null
    const last = runs.value.at(-1)
    if (last?.brief) { const b = last.brief; config.value = { title: b.title, kind: b.kind, audience: b.audience, tone: b.tone, target_length: b.target_length, reference_text: b.reference_text } }
    const example = Number(route.query.example)
    if (!runs.value.length && !draft.value && route.query.example !== undefined && Number.isInteger(example) && agent.value?.examples[example]) draft.value = agent.value.examples[example]
    if (active.value) void subscribe(active.value)
    useConversationActivity().confirmView(props.conversation.id)
    void scroll()
  } catch (e) { if (alive) error.value = (e as Error).message }
  finally { if (alive) loading.value = false }
  if (!alive) return
  poll = setInterval(/** 只轮询仍活动的持久运行，并以请求代次或忙碌标志防止重复刷新。 */ async () => {
    if (!active.value || pollBusy) return
    pollBusy = true
    try { await refreshRun(active.value.run_id); if (active.value && !subscribed) void subscribe(active.value) }
    catch { /* 保留已有运行，恢复查询失败时不要自动重新提交生成。 */ }
    finally { pollBusy = false }
  }, 3000)
})
onUnmounted(/** 组件卸载时取消所属观察、订阅或计时资源，并阻止旧异步响应继续写入页面。 */ () => { alive = false; controller?.abort(); if (poll) clearInterval(poll); if (reconnect) clearTimeout(reconnect) })
</script>

<template>
  <section class="agent-chat" :class="{ 'chat-start': !options?.agent_retired && !loading && !runs.length && !error }" aria-label="智能体会话">
    <Teleport defer to="#conversation-header-slot"><header class="agent-chat-header"><div><span class="agent-chat-kicker"><FilePenLine :size="15" />{{ displayName }}</span><h1>{{ chats.items.find(/** 按会话 ID 查找当前个人历史记录，不依赖显示标题匹配。 */ c => c.id === conversation.id)?.title || conversation.title }}</h1></div><NButton text @click="router.push('/agents')"><ArrowLeft :size="15" />智能体</NButton></header></Teleport>
    <div class="agent-chat-messages" :aria-busy="loading" @scroll="trackScroll">
      <div v-if="loading" class="agent-chat-loading">正在读取会话…</div>
      <NButton v-if="runs.length < total" class="agent-load-older" text @click="history(true)">加载更早对话</NButton>
      <div v-if="!options?.agent_retired && !loading && !runs.length" class="agent-chat-welcome"><span class="agent-avatar"><FilePenLine :size="37" :stroke-width="1.5" /></span><h2>让一段想法，成为完整文稿</h2><p>告诉我写什么、给谁看，以及需要包含的重点。<br />我会规划提纲、起草和审校，再生成 DOCX 与 PDF。</p></div>
      <article v-for="run in runs" :key="run.run_id" class="agent-chat-turn">
        <div class="agent-user-message"><p>{{ run.brief?.requirements || run.title }}</p><time>{{ formatTime(run.created_at) }}</time></div>
        <div class="agent-assistant-heading"><span class="agent-avatar small"><FilePenLine :size="19" /></span><strong>{{ run.agent_name || displayName }}</strong><span>{{ run.model_name }} · {{ permissionLabel(run.permission_snapshot) }}</span><em :class="run.status">{{ statuses[run.status] }}</em></div>
        <ExecutionTimeline :key="run.run_id" title="运行流程" :status="executionState(run.status)" :status-text="notes[run.run_id] || (['queued', 'running'].includes(run.status) ? run.stage_label : statuses[run.status])" :steps="agentExecutionSteps(run)">
          <p v-if="run.outline" class="agent-outline">提纲：{{ run.outline.sections.join('；') }}</p>
        </ExecutionTimeline>
        <p v-if="['queued', 'running'].includes(run.status)" class="agent-live-note" role="status">{{ notes[run.run_id] || run.stage_label }}<span>离开页面后，任务仍会继续。</span></p>
        <AgentRecoveryActions :run="run" :disabled="busy || loading || modelSaving" :restart-disabled="!options?.can_create || unavailable || !modelId || !run.brief?.requirements" :model-name="models.find(/* 按模型标识查找其展示信息。 */ item => item.id === modelId)?.name" :request-text="run.brief?.requirements" retry-label="重试未完成步骤" @retry="retry(run)" @restart="restart(run)" />
        <MarkdownReply v-if="run.document_markdown" class="agent-chat-document" :content="run.document_markdown" :streaming="run.status === 'running' && run.stage === 'draft'" @rendered="scroll" />
        <details v-if="run.review?.length" class="agent-review"><summary>审校提示（{{ run.review.length }}）</summary><ul><li v-for="(note, i) in run.review" :key="i">{{ note }}</li></ul></details>
        <AnswerActions v-if="run.message_id && run.document_markdown" :conversation-id="conversation.id" :message-id="run.message_id" :content="run.document_markdown" :feedback="run.feedback" :streaming="['queued', 'running'].includes(run.status)" @feedback-change="Object.assign(run, $event)" />
        <div class="agent-chat-artifacts" aria-label="文稿产物"><ArtifactCard v-for="file in run.artifacts" :key="file.file_id" :file="{ id: file.file_id, name: file.name, size_bytes: file.size_bytes, status: file.available ? 'ready' : 'unavailable' }" :preview-enabled="false" :label="`${file.format.toUpperCase()} 文稿`" /></div>
      </article><div ref="latest" />
    </div>
    <div v-if="!options?.agent_retired && !loading && !runs.length && !error && agent?.examples.length" class="agent-chat-suggestions" aria-label="专家示例"><button v-for="example in agent.examples" :key="example" class="agent-chat-example" @click="draft = [draft, example].filter(Boolean).join('\n\n')">{{ example }}</button></div>
    <p v-if="error" role="alert" class="agent-error">{{ error }} <NButton text @click="error = ''; refreshModels()">刷新配置</NButton></p>
    <p v-if="!options?.agent_retired && attachmentNotice" role="status" class="agent-error">{{ attachmentNotice }} <button v-if="academicTarget" type="button" :disabled="busy" @click="changeAgent(academicTarget)">改用学术写作并带入文件</button></p>
    <div v-if="options?.agent_retired" class="agent-error" role="status">此专家已下线。<NButton v-if="draft || attachments.length" text :disabled="busy || loading" @click="changeAgent(null)">将草稿带入普通问答</NButton></div>
    <ConversationComposer v-else :allow-draft-while-busy="!loading && !launching" :conversation-id="conversation.id" v-model:draft="draft" v-model:attachments="attachments" :agent="{ name: displayName, key: conversation.agent_key || undefined }" agent-files :scope-key="conversation.id" :model-id="modelId" :models="models" :busy="busy || loading" :generating="!!active" :model-saving="modelSaving" :options-loading="optionsLoading" :options-error="''" :unavailable-model="unavailable" @agent-change="changeAgent" @agent-remove="changeAgent(null)" @save="runAgent" :stopping="stopping" @stop="stop" @model-change="changeModel" @refresh-models="refreshModels" @agent-settings="settingsOpen = true" />
    <NModal v-model:show="settingsOpen" preset="card" title="文稿写作设置" class="agent-settings-modal" :style="{ width: '620px', maxWidth: 'calc(100vw - 32px)' }"><NForm label-placement="top"><NFormItem label="文稿标题"><NInput v-model:value="config.title" :disabled="busy" placeholder="留空时使用首次问题作为标题" :maxlength="120" :input-props="{ 'aria-label': '文稿标题' }" /></NFormItem><div class="agent-field-pair"><NFormItem label="文稿类型"><NSelect v-model:value="config.kind" :disabled="busy" :options="options?.kinds || []" /></NFormItem><NFormItem label="表达风格"><NSelect v-model:value="config.tone" :disabled="busy" :options="[{value:'formal',label:'正式严谨'},{value:'concise',label:'简洁直接'},{value:'accessible',label:'通俗易读'}]" /></NFormItem></div><div class="agent-field-pair"><NFormItem label="目标读者"><NInput v-model:value="config.audience" :disabled="busy" :maxlength="200" /></NFormItem><NFormItem label="期望字数"><NInputNumber v-model:value="config.target_length" :disabled="busy" :min="300" :max="6000" :step="100" /></NFormItem></div><NFormItem label="参考材料"><NInput v-model:value="config.reference_text" :disabled="busy" type="textarea" :maxlength="12000" :autosize="{ minRows: 4, maxRows: 10 }" placeholder="粘贴事实、数据和原始材料，供文稿写作使用。" :input-props="{ 'aria-label': '参考材料' }" /></NFormItem><p class="agent-detail-footnote">可以从输入栏的工作空间引用项目文件，摘录和输入的参考正文合计最多 12,000 字符。</p><NButton type="primary" @click="settingsOpen = false">完成</NButton></NForm></NModal>
  </section>
</template>

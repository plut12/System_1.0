<!-- 渲染单条会话消息，按角色和状态展示正文、附件、知识引用与执行进度。 -->
<script setup lang="ts">
import { permissionLabel } from '../api/executionPermissions'
import { computed, nextTick, ref } from 'vue'
import { Check, Download, FileText, Layers, ListChecks, MessageCircle, Waves, Clock3, Brain } from 'lucide-vue-next'
import { useMessage } from 'naive-ui'
import { api, formatBytes, formatTime } from '../api/client'
import { downloadAttachment, type AskFileCitation, type Attachment, type ChatMessage, type MessageFeedback } from '../api/conversation'
import { useAuth } from '../stores/auth'
import MarkdownReply from './MarkdownReply.vue'
import AnswerActions from './AnswerActions.vue'
import { exportableReply, transferableReply } from '../lib/toolShortcuts'
import type { CapabilityChoice } from '../api/turnCapabilities'
import TaskRunCard from './TaskRunCard.vue'
import IntegrationSourceReview from './IntegrationSourceReview.vue'
import LinkedAcademicResult from './LinkedAcademicResult.vue'
import type { TaskRun } from '../api/tasks'
import RagSources from './RagSources.vue'
import ExecutionTimeline from './ExecutionTimeline.vue'
import ArtifactCard from './ArtifactCard.vue'
import WorkspaceLinkButton from './WorkspaceLinkButton.vue'
import { chatExecutionSteps, chatStatusLabel, executionState } from '../lib/execution'

const props = defineProps<{ conversationId: string; localExportOnly?: boolean; handoffEnabled?: boolean; academicHandoffEnabled?: boolean; canReuseFiles?: boolean; reuseFilesLabel?: string; message: ChatMessage; canRegenerate: boolean; busy: boolean; elapsedMs?: number; activeFileId?: string; canStop?: boolean; stopping?: boolean; taskTitle?: string }>()
const emit = defineEmits<{ exportDocument: [choice: CapabilityChoice]; refreshSources: []; reuseFiles: [message: ChatMessage]; handoff: [messageId: string, target: 'plan' | 'academic']; regenerate: [userMessageId: string, retryFrom?: string]; stop: []; rendered: []; remember: [message: ChatMessage]; feedbackChange: [id: string, feedback: MessageFeedback]; taskChanged: [value: TaskRun]; previewFile: [file: Attachment] }>()
const auth = useAuth(), toast = useMessage()
const ragSources = ref<InstanceType<typeof RagSources>>()
// 从候选来源中提取允许展示的引用编号。
const citationNumbers = computed(() => (props.message.run?.rag?.candidates || []).map(source => source.n))
/** assistant: 判断是否助手回答，决定采用回答正文或用户消息及附件布局。 */
const assistant = computed(() => props.message.role === 'assistant')
/** statusText: 将真实持久状态及首段内容映射为等待、生成或终态文案。 */
const statusText = computed(() => chatStatusLabel(props.message))
// 将消息运行信息转换为执行时间线。
const steps = computed(() => chatExecutionSteps(props.message))
/** seconds: 将模型毫秒指标转换为秒，缺失指标保持空白而非显示虚构耗时。 */
const seconds = (value?: number) => value === undefined ? '' : `${(value / 1000).toFixed(1)} 秒`
/** 经现有鉴权下载消息附件，错误通过统一提示反馈。 */
async function downloadFile(file: ChatMessage['attachments'][number]) {
  try { await downloadAttachment(file) } catch (e) { toast.error((e as Error).message) }
}
const fileExcerpt = ref<AskFileCitation | null>(null)
const excerptPanel = ref<HTMLElement>()
let lookup = 0
async function downloadOriginal(source: AskFileCitation) {
  try {
    await downloadAttachment({ id: source.file_id, name: source.name },
      `/conversations/${props.conversationId}/messages/${props.message.id}/file-citations/${source.n}/download`)
  } catch (e) { fileExcerpt.value = null; toast.error((e as Error).message); emit('refreshSources') }
}
async function locateFile(n: number) {
  const current = ++lookup
  fileExcerpt.value = null
  try {
    const source = await api<AskFileCitation>(`/conversations/${props.conversationId}/messages/${props.message.id}/file-citations/${n}`)
    if (current === lookup && props.message.run?.file_sources) {
      fileExcerpt.value = source
      await nextTick()
      excerptPanel.value?.scrollIntoView({ block: 'nearest' })
    }
  } catch (e) { toast.error((e as Error).message); emit('refreshSources') }
}
</script>

<template>
  <article class="message-item" :class="assistant ? 'assistant-message' : 'user-message'" :aria-label="assistant ? '助手回答' : '我的消息'">
    <span class="message-avatar"><Waves v-if="assistant" :size="19" /><template v-else>我</template></span>
    <div class="message-body">
      <div class="message-meta"><span class="message-author">{{ assistant ? '助手' : auth.user?.display_name }}</span><time :datetime="message.created_at">{{ formatTime(message.created_at) }}</time><span v-if="!assistant"><Check :size="12" /> 已保存</span></div>
      <button v-if="!assistant && canReuseFiles && message.attachments.some(file => file.status === 'ready')" type="button" class="message-action-button"
        :disabled="busy" @click="emit('reuseFiles', message)">{{ reuseFilesLabel || '用这些附件重新拟定任务' }}</button>
      <template v-if="assistant">
        <div v-if="message.run?.integration?.mode === 'live' && message.run.integration.service === 'github'" class="live-repository">
          GitHub · {{ message.run.integration.resource }} · 本次任务只读
        </div>
        <IntegrationSourceReview v-else-if="message.run?.integration" :key="message.run.integration.id"
          :cli="message.run.integration.service === 'feishu' && message.run.integration.action?.startsWith('lark-')"
          :source-id="message.run.integration.id" @expired="emit('refreshSources')" />
        <LinkedAcademicResult v-if="message.run?.capability?.workspace_id" :key="message.run.capability.workspace_id" :id="message.run.capability.workspace_id" />
        <TaskRunCard v-else-if="message.run?.task_run_id" :run-id="message.run.task_run_id" :title="message.run.capability?.name || taskTitle" :active-file-id="activeFileId" @changed="emit('taskChanged', $event)" @preview="emit('previewFile', $event)" />
        <template v-if="!message.run?.task_run_id">
        <div v-if="message.run?.mode" class="answer-mode"><ListChecks v-if="message.run.mode.key === 'plan'" :size="14" /><MessageCircle v-else :size="14" /><span>{{ message.run.mode.name }}</span><small v-if="message.run.mode.key === 'plan'">方案规划</small></div>
        <div v-if="message.run?.skill" class="answer-skill"><Layers :size="14" /><strong>{{ message.run.skill.name }}</strong><span>{{ message.run.skill.release_no ? '发布 v' + message.run.skill.release_no : 'v' + message.run.skill.version }}</span><span>{{ message.run?.mode?.key === 'plan' ? '使用技能规划' : message.status === 'streaming' ? '正在按技能执行' : message.status === 'complete' ? '已按技能完成' : '本次使用的 Skill' }}</span></div>
        <ExecutionTimeline :key="message.id" :status="executionState(message.status)" :status-text="statusText" :steps="steps"
          :elapsed-ms="message.status === 'streaming' ? canStop ? elapsedMs : undefined : message.run?.latency_ms"
          :can-stop="canStop" :busy="stopping" :active-file-id="activeFileId" @stop="emit('stop')" @preview="emit('previewFile', $event)" />
        </template>
        <MarkdownReply v-if="message.content" :content="message.content" :streaming="message.status === 'streaming'" :citation-numbers="citationNumbers" :file-citation-numbers="message.run?.file_sources?.citations.map(s => s.n)" @file-citation="locateFile" @citation="ragSources?.openCitation($event)" @rendered="emit('rendered')" />
        <template v-if="message.status === 'complete' && message.run?.rag?.citations?.length && auth.can('agents:use') && auth.can('rag:read') && auth.can('files:write') && auth.can('files:read')">
          <button v-if="handoffEnabled" type="button" class="message-action-button" :disabled="busy" @click="emit('handoff', message.id, 'plan')">用这些依据生成规划报告</button>
          <button v-if="academicHandoffEnabled && auth.can('skills:use')" type="button" class="message-action-button" :disabled="busy" @click="emit('handoff', message.id, 'academic')">用这些依据开始学术写作</button>
        </template>
        <section v-if="message.run?.file_sources" aria-label="附件依据" class="ask-file-sources">
          <details><summary>附件读取范围</summary><p v-for="file in message.run.file_sources.coverage" :key="file.file_id">
            {{ file.name }} · {{ file.selected === file.total ? '全部已解析文本' : '部分摘录' }} · {{ file.selected }}/{{ file.total }} 字符
            <small v-for="(range, i) in file.ranges" :key="i" class="ask-file-range">{{ range.locator }} · 第 {{ range.offset + 1 }}–{{ range.offset + range.length }} 字符</small>
          </p></details>
          <button v-for="source in message.run.file_sources.citations" :key="source.n" type="button" class="message-action-button" @click="locateFile(source.n)">
            [F{{ source.n }}] {{ source.name }} · {{ source.locator }}<template v-if="source.page && !source.locator.includes('页')"> · 第 {{ source.page }} 页</template>
          </button>
          <div v-if="fileExcerpt" ref="excerptPanel"><strong>[F{{ fileExcerpt.n }}] {{ fileExcerpt.name }} · {{ fileExcerpt.locator }}</strong><blockquote>{{ fileExcerpt.text }}</blockquote><button type="button" class="message-action-button"
            @click="downloadOriginal(fileExcerpt)">下载原文件</button></div>
        </section>
        <RagSources v-if="message.run?.rag" ref="ragSources" :report="message.run.rag" :content="message.content" :streaming="message.status === 'streaming'" />
        <div v-if="message.attachments?.length" class="message-attachments assistant-attachments" aria-label="回答附件"><ArtifactCard v-for="file in message.attachments" :key="file.id" :file="file" :active="activeFileId === file.id" @preview="emit('previewFile', $event)" /></div>
        <div v-if="message.status === 'streaming' && !message.content && !message.run?.task_run_id" class="answer-waiting" role="status">{{ statusText }}<span>收到首段内容后会直接显示在这里。</span></div>
        <p v-if="message.status === 'failed' && !message.run?.task_run_id" class="answer-error" role="alert">{{ message.run?.error_message || '本次回答未能完成，可以重新生成。' }}</p>
        <p v-if="message.status === 'cancelled' && !message.run?.task_run_id" class="answer-stopped">已停止生成<template v-if="message.content">，已保留部分回答</template>。</p>
        <p v-if="message.run?.finish_reason === 'length' || message.run?.finish_reason === 'limit'" class="answer-stopped">回答已达到当前模型的最大输出长度。</p>
        <div class="answer-footer">
        <AnswerActions :document-export="!localExportOnly && auth.can('agents:use') && auth.can('chat:use') && exportableReply(message)"
          :transferable="auth.can('agents:use') && auth.can('chat:use') && transferableReply(message)"
          :source-service="message.run?.integration?.service"
          :evidence-report="handoffEnabled && !!message.run?.rag?.citations?.length && auth.can('agents:use') && auth.can('rag:read') && auth.can('files:write') && auth.can('files:read')"
          @export-document="emit('exportDocument', $event)" @report="emit('handoff', message.id, 'plan')"
          :conversation-id="conversationId" :message-id="message.id" :content="message.content" :output-tokens="message.run?.task_run_id || message.run?.agent_run_id ? undefined : message.run?.diagnostics?.output_tokens" :feedback="message.feedback" :streaming="message.status === 'streaming'" :can-regenerate="canRegenerate && !!message.reply_to_id" :busy="busy" @regenerate="message.reply_to_id && emit('regenerate', message.reply_to_id, message.run?.skill?.release_id ? message.id : undefined)" @feedback-change="emit('feedbackChange', message.id, $event)" />
        <div v-if="message.status !== 'streaming'" class="answer-metrics"><Clock3 :size="12" /><span v-if="message.run?.latency_ms !== undefined">总用时 {{ seconds(message.run.latency_ms) }}</span><span v-if="message.run?.diagnostics?.generation_ms !== undefined">模型生成 {{ seconds(message.run.diagnostics.generation_ms) }}</span><span>{{ message.run?.model_label || message.run?.model_name }}</span><span v-if="message.run?.permission_snapshot">{{ permissionLabel(message.run.permission_snapshot) }}</span><time :datetime="message.created_at">{{ formatTime(message.created_at) }}</time></div>
        </div>
      </template>
      <template v-else><p v-if="message.content" class="user-message-text"><span v-if="message.run?.skill" class="sent-skill" aria-label="本条技能"><Layers :size="13" />{{ message.run.skill.name }}<small>{{ message.run.skill.release_no ? '发布 v' + message.run.skill.release_no : 'v' + message.run.skill.version }}</small></span>{{ message.content }}</p><div v-if="message.attachments?.length" class="message-attachments"><div v-for="file in message.attachments" :key="file.id" class="workspace-message-attachment"><button type="button" class="message-attachment" :disabled="file.status !== 'ready' || !auth.can('files:read')" :aria-label="`下载附件 ${file.name}`" @click="downloadFile(file)"><FileText :size="21" /><span><strong>{{ file.name }}</strong><small>{{ file.status === 'ready' ? formatBytes(file.size_bytes) : '附件当前不可用' }}</small></span><Download :size="15" /></button><WorkspaceLinkButton :file="file"/></div></div><time class="user-message-time" :datetime="message.created_at">{{ formatTime(message.created_at) }}</time><button v-if="canRegenerate && !message.attachments?.length" type="button" class="answer-prompt" :disabled="busy" @click="emit('regenerate', message.id)"><Waves :size="14" />生成回答</button><button v-if="message.content && auth.can('memory:manage_self')" type="button" class="memory-message-action" :disabled="busy" aria-label="记住这条消息" @click="emit('remember', message)"><Brain :size="13" />记住</button></template>
    </div>
  </article>
</template>

<style scoped>
.live-repository{width:fit-content;padding:4px 9px;margin-bottom:6px;border-radius:7px;background:var(--accent-soft);color:var(--accent);font-size:13px;overflow-wrap:anywhere}
.sent-skill{display:inline-flex;align-items:center;gap:5px;vertical-align:baseline;margin-inline-end:8px;padding:1px 7px;border-radius:6px;background:var(--accent-soft);color:var(--accent);font-size:13px}.sent-skill small{font-size:11px}
.workspace-message-attachment { display:flex; align-items:center; gap:4px; max-width:100% }
.workspace-message-attachment .message-attachment { min-width:0 }
.ask-file-range { display: block; color: var(--text-muted); }
.ask-file-sources blockquote { white-space: pre-wrap; overflow-wrap: anywhere; }
.assistant-attachments{margin-top:18px}.assistant-attachment{display:flex;align-items:stretch;max-width:100%;min-width:0;gap:4px}.assistant-attachment>.message-attachment{flex:1;min-width:0}.assistant-attachment>.icon-button{flex-shrink:0;align-self:center}
</style>

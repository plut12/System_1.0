<!-- 为回答提供复制、导出、评价和分享操作，并反馈操作结果。 -->
<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { NButton, NInput, NModal, useMessage } from 'naive-ui'
import { Copy, Download, RefreshCw, Share2, ThumbsDown, ThumbsUp } from 'lucide-vue-next'
import { setMessageFeedback, type MessageFeedback, type MessageReaction } from '../api/conversation'
import MessageActionButton from './MessageActionButton.vue'
import AnswerStatistics from './AnswerStatistics.vue'
import ReplyExportDialog from './ReplyExportDialog.vue'
import IntegrationWrite from './IntegrationWrite.vue'
import { draftKey, replyWrite } from '../lib/conversationDrafts'
import { useAuth } from '../stores/auth'
import type { CapabilityChoice } from '../api/turnCapabilities'

const props = defineProps<{ conversationId: string; messageId: string; content: string; feedback?: MessageReaction | null;
  documentExport?: boolean; evidenceReport?: boolean; transferable?: boolean; sourceService?: string
  streaming?: boolean; canRegenerate?: boolean; busy?: boolean; outputTokens?: number }>()
const emit = defineEmits<{ regenerate: []; feedbackChange: [feedback: MessageFeedback]; exportDocument: [choice: CapabilityChoice]; report: [] }>()
const exportOpen = ref(false)
const writeOpen = ref(false)
const auth = useAuth()
const suggestion = computed(() => auth.user && props.transferable
  ? replyWrite(draftKey(auth.user.org.id, auth.user.membership_id, props.conversationId), props.messageId) : undefined)
const toast = useMessage(), saving = ref(false), reaction = ref(props.feedback ?? null), shareOpen = ref(false)
let alive = true
onUnmounted(/** 组件卸载时取消所属观察、订阅或计时资源，并阻止旧异步响应继续写入页面。 */ () => { alive = false })
watch(/** 明确声明本监听器的响应式来源，只跟踪相关字段而非整个表单或路由对象。 */ () => [props.messageId, props.feedback] as const, /** 消息或服务端评价变化时同步本地按钮状态，避免沿用上一条回答的反馈。 */ () => { reaction.value = props.feedback ?? null })
/** nativeShare: 检测浏览器原生分享支持，决定直接分享或展示复制面板。 */
const nativeShare = computed(() => typeof navigator.share === 'function')
/** 复制当前回答原文，浏览器拒绝剪贴板访问时提供明确反馈。 */
async function copy(shared = false) {
  try { await navigator.clipboard.writeText(props.content); toast.success(shared ? '分享内容已复制' : '回答已复制') }
  catch { toast.error('复制失败，请手动选择回答内容') }
}
/** 在本地生成当前回答的 Markdown 下载，及时释放临时对象 URL。 */
function exportReply() {
  const url = URL.createObjectURL(new Blob([props.content], { type: 'text/markdown;charset=utf-8' }))
  const link = document.createElement('a')
  link.href = url; link.download = `回答-${props.messageId.slice(0, 8)}.md`; link.click()
  setTimeout(/** 下载已触发后释放临时 Blob URL，避免重复下载累积浏览器内存。 */ () => URL.revokeObjectURL(url), 1000)
}
/** 防止重复提交地保存或取消评价，只有接口成功后才更新展示状态。 */
async function rate(value: MessageReaction) {
  if (saving.value || props.streaming) return
  const id = props.messageId
  saving.value = true
  try {
    const result = await setMessageFeedback(props.conversationId, id, reaction.value === value ? null : value)
    if (!alive || props.messageId !== id) return
    reaction.value = result.feedback; emit('feedbackChange', result)
  } catch (e) { if (alive) toast.error((e as Error).message || '评价保存失败，请重试') }
  finally { if (alive) saving.value = false }
}
/** 优先使用浏览器分享能力，不支持时展示可复制内容，保留用户对外发送的控制。 */
async function share() {
  try { await navigator.share({ title: '分享回答', text: props.content }) }
  catch (e) { if ((e as Error).name !== 'AbortError') toast.error('系统分享未完成，可复制分享内容') }
}
</script>

<template>
  <div class="answer-actions" role="group" aria-label="回答操作">
    <template v-if="content">
      <MessageActionButton label="复制" @click="copy()"><Copy :size="16" /></MessageActionButton>
      <MessageActionButton label="导出" :disabled="streaming" @click="exportOpen = true"><Download :size="16" /></MessageActionButton>
      <MessageActionButton label="点赞" :pressed="reaction === 'like'" :disabled="saving || streaming" @click="rate('like')"><ThumbsUp :size="16" /></MessageActionButton>
      <MessageActionButton label="点踩" :pressed="reaction === 'dislike'" :disabled="saving || streaming" @click="rate('dislike')"><ThumbsDown :size="16" /></MessageActionButton>
    </template>
    <MessageActionButton v-if="canRegenerate && !streaming" label="重新生成" :disabled="busy" @click="emit('regenerate')"><RefreshCw :size="16" /></MessageActionButton>
    <MessageActionButton v-if="content" label="分享" :disabled="streaming" @click="shareOpen = true"><Share2 :size="16" /></MessageActionButton>
    <NButton v-if="suggestion" size="small" :disabled="busy" @click="writeOpen = true">
      {{ suggestion.action === 'send_self' ? '预览飞书消息' : '填写飞书多维表格' }}
    </NButton>
    <NButton v-else-if="transferable && sourceService" size="small" :disabled="busy" @click="writeOpen = true">登记或发送</NButton>
  </div>
  <ReplyExportDialog v-if="exportOpen" :key="messageId" :message-id="messageId" :content="content"
    :can-export="documentExport" :evidence-report="evidenceReport" :busy="busy"
    @close="exportOpen = false" @download="exportReply" @report="emit('report')" @submit="emit('exportDocument', $event)" />
  <AnswerStatistics v-if="content && !streaming" :content="content" :output-tokens="outputTokens" />
  <IntegrationWrite v-if="transferable && writeOpen" :key="messageId" :message-id="messageId" :content="content"
    :source-service="sourceService" :suggestion="suggestion" @close="writeOpen = false" />
  <NModal v-model:show="shareOpen" preset="card" title="分享回答" class="form-modal answer-share-modal" :style="{ width: '620px' }">
    <NInput :value="content" type="textarea" readonly :autosize="{ minRows: 5, maxRows: 14 }" :input-props="{ 'aria-label': '分享内容' }" />
    <div class="modal-actions"><NButton @click="shareOpen = false">关闭</NButton>
      <NButton v-if="transferable" :disabled="busy" @click="shareOpen = false; writeOpen = true">通过连接器登记或发送</NButton>
      <NButton v-if="nativeShare" @click="share">系统分享</NButton><NButton type="primary" @click="copy(true)">复制分享内容</NButton>
    </div>
  </NModal>
</template>

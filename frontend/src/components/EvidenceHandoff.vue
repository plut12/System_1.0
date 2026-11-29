<!-- 在回答中选择证据片段，提交给规划或学术写作，并通过交接记录打开目标会话。 -->
<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { NButton, NInput, NModal, useMessage } from 'naive-ui'
import { api, ApiError, currentAuthGeneration } from '../api/client'
import type { ChatMessage } from '../api/conversation'
import { academicTemplates, type AcademicTemplate } from '../api/academic'
import { useConversations } from '../stores/conversations'

const props = defineProps<{ target: 'academic' | 'plan'; conversationId: string; initialMessage: string; messages: ChatMessage[] }>()
const emit = defineEmits<{ close: [] }>()
const router = useRouter(), chats = useConversations(), toast = useMessage()
// 只列出已完成回答中有实际引用的证据，并保留消息与分块的对应关系。
const choices = computed(() => props.messages.filter(m => m.role === 'assistant' && m.status === 'complete')
  .flatMap(/* 展开每个回答实际引用的来源。 */ m => (m.run?.rag?.citations || []).map(/* 将消息和分块标识组合为可区分同一来源多处引用的选择键。 */ source => ({
    source, message: m.id, key: m.id + '/' + source.chunk_id,
  }))))
// 定位最初打开移交面板的那条回答。
const selected = ref(choices.value.filter(x => x.message === props.initialMessage).slice(0, 8).map(x => x.key))
const content = ref('请根据所选资料撰写分析报告，逐项说明结论、出处与适用条件。')
const format = ref('docx'), busy = ref(false), error = ref(''), recovered = ref('')
const academic = props.target === 'academic'
const templates = ref<AcademicTemplate[]>([]), templateId = ref('')
const storageKey = (academic ? 'pending-evidence-academic/' : 'pending-evidence-report/') + props.conversationId
// 有已选证据和非空要求时才可提交，学术移交还需选定模板。
const ready = computed(() => !!selected.value.length && !!content.value.trim() && (!academic || !!templateId.value))
const generation = currentAuthGeneration()
let alive = true
// 卸载后使仍在等待的请求失去更新面板的资格。
onUnmounted(() => { alive = false })
// 核对组件仍挂载且登录代次未变，防止旧身份的交接请求更新当前页面。
const current = () => alive && generation === currentAuthGeneration()
type Receipt = { conversation_id: string }
type Pending = { digest: string; id: string }
let lastAttempt: Pending | null = null
// 读取与当前交接匹配的待处理回执，用于恢复中断的提交。
function pending(): Pending | null {
  try {
    const raw = sessionStorage.getItem(storageKey)
    if (raw) {
      const saved = JSON.parse(raw)
      if (typeof saved?.id === 'string' && typeof saved?.digest === 'string') return saved
    }
  } catch { /* 会话存储可能被禁用，同一页面仍可重试。 */ }
  return lastAttempt
}
// 保存待处理交接的信息，使返回页面后能够继续定位同一请求。
function remember(attempt: Pending | null) {
  lastAttempt = attempt
  try {
    if (attempt) sessionStorage.setItem(storageKey, JSON.stringify(attempt))
    else sessionStorage.removeItem(storageKey)
  } catch { /* 同一页面重试时仍可读取 lastAttempt。 */ }
}
// 学术移交打开后加载可用模板，并优先选中海工报告模板。
onMounted(async () => {
  if (academic) {
    try {
      const result = await academicTemplates()
      if (!current()) return
      // 剔除当前不可用的学术模板。
      templates.value = result.items.filter(item => item.available)
      // 优先查找海工报告模板。
      templateId.value = (templates.value.find(item => item.key === 'marine-report') || templates.value[0])?.version_id || ''
      if (!templateId.value) error.value = '当前没有可用的写作模板'
    } catch (e) { if (current()) error.value = (e as Error).message }
  }
  const previous = pending()
  if (!previous) return
  try {
    const result = await api<Receipt>(`/conversations/${props.conversationId}/handoffs/${previous.id}`)
    if (current()) recovered.value = result.conversation_id
  } catch (e) { if (current() && !(e instanceof ApiError && e.status === 404)) error.value = (e as Error).message }
})
// 打开已创建或已恢复的目标会话。
async function openTarget(id: string) {
  await router.push('/chat/' + id)
  remember(null)
  // 移交已完成，侧栏会话清单刷新失败时也无需再次创建目标会话。
  void chats.load().catch(() => {})
}
// 先固定所选引文和交接目标，再尝试恢复或提交同一请求，成功后导航到目标会话。
async function submit() {
  if (busy.value || !ready.value) return
  busy.value = true
  error.value = ''
  try {
    // 仅提交用户当前勾选的引用。
    const citations = choices.value.filter(item => selected.value.includes(item.key))
      .map(/* 构造服务端要求的消息标识与分块标识对。 */ item => ({ message_id: item.message, chunk_id: item.source.chunk_id }))
    const body = { target: props.target, content: content.value.trim(), citations,
      ...(academic ? { template_version_id: templateId.value } : { format: format.value }) }
    const bytes = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(JSON.stringify(body)))
    if (!current()) return
    // 将摘要字节补齐为两位十六进制字符。
    const digest = Array.from(new Uint8Array(bytes), x => x.toString(16).padStart(2, '0')).join('')
    const old = pending(), id = old?.digest === digest ? old.id : crypto.randomUUID()
    remember({ id, digest })
    const result = await api<Receipt>(`/conversations/${props.conversationId}/handoffs`, {
      method: 'POST', body: JSON.stringify({ ...body, client_request_id: id }),
    })
    if (current()) { toast.success(academic ? '已创建带选定片段的写作项目' : '已将所选引文交给规划报告'); await openTarget(result.conversation_id) }
  } catch (e) { if (current()) error.value = (e as Error).message }
  finally { if (current()) busy.value = false }
}
</script>

<template>
  <NModal :show="true" preset="card" :title="academic ? '用知识引文开始学术写作' : '用知识引文生成规划报告'" :style="{ width: 'min(640px, 94vw)' }"
    :mask-closable="!busy" :closable="!busy" @update:show="/* 弹层关闭时通知父组件结束移交。 */ show => { if (!show) emit('close') }">
    <p>选择本次可使用的原文（最多 8 条）。{{ academic ? '创建后可补充模板字段并准备提纲。' : '确认计划后读取材料。' }}</p>
    <div class="source-list">
      <label v-for="item in choices" :key="item.key">
        <input v-model="selected" type="checkbox" :value="item.key" :disabled="busy || (!selected.includes(item.key) && selected.length >= 8)" />
        <span><strong>{{ item.source.filename }}</strong> · v{{ item.source.document_version }} · {{ item.source.locator || item.source.chapter_path || '正文' }}
          <small v-if="item.source.page">第 {{ item.source.page }} 页</small><blockquote>{{ item.source.text }}</blockquote></span>
      </label>
    </div>
    <label>报告要求<NInput v-model:value="content" type="textarea" :disabled="busy" :maxlength="6000" /></label>
    <label v-if="academic">写作模板 <select v-model="templateId" :disabled="busy"><option v-for="item in templates" :key="item.version_id" :value="item.version_id">{{ item.name }} · v{{ item.version }}</option></select></label>
    <label v-else>导出格式 <select v-model="format" :disabled="busy"><option value="docx">Word</option><option value="pdf">PDF</option></select></label>
    <p v-if="error" role="alert">{{ error }}</p>
    <template #footer><NButton v-if="recovered" @click="openTarget(recovered)">{{ academic ? '打开上次已创建的写作项目' : '打开上次已创建的报告' }}</NButton>
      <NButton type="primary" :loading="busy" :disabled="!ready" @click="submit">{{ academic ? '创建写作项目' : '创建规划报告' }}</NButton></template>
  </NModal>
</template>

<style scoped>
.source-list { max-height: 36vh; overflow-y: auto; margin-bottom: 1rem }
.source-list label { display: flex; align-items: flex-start; gap: .5rem; margin: .5rem 0 }
.source-list blockquote { white-space: pre-wrap; margin: .25rem 0 .75rem }
</style>

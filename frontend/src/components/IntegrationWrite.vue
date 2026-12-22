<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { NButton, NModal } from 'naive-ui'
import { ApiError, formatTime } from '../api/client'
import { effectLabel, listIntegrations, type Integration } from '../api/integrations'
import { confirmWrite, getWrite, previewWrite, writeStatus, type WriteOperation, type WritePreview } from '../api/integrationWrites'
import { textLength } from '../lib/textLength'
import type { FeishuWrite } from '../lib/conversationDrafts'
import { feishuWrite } from '../lib/connectorCatalog'
import { validRecord, validTableLink } from '../lib/feishuConnector'
import IntegrationHistory from './IntegrationHistory.vue'
import IntegrationConnect from './IntegrationConnect.vue'

const props = defineProps<{ messageId: string; content: string; sourceService?: string; suggestion?: FeishuWrite }>()
const emit = defineEmits<{ close: [] }>()
const services = ref<Integration[]>([]), serviceId = ref(''), actionKey = ref('')
const service = computed(() => services.value.find(s => s.id === serviceId.value))
const account = computed(() => service.value?.connection)
const action = computed(() => service.value?.actions.find(a => a.key === actionKey.value))
const target = ref(''), content = ref(''), original = ref<HTMLTextAreaElement>()
const busy = ref(false), loadFailed = ref(false), error = ref('')
const preview = ref<WritePreview>(), result = ref<WriteOperation>()
const submitted = ref(false)
const length = computed(() => textLength(content.value))
const feishu = computed(() => service.value && action.value && feishuWrite(service.value, action.value))
const supplement = ref(false)
const sendGrant = computed(() => {
  const connection = account.value
  if (feishu.value === 'send_self' && connection?.missing_send_scopes?.length)
    return { connection_id: connection.id, scopes: connection.missing_send_scopes }
})
const validTarget = computed(() => feishu.value === 'send_self' ? target.value === 'self'
  : feishu.value === 'append_record' ? validTableLink(target.value) : /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/.test(target.value))
const validRow = computed(() => feishu.value !== 'append_record' || validRecord(content.value))
const valid = computed(() => !!action.value && !sendGrant.value && account.value?.status === 'connected'
  && validTarget.value && !!content.value.trim() && length.value <= 16000 && validRow.value)
watch(serviceId, () => { actionKey.value = ''; target.value = ''; error.value = '' }, { flush: 'sync' })
watch(actionKey, () => {
  target.value = feishu.value === 'send_self' ? 'self' : ''
}, { flush: 'sync' })
watch(() => props.content, () => { if (!submitted.value) emit('close') })
async function load(preserve = false) {
  busy.value = true
  loadFailed.value = false
  try {
    const data = await listIntegrations()
    services.value = data.items.flatMap(s => {
      const actions = s.actions.filter(a => a.effect === 'create' || a.effect === 'send')
      return actions.length ? [{ ...s, actions }] : []
    })
    const hint = props.suggestion
    if (hint && !preserve) {
      const suggested = services.value.find(s => s.actions.some(a => feishuWrite(s, a) === hint.action))
      if (suggested?.connection?.status === 'connected' && suggested.connection.id === hint.binding_id) {
        serviceId.value = suggested.id
        actionKey.value = hint.action
        content.value = props.content
      } else error.value = '原飞书绑定或权限已变化，未带入回复。请核对账号并重新选择服务和操作。'
    }
  } catch { loadFailed.value = true }
  finally { busy.value = false }
}
async function refreshGrant() {
  supplement.value = false
  const binding = account.value?.id
  await load(true)
  if (binding !== account.value?.id) {
    actionKey.value = ''
    error.value = '绑定已变化，请重新核对账号和操作。'
  }
}
function takeSelection() {
  const field = original.value
  if (!field || field.selectionStart === field.selectionEnd) {
    error.value = '请先在原文中选中要使用的内容。'
    return
  }
  content.value = field.value.slice(field.selectionStart, field.selectionEnd)
  error.value = ''
}
async function review() {
  const destination = service.value, chosen = action.value, identity = account.value
  if (busy.value || submitted.value || !valid.value || !destination || !chosen || !identity) return
  busy.value = true
  error.value = ''
  try {
    const value = await previewWrite(destination.id, {
      message_id: props.messageId, connection_id: identity.id, action: chosen.key, target: target.value,
      content: content.value, client_request_id: crypto.randomUUID(),
    })
    if (value.service !== destination.id || value.action !== chosen.key || value.effect !== chosen.effect
        || (destination.kind === 'feishu' && value.connection_id !== identity.id)
        || value.account_label !== identity.account_label || value.audience !== chosen.audience
        || value.message_id !== props.messageId || value.target !== target.value || value.content !== content.value) {
      error.value = '服务、权限或内容发生变化，请关闭并重新选择。'
      return
    }
    preview.value = value
  } catch (e) {
    if (e instanceof ApiError && e.code === 'LARK_SEND_SCOPE_MISSING') {
      await refreshGrant()
      return
    }
    error.value = e instanceof ApiError && e.status === 403 ? '无权转交这份资料，请核对来源和服务权限。'
      : '无法生成预览，请检查账号、目标和正文。未执行外部操作。'
  } finally { busy.value = false }
}
async function confirmOnce() {
  const snapshot = preview.value
  if (!snapshot || submitted.value || busy.value) return
  if (!(Date.parse(snapshot.expires_at) > Date.now())) {
    preview.value = undefined
    error.value = '预览已过期，请重新核对内容并生成预览。'
    return
  }
  // 即使确认请求超时也只允许按原编号查回执，不重发。
  submitted.value = true
  busy.value = true
  error.value = ''
  try { result.value = await confirmWrite(snapshot) }
  catch (e) {
    if (e instanceof ApiError && e.code === 'LARK_SEND_SCOPE_MISSING') {
      submitted.value = false
      preview.value = undefined
      await refreshGrant()
      return
    }
    error.value = e instanceof ApiError && e.code === 'INTEGRATION_DUPLICATE'
      ? '相同内容已有提交记录，请查看操作记录核对原结果。'
      : '暂时无法确认操作结果，请查询回执并核对原系统。不要再次提交。'
  } finally { busy.value = false }
}
async function check() {
  if (!preview.value || !submitted.value || busy.value) return
  busy.value = true
  try {
    result.value = await getWrite(preview.value.id)
    error.value = ''
  } catch { error.value = '无法查询回执，请稍后再试。' }
  finally { busy.value = false }
}
onMounted(() => load())
</script>

<template>
  <NModal show preset="card" :title="submitted ? '操作结果' : preview ? '确认外部操作' : '登记或发送'"
    class="form-modal" style="width:min(570px,95vw)" :mask-closable="false"
    :closable="!busy" :close-on-esc="!busy" @update:show="open => !open && !busy && emit('close')">
    <section class="write-form">
      <template v-if="submitted">
        <strong v-if="result" role="status">{{ writeStatus[result.status] }}</strong>
        <p v-else-if="busy">正在提交本次操作…</p>
        <p v-if="result?.receipt">回执　{{ result.receipt }}</p>
        <p v-if="result?.status === 'unknown' || result?.status === 'pending'">请查询回执并在原系统核对。不会自动重发。</p>
        <small>原回复仍保留在当前会话，可在「我的连接」查看操作记录。</small>
      </template>
      <template v-else-if="preview">
        <dl>
          <dt>操作</dt><dd>{{ service?.name }} · {{ action?.name }}（{{ effectLabel[preview.effect] }}）</dd>
          <dt>执行身份</dt><dd>{{ preview.account_label }}</dd>
          <dt>目标</dt><dd>{{ feishu === 'send_self' ? '本人（' + preview.account_label + '）' : preview.target }}</dd>
          <dt>可见范围</dt><dd>{{ preview.audience }}</dd>
          <dt>资料来源</dt><dd>{{ sourceService || '本会话回复' }}</dd>
          <dt>确认截止</dt><dd>{{ formatTime(preview.expires_at) }}</dd>
        </dl>
        <strong>{{ preview.effect === 'send' ? '将发送以下正文' : '将新增以下内容' }}</strong>
        <div class="preview-text">{{ preview.content }}</div>
        <small>请核对全部内容与目标。确认后将以此账号执行一次，外部副本可能无法撤回。</small>
      </template>
      <template v-else-if="loadFailed"><p role="alert">暂时无法读取服务列表。<NButton text @click="load()">重试</NButton></p></template>
      <p v-else-if="!services.length && busy">正在核对可用服务…</p>
      <p v-else-if="!services.length">没有可用于新增或发送的服务。请前往<RouterLink to="/agents?tab=tools">工具与连接</RouterLink>查看组织开放的服务。</p>
      <template v-else>
        <label>选择服务
          <select v-model="serviceId" :disabled="busy">
            <option value="" disabled>请选择目标服务</option>
            <option v-for="s in services" :key="s.id" :value="s.id">{{ s.name }}</option>
          </select>
        </label>
        <p v-if="service && account?.status !== 'connected'">{{ account ? '授权已失效' : '尚未连接账号' }}，请在<RouterLink to="/agents?tab=tools">工具与连接</RouterLink>中连接后重试。</p>
        <template v-if="service && account?.status === 'connected'">
          <p>执行身份　{{ account.account_label }}</p>
          <label>选择操作
            <select v-model="actionKey" :disabled="busy">
              <option value="" disabled>请选择具体操作</option>
              <option v-for="a in service.actions" :key="a.key" :value="a.key">{{ a.name }}（{{ effectLabel[a.effect] }}）</option>
            </select>
          </label>
          <template v-if="action">
            <p>可见范围　{{ action.audience }}</p>
            <p v-if="feishu === 'send_self'">收件人　本人（{{ account.account_label }}）</p>
            <template v-else-if="feishu === 'append_record'">
              <label>飞书多维表格链接<input v-model.trim="target" :disabled="busy" maxlength="2048" autocomplete="off" type="url"
                placeholder="https://…feishu.cn/base/…?table=tbl…" /></label>
              <small>请使用包含 table 参数的链接。数据将追加到对应的数据表，视图筛选条件不限制写入。</small>
              <small v-if="target && !validTarget" role="alert">请核对飞书多维表格链接和数据表编号。</small>
            </template>
            <template v-else>
              <label>目标标识<input v-model="target" :disabled="busy" maxlength="128" placeholder="填写原系统中的目标标识" /></label>
              <small v-if="target && !validTarget">请用英文字母或数字开头，后续仅允许英文字母、数字和 . - _。</small>
            </template>
            <p v-if="sendGrant" role="status">飞书尚未授予发送权限。补授权后需再次预览并确认。</p>
            <label>原回复（只读）<textarea ref="original" :value="props.content" readonly rows="4"></textarea></label>
            <div class="write-buttons">
              <NButton size="small" :disabled="busy" @click="takeSelection">使用选中段落</NButton>
              <NButton size="small" :disabled="busy" @click="content = props.content; error = ''">使用整条回复</NButton>
            </div>
            <label>待提交正文<textarea v-model="content" rows="4" :disabled="busy" placeholder="使用选中段落，或在此填写需要转交的内容"></textarea></label>
            <small v-if="feishu === 'append_record'" :role="content && !validRow ? 'alert' : undefined">
              填写一条 JSON 记录，例如 {"项目":"风电","进度":80}。最多 100 个非空列名，值限文本、数字、布尔值。
            </small>
            <small>{{ length }} / 16000 字　仅转交这段正文，不附加原件和其他会话内容。</small>
          </template>
        </template>
      </template>
      <p v-if="error" role="alert">{{ error }}</p>
    </section>
    <template #footer>
      <div class="write-buttons">
        <IntegrationHistory />
        <NButton :disabled="busy" @click="emit('close')">{{ submitted ? '关闭' : '取消并保留回复' }}</NButton>
        <template v-if="submitted">
          <NButton v-if="!result || result.status === 'unknown' || result.status === 'pending'" :loading="busy" @click="check">查询回执</NButton>
        </template>
        <template v-else-if="preview">
          <NButton @click="preview = undefined">返回修改</NButton>
          <NButton type="primary" @click="confirmOnce">{{ preview.effect === 'send' ? '仅本次确认发送' : '仅本次确认新增' }}</NButton>
        </template>
        <NButton v-else-if="sendGrant" type="primary" :disabled="busy" @click="supplement = true">补充发送权限</NButton>
        <NButton v-else-if="services.length" type="primary" :loading="busy" :disabled="!valid" @click="review">预览操作</NButton>
      </div>
    </template>
  </NModal>
  <IntegrationConnect v-if="supplement && service && sendGrant" :item="service" :send-grant="sendGrant"
    @close="supplement = false" @connected="refreshGrant" />
</template>

<style scoped>
.write-form { display:grid; grid-template-columns:minmax(0,1fr); gap:12px; max-height:60vh; overflow:auto; padding:3px; overflow-wrap:anywhere }
.write-form label { display:grid; min-width:0; gap:5px }
.write-form select, .write-form input, .write-form textarea { min-width:0; width:100%; box-sizing:border-box; padding:8px; border:1px solid var(--border-soft); color:inherit; border-radius:7px; background:var(--surface); font:inherit }
.write-form textarea { resize:vertical }
.write-form textarea[readonly] { background:var(--surface-soft) }
.write-form p, .write-form dl, .write-form dd { margin:0 }
.write-form dl { display:grid; grid-template-columns: auto 1fr; gap:6px 14px }
.write-form dt, .write-form small { color:var(--text-muted) }
.write-form [role=alert] { color:var(--danger,#a83c22) }
.preview-text { white-space:pre-wrap; border-radius:8px; padding:12px; background:var(--surface-soft) }
.write-buttons { display:flex; flex-wrap:wrap; align-items:center; gap:10px }
.write-buttons > :first-child { margin-right:auto }
</style>

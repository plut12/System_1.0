<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { NButton, NModal, useMessage } from 'naive-ui'
import {
  advanceFeishu, cancelIntegrationOperation, connectIntegration, connectPersonalFeishu,
  effectLabel, getIntegrationOperation, type FeishuChallenge, type FeishuSendGrant, type Integration,
} from '../api/integrations'
import { ApiError } from '../api/client'
import {
  authorizationTarget, desktopConnections, needsDesktopLogin, openAuthorizationWindow, personalFeishuTarget,
} from '../lib/integrationCallback'

const props = defineProps<{ item: Integration; initialPopup?: Window | null; sendGrant?: FeishuSendGrant }>()
const emit = defineEmits<{ connected: []; close: [] }>()
const toast = useMessage()
const credential = ref(''), busy = ref(false), waiting = ref(false), error = ref('')
const provider = computed(() => props.item.kind === 'github' ? 'GitHub' : props.item.kind === 'feishu' ? '飞书' : '')
const cli = computed(() => props.item.kind === 'feishu' && props.item.auth_mode === 'cli')
const personal = computed(() => cli.value || (props.item.kind === 'feishu' && props.item.auth_mode === 'personal'))
const cliConsent = ref(false)
const stage = ref<FeishuChallenge['stage']>()
const reopen = ref(false)
let verificationPage = ''
const status = ref('')
const switchOrigin = ref(false)
let popup: Window | null = null, alive = true
let poll: number | undefined, deadline: number | undefined
let operationId: string | undefined

function stop(cancelAttempt = false) {
  if (poll !== undefined) window.clearTimeout(poll)
  if (deadline !== undefined) window.clearTimeout(deadline)
  if (popup && !popup.closed) popup.close()
  popup = null
  waiting.value = false
  stage.value = undefined
  verificationPage = ''
  reopen.value = false
  status.value = ''
  const id = operationId
  operationId = undefined
  if (id && cancelAttempt) {
    void cancelIntegrationOperation(id).then(result => {
      if (result.status === 'done') toast.info('授权已完成，请刷新并在“我的连接”中核对账号。')
    }).catch(() => toast.warning('暂时无法确认取消结果，请刷新连接状态。'))
  }
}
function cancel() {
  if (busy.value) return
  stop(true)
  emit('close')
}
function success() {
  stop()
  toast.success(props.sendGrant ? '发送权限已补充。请核对消息并单独确认发送。' : '已连接，请选择本次操作范围')
  emit('connected')
}
function receive(event: MessageEvent) {
  if (personal.value || !popup || !waiting.value || event.origin !== window.location.origin || event.source !== popup ||
    event.data?.type !== 'haigong:integration-result') return
  if (event.data.ok === true && event.data.id === props.item.id) {
    if (operationId && event.data.operationId !== operationId) return
    success()
  } else {
    stop(true)
    error.value = '授权未完成，请检查账号和权限后重试。'
  }
}

function showVerificationPage(openNew = false) {
  if (!verificationPage || !waiting.value) return
  if (openNew) popup = openAuthorizationWindow()
  try {
    if (!popup || popup.closed) throw new Error()
    popup.location.replace(verificationPage)
    reopen.value = false
  } catch {
    reopen.value = true
  }
}
function waitForFeishu(next: FeishuChallenge) {
  if (!operationId || operationId !== next.operation_id || next.status !== 'ready') throw new Error()
  const target = personalFeishuTarget(next.stage, next.url)
  waiting.value = true
  status.value = ''
  if (next.stage !== stage.value) {
    stage.value = next.stage
    verificationPage = target
    showVerificationPage()
  } else if (popup?.closed) reopen.value = true
  poll = window.setTimeout(checkFeishu, Math.max(2, Math.min(60, next.interval || 5)) * 1000)
}
async function checkFeishu() {
  const id = operationId
  if (!id) return
  try {
    const result = await advanceFeishu(id)
    if (!alive || operationId !== id) return
    if (result.status === 'ready') { waitForFeishu(result); return }
    if (result.id !== id || result.service !== 'feishu') throw new Error()
    if (result.status === 'done') { success(); return }
    stop()
    if (props.sendGrant) {
      error.value = result.reason === 'account_changed' ? '账号或原连接已变化。请使用原飞书账号，原任务没有发送。'
        : result.reason === 'scope_changed' ? '授权范围与原有权限及本次新增项不一致，已保留原连接。'
        : result.reason === 'send_scope_missing' || result.reason === 'denied'
          ? '飞书尚未授予所需权限，已保留原连接。请核对应用是否开通下列用户权限，并检查管理员审批进度。'
          : '补授权未完成或已过期，原连接仍然保留。'
      return
    }
    error.value = result.reason === 'denied'
      ? '未获得所需权限，请核对飞书应用是否启用、授权范围和登录账号是否一致。'
      : '本次飞书授权已取消或过期，请重新连接。'
  } catch (err) {
    if (!alive || operationId !== id) return
    if (err instanceof ApiError && (!err.status || err.status >= 500)) {
      status.value = '暂时无法核对授权结果，正在重试…'
      poll = window.setTimeout(checkFeishu, 5000)
      return
    }
    stop(true)
    error.value = '无法核对本次授权，请刷新飞书连接后重试。'
  }
}
// 第三方页面可能隔离弹窗与 opener。即使窗口引用失效，也按本人发起的操作号核对结果。
async function checkStatus() {
  const id = operationId
  if (!id) {
    if (popup?.closed) {
      stop()
      error.value = '授权窗口已关闭，请检查连接状态或重试。'
      return
    }
  } else {
    try {
      const result = await getIntegrationOperation(id)
      if (!alive || id !== operationId) return
      if (result.id !== id || result.service !== props.item.id) {
        stop(true)
        error.value = '无法核对本次授权，请重新连接。'
        return
      }
      if (result.status === 'done') { success(); return }
      if (result.status !== 'ready') {
        stop()
        error.value = '本次授权已结束，请重新连接。'
        return
      }
      status.value = popup?.closed ? '仍在等待授权结果。如果已关闭授权页，请取消并重试。' : ''
    } catch {
      if (!alive || id !== operationId) return
      status.value = '暂时无法核对授权结果，正在重试…'
    }
  }
  if (waiting.value) poll = window.setTimeout(checkStatus, 2500)
}
async function submit(initialPopup?: Window | null) {
  if (busy.value || waiting.value || (cli.value && (!cliConsent.value || !props.item.cli_ready))) return
  if (props.sendGrant && (!cli.value || props.item.connection?.id !== props.sendGrant.connection_id)) return
  error.value = ''
  const oauth = !!provider.value
  if (oauth) {
    popup = initialPopup === undefined ? openAuthorizationWindow() : initialPopup
    if (!popup) { error.value = '浏览器阻止了授权窗口，请允许本站弹窗后重试。'; return }
    if (popup.closed) { stop(); error.value = '授权窗口已关闭，请重试。'; return }
  } else if (!credential.value.trim()) { error.value = '请填写本人访问凭据。'; return }
  busy.value = true
  try {
    if (personal.value) {
      const next = await connectPersonalFeishu(props.item, props.sendGrant)
      operationId = next.operation_id
      if (!alive) { stop(true); return }
      waitForFeishu(next)
      deadline = window.setTimeout(() => { stop(true); error.value = '授权等待超时，请重新连接。' }, 10 * 60_000)
      return
    }
    const request = connectIntegration(props.item, oauth ? undefined : credential.value.trim())
    credential.value = ''
    const result = await request
    operationId = result.operation_id
    if (!alive) { stop(true); return }
    if (!oauth) { success(); return }
    const target = authorizationTarget(props.item.kind, result.url)
    if (((props.item.kind === 'github' || props.item.id === 'feishu') && !operationId) || !popup || popup.closed) throw new Error()
    if (needsDesktopLogin(props.item.kind, target, window.location.origin)) {
      stop(true)
      switchOrigin.value = true
      return
    }
    waiting.value = true
    popup.location.replace(target)
    poll = window.setTimeout(checkStatus, 2000)
    deadline = window.setTimeout(() => { stop(true); error.value = '授权等待超时，请重新连接。' }, 10 * 60_000)
  } catch {
    stop(true)
    // 不将服务端传输错误中的凭据或授权 URL 呈现到页面上。
    if (alive) error.value = '连接未完成，请刷新服务信息并检查授权后重试。'
  } finally { busy.value = false }
}
onMounted(() => {
  window.addEventListener('message', receive)
  if (props.initialPopup !== undefined) void submit(props.initialPopup)
})
onBeforeUnmount(() => { alive = false; credential.value = ''; window.removeEventListener('message', receive); stop(true) })
</script>

<template>
  <NModal :show="true" preset="card" :title="sendGrant ? '补充飞书发送权限' : (item.connection ? '重新连接' : '连接') + item.name"
    :style="{ width: 'min(480px, 94vw)' }" :mask-closable="false" :closable="!busy" :close-on-esc="!busy" @update:show="cancel">
    <div class="auth-info">
      <template v-if="sendGrant">
        <p>请使用原飞书账号 <strong>{{ item.connection?.account_label }}</strong> 核对同一应用的授权。海工会保留现有任务和草稿。</p>
        <p>这次申请保留已授予的权限，并补充以下用户权限。</p>
        <ul><li v-for="scope in sendGrant.scopes" :key="scope">
          {{ scope === 'im:message.send_as_user' ? '以本人身份发送消息' : '消息读写' }} · <code>{{ scope }}</code>
        </li></ul>
        <p>如果飞书提示需要管理员审批，请等待审批通过后再补授权。授权未完成、账号变化或缺少权限时，保留原连接。</p>
      </template>
      <template v-else>
        <p>{{ item.description }}</p>
        <p v-if="item.connection">原账号　{{ item.connection.account_label }}。重新连接会使原账号的任务和资料副本失效，请先核对需要保留的内容。</p>
        <p v-if="cli && item.connection">重新连接成功后，将移除此海工账号原有的飞书 CLI 配置。</p>
      </template>
      <details v-if="!sendGrant" :open="!cli">
        <summary>组织允许的操作（{{ item.actions.length }}）</summary>
        <ul>
          <li v-for="action in item.actions" :key="action.key">
            {{ cli && action.key.startsWith('lark-') ? '技能' : effectLabel[action.effect] }} · {{ action.name }}<span v-if="action.audience">（{{ action.audience }}）</span>
          </li>
        </ul>
      </details>
      <p v-if="item.kind === 'github'">在 GitHub 窗口核对账号和权限。授权后可选择应用获准访问的仓库，查询开放的 PR。海工不会推送代码或发布评论。</p>
      <template v-else-if="item.kind === 'feishu'">
        <p v-if="personal && !sendGrant">首次连接需在飞书确认创建或选择个人应用，再用同一账号授权。海工将加密保存应用和本人授权信息。取消连接不会移除已在飞书创建的应用。</p>
        <p v-else-if="!sendGrant">请在飞书窗口核对账号和应用权限。连接成功后，再选择本次使用的资料。</p>
        <p v-if="!cli && item.actions.some(action => action.key === 'send_self')">飞书要求“给自己发消息”同时申请消息读写和以用户身份发送权限。海工仅开放发给本人。</p>
        <p v-if="cli && !sendGrant && item.actions.some(action => action.key === 'send_self' || action.key === 'lark-im')">已开放消息发送，将额外申请以本人身份发消息的权限。每次发送前仍需你确认收件人和内容。</p>
        <p v-if="cli && !item.cli_ready" role="alert">服务端飞书 CLI 未就绪，请联系管理员检查安装。</p>
        <label v-else-if="cli" class="cli-consent">
          <input type="checkbox" v-model="cliConsent" :disabled="busy || waiting" />
          <span v-if="sendGrant">我同意向飞书申请上述权限。核验成功后，用新授权替换并清理原 CLI 登录配置。此操作不会发送消息。</span>
          <span v-else>我已知晓飞书官方 CLI 将按推荐范围（--recommend）申请授权，可能包含广泛的读取、写入和发送权限，范围可能大于所选技能。海工仅执行获批的操作。下一步由我在飞书核对并确认。</span>
        </label>
      </template>
      <label v-else>本人访问凭据
        <input v-model="credential" aria-label="本人访问凭据" type="password" autocomplete="off" autocapitalize="none" maxlength="4096"
          :spellcheck="false" :disabled="busy" @keydown.enter.prevent="submit()" />
        请提供该服务的个人访问令牌，由海工加密保存。不要填写登录密码或他人的令牌。
      </label>
      <p>连接后不会自动执行任务。新增和发送操作需逐次确认。</p>
      <p v-if="busy && provider" role="status">正在打开{{ provider }}授权页面…</p>
      <p v-else-if="waiting" role="status">{{ status || (stage === 'register' ? '第一步 · 请在飞书窗口确认个人应用…'
        : stage === 'login' ? '请在飞书窗口核对账号并同意所需权限…' : '等待' + provider + '授权，请在新窗口完成登录…') }}</p>
      <p v-if="error" role="alert" class="error">{{ error }}</p>
      <p v-if="switchOrigin" role="alert">授权回调需要同一站点的登录状态。请在
        <a :href="desktopConnections" target="_blank" rel="noopener noreferrer">本机 HTTPS 工作台</a>
        重新登录并连接{{ provider }}。
      </p>
      <div class="buttons">
        <NButton :disabled="busy" @click="cancel">取消</NButton>
        <NButton v-if="reopen" type="primary" @click="showVerificationPage(true)">继续飞书授权</NButton>
        <NButton v-if="!switchOrigin && (!provider || (!busy && !waiting))" type="primary" :loading="busy" :disabled="cli ? !cliConsent || !item.cli_ready : !provider && !credential.trim()" @click="submit()">
          {{ personal && !item.connection ? '前往飞书确认个人应用' : provider ? '前往' + provider + '授权' : '确认连接' }}
        </NButton>
      </div>
    </div>
  </NModal>
</template>

<style scoped>
.auth-info { color:var(--text-secondary); overflow-wrap:anywhere; max-height:72dvh; overflow:auto; }
.auth-info p { margin:8px 0 12px; }
.auth-info ul { padding:12px 14px 12px 30px; border-radius:10px; background:var(--surface-raised); }
.auth-info input[type=password] { width:100%; box-sizing:border-box; font:inherit; margin:6px 0; padding:9px; border:1px solid var(--border); border-radius:8px; }
.auth-info summary { font-weight:600; cursor:pointer }
.cli-consent { display:flex; align-items:flex-start; gap:9px; padding:12px; margin-top:12px; border-radius:10px; background:var(--warning-soft); color:var(--warning); cursor:pointer }
.cli-consent input { flex:none; margin-top:5px; accent-color:var(--accent) }
.auth-info .error { color:var(--danger); }
.buttons { display:flex; gap:10px; flex-wrap:wrap; justify-content:flex-end; margin-top:20px; }
</style>

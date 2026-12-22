<script setup lang="ts">
import { computed, ref, shallowRef, watch, onBeforeUnmount } from 'vue'
import { NButton, NModal } from 'naive-ui'
import { useRoute, useRouter } from 'vue-router'
import { Plug, X } from 'lucide-vue-next'
import { api } from '../api/client'
import { listConnectorCatalog, type Integration } from '../api/integrations'
import { beginConnection, type ConnectionDialog } from '../lib/integrationCallback'
import type { FeishuWrite, SourceRef } from '../lib/conversationDrafts'
import { feishuCliSkills, feishuWrite as writeAction } from '../lib/connectorCatalog'
import { feishuResource, validFeishuResource } from '../lib/feishuConnector'
import IntegrationConnect from './IntegrationConnect.vue'
import FeishuSkills from './FeishuSkills.vue'
import GitHubRepositoryPicker from './GitHubRepositoryPicker.vue'

const props = defineProps<{ modelValue?: SourceRef; scope: string; disabled: boolean; draft: string;
  allowWrite?: boolean; feishuWrite?: FeishuWrite;
  requiresPlan: boolean; blocked: string; modelLabel: string; modelId?: string | null; models?: { id: string; name: string }[] }>()
const emit = defineEmits<{ 'update:modelValue': [source: SourceRef | undefined]; plan: []; ask: []; write: [value?: FeishuWrite]; example: [text: string] }>()
const route = useRoute()
const router = useRouter()
const entryConflict = computed(() => {
  if (route.path !== '/' || route.query.integration !== 'feishu') return ''
  if (props.blocked) return '原草稿已保留。' + props.blocked
  if (!props.allowWrite) return '原草稿已保留。请返回草稿移除当前单条能力，再选择飞书。'
  if (props.modelValue) return (!props.modelValue.connector && props.modelValue.cliSkill
    ? '草稿已选择飞书技能。' : '草稿已选择只读来源。') + '已保留原草稿，请移除来源后再选择飞书。'
  if (props.feishuWrite) return '草稿已选择飞书操作。已保留原草稿，请移除原操作提示后再选择。'
  return ''
})
const open = ref(false), busy = ref(false), connecting = shallowRef<ConnectionDialog>(), error = ref('')
const items = ref<Integration[]>([]), selected = ref(''), action = ref(''), resource = ref('')
const item = computed(() => items.value.find(s => s.id === selected.value))
const skills = computed(() => props.allowWrite ? feishuCliSkills(item.value) : [])
const browseSkills = ref(false)
const skill = computed(() => skills.value.find(s => s.key === action.value))
const automatic = computed(() => skill.value?.key === 'lark-shared')
const skillTitle = computed(() => automatic.value ? '自动选择飞书技能' : skill.value?.title)
const unavailable = computed(() => item.value?.auth_mode === 'cli' && !item.value.cli_ready)
const taskLength = computed(() => Array.from(resource.value.trim()).length)
function choices(service: Integration) {
  const keys = new Set(props.allowWrite ? feishuCliSkills(service).map(s => s.key) : [])
  return service.actions.filter(a => service.kind === 'feishu' && a.key.startsWith('lark-') ? keys.has(a.key)
    : a.effect === 'read' || (props.allowWrite && writeAction(service, a)))
}
const regular = computed(() => item.value ? choices(item.value).filter(a => !skills.value.some(s => s.key === a.key)) : [])
const reads = computed(() => regular.value.filter(a => a.effect === 'read'))
// 同时有只读和拟稿入口时，先让用户选择服务，避免拟稿前先切到规划模式。
const hasWriteChoice = computed(() => props.allowWrite &&
  items.value.some(service => service.actions.some(a => writeAction(service, a)) || feishuCliSkills(service).length))
const selectedWrite = computed(() => {
  const service = item.value
  const selectedAction = service?.actions.find(a => a.key === action.value)
  return service && selectedAction && props.allowWrite ? writeAction(service, selectedAction) : undefined
})
const field = computed(() => item.value?.kind === 'feishu' ? feishuResource(action.value, props.draft)
  : { type: 'text', label: '指定资料编号', placeholder: '输入资料编号', value: '' })
const validResource = computed(() => skill.value ? taskLength.value <= 500 : !!resource.value.trim() && (item.value?.kind !== 'feishu'
  || validFeishuResource(action.value, resource.value.trim())))
const allowDetails = computed(() => reads.value.some(a => a.key === 'get_pr_summary'))
const suggestDetails = ref(false)
const validAction = computed(() => !!skill.value || reads.value.some(a => a.key === action.value))
const modelNotice = computed(() => {
  const ids = item.value?.approved_model_ids
  if (!ids || (props.modelId && ids.includes(props.modelId))) return ''
  const names = props.models?.filter(model => ids.includes(model.id)).map(model => model.name)
  return names?.length ? '当前模型未获准处理此资料。请返回草稿，切换到' + names.join('、') + '后再选择。'
    : '暂无可处理此资料的模型，请联系管理员在接入管理中配置。'
})
const connected = computed(() => item.value?.connection?.status === 'connected')
const preview = ref<{ id: string; title: string; source: string; text: string; expires_at: string; truncated: boolean }>()
const suggested = computed(() => feishuResource('read_document', props.draft).value)
let epoch = 0
function cancel() {
  epoch++
  open.value = false
  connecting.value = undefined
  preview.value = undefined
  resource.value = ''
  busy.value = false
}
// 显式关闭弹窗后消费入口，保留其他查询参数。刷新草稿时不再追加示例或请求仓库。
function returnToDraft() {
  if (!open.value) return
  cancel()
  if (route.path === '/' && typeof route.query.integration === 'string')
    void router.replace({ path: '/', hash: route.hash, query: { ...route.query, integration: undefined, example: undefined,
      action: route.query.integration === 'feishu' ? undefined : route.query.action } })
}
function changeApp() {
  if (skills.value.length && !(suggested.value && reads.value.some(a => a.key === 'read_document'))) {
    selectSkill()
    return
  }
  chooseRegular()
}
function chooseRegular() {
  browseSkills.value = false
  action.value = reads.value.find(a => a.key === 'read_document')?.key || reads.value[0]?.key
    || regular.value[0]?.key || ''
  changeAction()
}
function selectSkill(key = '') {
  if (key && !skills.value.some(s => s.key === key)) return
  browseSkills.value = true
  action.value = key
  changeAction()
}
function changeAction() {
  suggestDetails.value = false
  preview.value = undefined
  resource.value = selectedWrite.value || browseSkills.value ? '' : field.value.value
  error.value = ''
}
function chooseWrite() {
  const binding = item.value?.connection
  if (!selectedWrite.value || unavailable.value || props.disabled || props.blocked || props.modelValue || !props.requiresPlan
      || !binding?.id || binding.status !== 'connected') return
  emit('write', { action: selectedWrite.value, binding_id: binding.id })
  returnToDraft()
}
function connect() {
  if (item.value && !unavailable.value && !connecting.value && !busy.value && !props.disabled) connecting.value = beginConnection(item.value)
}
async function show(key = '', preserve = false, example?: number, expectedAction?: string) {
  if (props.disabled && !preserve) return
  const gen = ++epoch
  const previous = preserve && item.value?.id === key
    ? { kind: item.value.kind, action: action.value, resource: resource.value, browse: browseSkills.value } : undefined
  items.value = []
  selected.value = ''
  browseSkills.value = false
  action.value = ''
  resource.value = ''
  connecting.value = undefined
  busy.value = true
  open.value = true
  error.value = ''
  preview.value = undefined
  try {
    if (entryConflict.value) return
    const { items: all, templates } = await listConnectorCatalog()
    if (gen !== epoch || entryConflict.value) return
    items.value = all.filter(s => choices(s).length)
    const first = items.value[0]
    const askForService = first?.kind === 'github' || (hasWriteChoice.value && first?.kind !== 'feishu')
    selected.value = key ? items.value.find(s => s.id === key)?.id ?? '' : askForService ? '' : first?.id ?? ''
    if (unavailable.value) return
    if (previous && item.value) {
      if (previous.browse && !previous.action && skills.value.length) selectSkill()
      else if (previous.kind === item.value.kind && choices(item.value).some(a => a.key === previous.action)) {
        action.value = previous.action
        browseSkills.value = !!skill.value
        resource.value = previous.resource
      } else {
        error.value = '可用操作已变化，请重新选择操作和资料。'
      }
    } else if (item.value && example === undefined && expectedAction !== undefined) {
      if (skills.value.some(s => s.key === expectedAction)) selectSkill(expectedAction)
      else {
        browseSkills.value = !!skills.value.length
        error.value = '该飞书技能不可用或尚未获批，请重新选择。'
      }
    } else if (key === 'feishu' && example === undefined && !suggested.value && skills.value.some(s => s.key === 'lark-shared')) {
      selectSkill('lark-shared')
    } else changeApp()
    if (item.value && example !== undefined && !props.disabled) {
      const sample = templates.find(template => template.id === key && template.availability === 'available')?.examples[example]
      if (sample && (expectedAction === undefined || expectedAction === sample.action)
          && choices(item.value).some(a => a.key === sample.action)) {
        if (item.value.kind === 'feishu') {
          action.value = sample.action
          browseSkills.value = !!skill.value
          changeAction()
        }
        suggestDetails.value = sample.action === 'get_pr_summary'
        if (!props.draft.includes(sample.draft)) {
          const next = props.draft ? props.draft + '\n' + sample.draft : sample.draft
          if (Array.from(next).length <= 20_000) emit('example', next)
          else error.value = '草稿接近长度上限，未追加示例。'
        }
        if (selectedWrite.value && !error.value) chooseWrite()
      } else {
        action.value = ''
        resource.value = ''
        error.value = '该示例当前不可用，请重新选择操作。'
      }
    }
    if (key && !item.value) error.value = expectedAction?.startsWith('lark-') ? '该飞书技能不可用或尚未获批，请重新选择。' : all.some(s => s.id === key)
      ? '此服务用于新增或发送。请在符合条件的回复下选择登记或发送。'
      : '当前账号没有可用的对应来源，请改用允许上传的附件。'
  } catch (e) {
    if (gen === epoch) error.value = (e as Error).message
  } finally { if (gen === epoch) busy.value = false }
}
async function read() {
  const service = item.value, account = service?.connection
  if (!service || service.kind === 'github' || !account || busy.value || !connected.value || unavailable.value || modelNotice.value || !validAction.value || !validResource.value
    || props.disabled || props.blocked || props.requiresPlan) return
  const gen = ++epoch
  busy.value = true
  error.value = ''
  try {
    const result = await api<NonNullable<typeof preview.value>>('/integrations/' + encodeURIComponent(service.id) + '/read',
      { method: 'POST', body: JSON.stringify({ connection_id: account.id, action: action.value, resource: resource.value.trim() }) })
    if (gen === epoch) preview.value = result
  } catch (e) {
    if (gen !== epoch) return
    error.value = (e as Error).message
    if ((e as { code?: string }).code === 'INTEGRATION_EXPIRED') account.status = 'expired'
  } finally { if (gen === epoch) busy.value = false }
}
function attach() {
  if (!preview.value || !item.value || !validAction.value || unavailable.value || modelNotice.value || props.disabled || props.blocked || props.requiresPlan) return
  const task = resource.value.trim()
  if (skill.value && task && props.draft.trim() !== task) {
    const next = props.draft ? props.draft + '\n' + task : task
    if (Array.from(next).length > 20_000) {
      error.value = '草稿接近长度上限，请缩短草稿或任务要求。'
      return
    }
    emit('example', next)
  }
  emit('write')
  emit('update:modelValue', { id: preview.value.id, service: item.value.name, expires: preview.value.expires_at,
    ...(skill.value ? { cliSkill: skillTitle.value } : {}) })
  returnToDraft()
}
function attachRepository(source: SourceRef) {
  if (!source.connector || !connected.value || source.connector.binding_id !== item.value?.connection?.id
    || props.blocked || props.requiresPlan || props.disabled || modelNotice.value) return
  emit('write')
  emit('update:modelValue', source)
  returnToDraft()
}
function expired() {
  if (item.value?.connection) item.value.connection.status = 'expired'
  error.value = '账号已变化或授权过期，请重新连接并选择仓库。'
}
defineExpose({ show })
onBeforeUnmount(cancel)
watch(() => props.scope, cancel)
// 首次进入工作台时模型和草稿可能仍在加载。仅消费一次入口，避免取消后因保存模型而再次打开。
let pendingKey = ''
watch([() => route.path === '/' ? route.query.integration : undefined, () => route.query.example, () => route.query.action], ([key]) => {
  pendingKey = typeof key === 'string' ? key : ''
  openRequested()
}, { immediate: true })
watch(() => props.disabled, openRequested)
function openRequested() {
  if (!pendingKey || props.disabled) return
  const key = pendingKey
  pendingKey = ''
  const example = route.query.example
  const requested = route.query.action
  const expected = key !== 'feishu' || requested === undefined ? undefined : typeof requested === 'string' ? requested : ''
  void show(key, false, typeof example === 'string' && /^\d{1,3}$/.test(example) ? Number(example) : undefined, expected)
}
</script>

<template>
  <div v-if="modelValue" class="source-pill" role="status">
    <Plug :size="16" />
    <template v-if="modelValue.connector">{{ modelValue.service }} · {{ modelValue.repository }} · 只读{{ modelValue.connector.actions.length === 2 ? '列表及详情' : '列表' }} · 仅本次使用</template>
    <span v-else-if="modelValue.cliSkill">{{ modelValue.service }} · {{ modelValue.cliSkill }} · 仅本次任务
      <small>通过飞书官方 CLI 执行，发送或修改前逐次确认。</small>
    </span>
    <template v-else>{{ modelValue.service }} · 1 份只读材料 · 仅本次使用</template>
    <button type="button" :disabled="disabled" aria-label="移除本次外部来源" @click="emit('update:modelValue', undefined)"><X :size="16" /></button>
  </div>
  <div v-else-if="feishuWrite" class="source-pill" role="status">
    <Plug :size="16" />
    <span v-if="feishuWrite.action === 'send_self'">飞书 · 回复后确认发送给自己
      <small>此操作不会自动联网搜索。需要最新资讯时，请先提供来源并核对日期。</small>
    </span>
    <span v-else>飞书 · 回复后填写多维表格并确认新增</span>
    <button type="button" :disabled="disabled" aria-label="移除飞书操作提示" @click="emit('write')"><X :size="16" /></button>
  </div>
  <button v-else-if="suggested" type="button" class="source-pill" :disabled="disabled" @click="show('feishu')">
    检测到飞书文档链接，选择读取范围
  </button>
  <NModal :show="open && !connecting" preset="card" title="使用连接器" :style="{ width:'min(510px, 94vw)' }" @close="returnToDraft" @update:show="v => !v && returnToDraft()">
    <section class="sources">
      <div v-if="error" role="alert">{{ error }}</div>
      <p v-if="entryConflict" role="alert">{{ entryConflict }}</p>
      <p v-else-if="blocked">{{ blocked }}</p>
      <template v-else-if="requiresPlan && !busy && !hasWriteChoice && item?.kind !== 'feishu'">
        <p>读取外部来源需要规划模式。切换后保留当前草稿，不会自动提交。</p>
        <NButton :disabled="disabled" @click="emit('plan')">切换到规划模式</NButton>
      </template>
      <template v-else-if="preview">
        <strong>{{ preview.title }}</strong>
        <small>{{ preview.source }}</small>
        <div class="excerpt">{{ preview.text }}</div>
        <strong v-if="preview.truncated">材料超过读取上限，仅使用上方片段。</strong>
        <template v-if="skill">
          <p>使用飞书账号 {{ item?.connection?.account_label }}。提交后，{{ modelLabel || '当前已获准的模型' }}将在获批范围内调用官方 CLI。发送或修改前，请在任务卡中逐次核对并确认。</p>
          <small>本次选择仅可提交一次。若需更改技能或已填写的要求，请重新选择。</small>
          <NButton :disabled="disabled" @click="preview = undefined; error = ''">返回修改</NButton>
        </template>
        <p v-else>提交时将再次读取同一份资料，核对权限与内容。此副本仅可提交一次，由{{ modelLabel || '当前已获准的模型' }}处理，生成的答复保存在本会话中。未提交的选择 1 小时后失效。</p>
        <p v-if="modelNotice" role="alert">{{ modelNotice }}</p>
        <NButton type="primary" :disabled="disabled || !!modelNotice" @click="attach">用于本次任务</NButton>
      </template>
      <template v-else-if="items.length">
        <small v-if="modelValue || feishuWrite">确认新选择后，将替换草稿中原有的来源或操作提示。</small>
        <label>选择服务<select v-model="selected" :disabled="busy" @change="changeApp">
          <option disabled value="">请选择</option>
          <option v-for="s in items" :key="s.id" :value="s.id">{{ s.name }}</option>
        </select></label>
        <template v-if="item">
          <p>{{ item.description }}</p>
          <p v-if="unavailable" role="alert">服务端飞书 CLI 未就绪，请联系管理员检查安装。</p>
          <template v-else-if="requiresPlan && item.kind !== 'feishu'">
            <p>读取外部来源需要规划模式。切换后保留当前草稿，不会自动提交。</p>
            <NButton :disabled="disabled" @click="emit('plan')">切换到规划模式</NButton>
          </template>
          <template v-else-if="!connected">
            <small v-if="item.kind === 'github' && !item.connection">只读 · {{ reads.map(action => action.name).join('、') }}。将打开 GitHub 授权窗口。</small>
            <NButton type="primary" :disabled="busy || disabled" @click="connect">{{ item.connection ? '重新连接' : '连接' }}{{ item.name }}</NButton>
          </template>
          <template v-else-if="item.kind === 'github' && item.connection">
            <small>使用账号　{{ item.connection.account_label }}</small>
            <p v-if="modelNotice" role="alert">{{ modelNotice }}</p>
            <p v-else-if="!reads.some(a => a.key === 'list_open_prs')" role="alert">请联系管理员开放 PR 列表查询。</p>
            <GitHubRepositoryPicker v-else-if="!busy && !disabled" :key="item.connection.id" :binding="item.connection.id"
              :allow-details="allowDetails" :suggest-details="suggestDetails" :disabled="disabled"
              :model-label="modelLabel" @attach="attachRepository" @expired="expired" />
          </template>
          <template v-else>
            <small>使用账号　{{ item.connection?.account_label }}</small>
            <div v-if="skills.length && regular.length" class="selector" role="group" aria-label="飞书使用方式">
              <button type="button" :aria-pressed="browseSkills" :disabled="busy" @click="!browseSkills && selectSkill()">官方技能 · {{ skills.length }}</button>
              <button type="button" :aria-pressed="!browseSkills" :disabled="busy" @click="browseSkills && chooseRegular()">常用操作</button>
            </div>
            <label v-if="!browseSkills">操作<select v-model="action" :disabled="busy" @change="changeAction">
              <option disabled value="">请选择操作</option>
              <option v-for="a in regular" :key="a.key" :value="a.key">{{ a.name }}</option>
            </select></label>
            <small v-if="!browseSkills && item.kind === 'feishu'">{{ item.actions.find(a => a.key === action)?.audience }}</small>
            <FeishuSkills v-if="browseSkills && !skill" :skills="skills" :disabled="busy" @select="selectSkill" />
            <template v-else-if="skill">
              <div class="skill">
                <strong>{{ skillTitle }}</strong>
                <NButton text :disabled="busy" @click="selectSkill()">更换技能</NButton>
                <p>{{ automatic ? '描述你的目标，模型会从获批范围内选择并加载所需的飞书技能。' : skill.description }}</p>
              </div>
              <label>任务要求（可选）
                <textarea v-model="resource" aria-label="飞书任务要求" :disabled="busy" rows="3"
                  placeholder="描述你想做的事，或稍后在对话中填写。" />
                <small :role="validResource ? undefined : 'alert'">{{ taskLength }} / 500 字 · 填写的要求会随技能提交，并带入草稿。</small>
              </label>
              <p v-if="modelNotice" role="alert">{{ modelNotice }}</p>
              <template v-else-if="requiresPlan">
                <p>飞书技能在规划模式中执行。切换后保留当前草稿，不会自动提交。</p>
                <NButton type="primary" :disabled="disabled" @click="emit('plan')">切换到规划模式</NButton>
              </template>
              <NButton v-else type="primary" :loading="busy" :disabled="!validResource || disabled" @click="read">预览飞书技能</NButton>
            </template>
            <template v-else-if="selectedWrite">
              <p>用普通问答拟稿。回复后可编辑正文、核对目标并单独确认，连接器不会自动提交。</p>
              <p v-if="modelValue">请先返回草稿并移除已有的外部来源。</p>
              <NButton v-else-if="!requiresPlan" :disabled="disabled" @click="emit('ask')">切换到问答模式</NButton>
              <NButton v-else type="primary" :disabled="disabled" @click="chooseWrite">用于本次回复</NButton>
            </template>
            <template v-else-if="validAction && requiresPlan">
              <p>读取外部来源需要规划模式。切换后保留当前草稿，不会自动提交。</p>
              <NButton :disabled="disabled" @click="emit('plan')">切换到规划模式</NButton>
            </template>
            <template v-else-if="validAction">
              <label v-if="field.type !== 'hidden'">{{ field.label }}
                <input v-model="resource" :type="field.type" :disabled="busy" maxlength="2048" autocomplete="off" :placeholder="field.placeholder" />
              </label>
              <small v-if="resource && !validResource" role="alert">请核对{{ field.label }}。</small>
              <p>只向该服务请求上面指定的资料，读取后先在工作台预览。不会修改原文。</p>
              <p v-if="modelNotice" role="alert">{{ modelNotice }}</p>
              <NButton type="primary" :loading="busy" :disabled="!!modelNotice || !validResource || disabled" @click="read">仅读取此资料</NButton>
            </template>
          </template>
        </template>
      </template>
      <p v-else-if="!busy && !error">暂无获批的只读连接器，可改用附件或联系管理员开通。</p>
      <p v-if="busy" role="status">正在加载…</p>
      <NButton @click="returnToDraft">返回草稿</NButton>
    </section>
  </NModal>
  <IntegrationConnect v-if="connecting" v-bind="connecting" @close="connecting = undefined" @connected="show(selected, true)" />
</template>

<style scoped>
.source-pill{display:inline-flex;align-items:center;gap:6px;background:var(--primary-soft,#ebf5ff);border:0;color:var(--primary,#135caf);padding:6px 10px;margin:3px 0 8px;border-radius:8px;font-size:13px;max-width:100%;overflow-wrap:anywhere}
.source-pill small{display:block;color:var(--text-secondary);font-size:12px;margin-top:2px}
.source-pill>svg,.source-pill button{flex:none}
button.source-pill,.source-pill button{cursor:pointer}
.source-pill button{display:flex;border:0;background:none;color:inherit}
.sources{display:grid;grid-template-columns:minmax(0,1fr);gap:13px;max-height:73dvh;overflow:auto;overflow-wrap:anywhere}
.sources p{margin:0;color:var(--text-secondary)}
.sources label{display:grid;gap:6px}
.sources :is(input,select,textarea){font:inherit;color:inherit;min-width:0;width:100%;background:var(--surface);border:1px solid var(--border-soft);border-radius:7px;padding:8px;box-sizing:border-box}
.sources textarea{resize:vertical}
.skill{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:6px;padding:12px;background:var(--surface-sunken);border-radius:10px}
.skill p{grid-column:1/-1;font-size:13px}
.selector{display:flex;gap:4px;padding:4px;background:var(--surface-sunken);border-radius:9px}
.selector button{flex:1;padding:6px;border:1px solid transparent;border-radius:7px;font:inherit;color:var(--text-secondary);background:transparent;cursor:pointer}
.selector button[aria-pressed=true]{border-color:var(--border-soft);background:var(--surface);color:var(--text-primary);font-weight:600}
.excerpt{max-height:28dvh;overflow:auto;white-space:pre-wrap;padding:12px;background:var(--surface-subtle,#f5f9fc);border-radius:8px}
.sources [role=alert]{color:#a34126}
</style>

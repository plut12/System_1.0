<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { NButton, NModal, useMessage } from 'naive-ui'
import { ArrowUpRight, Cable, FolderOpen, GitPullRequest, Monitor, Plus, RefreshCw, Search } from 'lucide-vue-next'
import { formatTime, type Page } from '../api/client'
import { listTools, type ToolDefinition } from '../api/tools'
import { listSpaces, type Workspace, type WorkspaceChoice } from '../api/workspaces'
import {
  disconnectIntegration, effectLabel, listConnectorCatalog, type ConnectorCatalog, type Integration,
} from '../api/integrations'
import { connectorCards, connectorStatus, feishuCliSkills, matchesConnector, type ConnectorCard } from '../lib/connectorCatalog'
import { beginConnection, type ConnectionDialog } from '../lib/integrationCallback'
import { toolGroups } from '../lib/toolShortcuts'
import { useAuth } from '../stores/auth'
import ToolShortcuts from './ToolShortcuts.vue'
import IntegrationAdmin from './IntegrationAdmin.vue'
import IntegrationConnect from './IntegrationConnect.vue'
import IntegrationHistory from './IntegrationHistory.vue'
import FeishuConnectorDialog from './FeishuConnectorDialog.vue'
import FeishuMark from './FeishuMark.vue'
import WorkspaceFiles from './WorkspaceFiles.vue'
import type { MemberLayout } from '../api/catalogLayouts'
import { projectLayout } from '../lib/catalogLayout'
import CatalogCategories from './CatalogCategories.vue'
import CatalogHighlights from './CatalogHighlights.vue'

const props = defineProps<{ query: string; canManage: boolean; layout?: MemberLayout }>()
const emit = defineEmits<{ clear: []; refreshLayout: [] }>()
const auth = useAuth(), route = useRoute(), router = useRouter(), toast = useMessage()
const mine = computed(() => route.query.view === 'mine')
const chat = computed(() => auth.can('chat:use'))
const canUseDevice = computed(() => chat.value && auth.can('files:read'))
const canPair = computed(() => canUseDevice.value && auth.can('files:write'))
const catalog = ref<ConnectorCatalog>({ items: [], devices: [], templates: [] })
const category = defineModel<string>('category', { required: true })
const tools = ref<ToolDefinition[]>([])
const toolError = ref(''), catalogError = ref(''), busy = ref(false), toolBusy = ref(false)
const managing = ref(false), connecting = shallowRef<ConnectionDialog>(), detail = ref<ConnectorCard>()
const account = computed(() => detail.value?.service)
const feishu = computed(() => detail.value?.id === 'feishu' && (!account.value || account.value.kind === 'feishu'))
let pendingSample: { index?: number; action: string } | undefined
const disconnecting = ref(false), confirmDisconnect = ref(false)
const currentSpace = ref<WorkspaceChoice>(), pickingSpace = ref(false), spaces = ref<Page<Workspace>>()
const loadingSpaces = ref(false), spaceError = ref('')
let catalogEpoch = 0, spaceEpoch = 0, alive = true
const term = computed(() => props.query.trim().toLowerCase())
const matches = (...parts: (string | null | undefined)[]) =>
  parts.some(value => value?.toLowerCase().includes(term.value))
const cards = computed(() => connectorCards(catalog.value, mine.value))
const groups = computed(() => projectLayout(props.layout, 'apps', cards.value, app => app.category))
const current = computed(() => !mine.value ? groups.value.categories.find(item => item.id === category.value) : undefined)
const apps = computed(() => (current.value?.entries || cards.value).filter(app => matchesConnector(app, term.value)))
const devices = computed(() => canUseDevice.value ? catalog.value.devices.filter(({ space, binding }) =>
  matches('桌面目录 本地目录 设备 工作空间 文件夹', space.name, binding.device_name, binding.root_name)) : [])
const connectedCount = computed(() => connectorCards(catalog.value, true).length +
  (canUseDevice.value ? catalog.value.devices.length : 0))
const pairEntry = computed(() => canPair.value && !mine.value && matches('桌面目录 本地目录 设备 工作空间 文件夹'))
const hasDevices = computed(() => !!(devices.value.length || pairEntry.value))
const hasShortcuts = computed(() => !mine.value && (toolGroups(tools.value, props.query).length > 0 ||
  props.layout?.blocks.some(item => item.surface === 'tools' && item.id === category.value)))

function openAdmin() {
  if (props.canManage) managing.value = true
}
defineExpose({ openAdmin })

function changeView(personal: boolean) {
  if (personal === mine.value) return
  emit('clear')
  void router.push({ path: '/agents', query: { ...route.query, block: undefined, view: personal ? 'mine' : undefined } })
}
async function loadTools() {
  if (toolBusy.value) return
  toolBusy.value = true
  toolError.value = ''
  try { tools.value = await listTools() }
  catch (error) { toolError.value = (error as Error).message }
  finally { toolBusy.value = false }
}
function refreshCatalog() {
  if (!mine.value) emit('refreshLayout')
  void loadCatalog()
}
async function loadCatalog() {
  const epoch = ++catalogEpoch
  busy.value = true
  catalogError.value = ''
  try {
    const data = await listConnectorCatalog()
    if (epoch !== catalogEpoch) return
    catalog.value = data
    if (category.value && !current.value && !props.layout?.blocks.some(block =>
      block.surface === 'tools' && block.id === category.value)) category.value = ''
  } catch (error) {
    if (epoch !== catalogEpoch) return
    catalog.value = { items: [], devices: [], templates: [] }
    catalogError.value = (error as Error).message
  } finally { if (epoch === catalogEpoch) busy.value = false }
}
async function pickSpace(page = 1) {
  const epoch = ++spaceEpoch
  pickingSpace.value = true
  spaceError.value = ''
  loadingSpaces.value = true
  try {
    const data = await listSpaces('', page)
    if (epoch === spaceEpoch) spaces.value = data
  } catch (error) { if (epoch === spaceEpoch) spaceError.value = (error as Error).message }
  finally { if (epoch === spaceEpoch) loadingSpaces.value = false }
}
function showDetail(item: ConnectorCard) {
  confirmDisconnect.value = false
  detail.value = item
}
function supplementSend() {
  const item = account.value, conn = item?.connection
  if (!item || !conn?.missing_send_scopes?.length || connecting.value) return
  pendingSample = undefined
  detail.value = undefined
  connecting.value = { item, sendGrant: { connection_id: conn.id, scopes: conn.missing_send_scopes } }
}
function useApp(item: Integration, example?: number, savedAction?: string) {
  if (!item.actions.length || connecting.value) return
  if (item.auth_mode === 'cli' && !item.cli_ready) {
    toast.warning('服务端飞书 CLI 未就绪，请联系管理员检查安装。')
    return
  }
  const sample = example === undefined ? undefined : detail.value?.template?.examples[example]
  pendingSample = undefined
  detail.value = undefined
  if ((example === undefined || item.kind === 'feishu') && item.connection?.status !== 'connected') {
    if (sample && example !== undefined) pendingSample = { index: example, action: sample.action }
    else if (savedAction && feishuCliSkills(item).some(skill => skill.key === savedAction)) pendingSample = { action: savedAction }
    connecting.value = beginConnection(item)
  } else if (chat.value) {
    void router.push({ path: '/', query: {
      integration: item.id, example: example === undefined ? undefined : String(example),
      action: item.kind === 'feishu' ? savedAction ?? sample?.action : undefined,
    } })
  }
}
function appIcon(card: ConnectorCard) {
  const kind = card.service?.kind ?? card.id
  return kind === 'github' ? GitPullRequest : kind === 'feishu' ? FeishuMark : Cable
}
function cardAction(card: ConnectorCard) {
  const item = card.service
  if (!item) return '了解详情'
  if (item.auth_mode === 'cli' && !item.cli_ready) return '查看详情'
  if (mine.value || !item.actions.length || (!chat.value && item.connection)) return '管理'
  return !item.connection ? '连接' : item.connection.status === 'expired' ? '重新连接' : '去试试'
}
function activate(card: ConnectorCard) {
  if (!card.service || mine.value || !card.service.actions.length || !chat.value
    || (card.service.auth_mode === 'cli' && !card.service.cli_ready)) showDetail(card)
  else useApp(card.service)
}
async function disconnect() {
  const item = account.value
  if (!item?.connection || !confirmDisconnect.value || disconnecting.value) return
  disconnecting.value = true
  try {
    await disconnectIntegration(item.id, item.connection.id)
    if (!alive) return
    detail.value = undefined
    toast.success('已断开此账号')
    await loadCatalog()
  } catch (error) {
    if (alive) toast.error((error as Error).message)
  } finally { disconnecting.value = false }
}
async function onConnected() {
  const item = connecting.value?.item
  const sample = pendingSample
  pendingSample = undefined
  connecting.value = undefined
  await loadCatalog()
  if (!alive || connecting.value || detail.value || item?.id !== 'feishu' || item.kind !== 'feishu') return
  const card = cards.value.find(entry => entry.id === item.id)
  if (card?.service?.connection?.status !== 'connected') return
  if (sample && sample.index === undefined && feishuCliSkills(card.service).some(skill => skill.key === sample.action))
    useApp(card.service, undefined, sample.action)
  else if (sample && sample.index !== undefined && card.examples.some(e => e.index === sample.index)
      && card.template?.examples[sample.index]?.action === sample.action) useApp(card.service, sample.index, sample.action)
  else showDetail(card)
}
onMounted(() => { void loadTools(); void loadCatalog() })
onBeforeUnmount(() => { alive = false; catalogEpoch++; spaceEpoch++ })
</script>

<template>
  <div class="connections">
    <div class="switcher">
      <div class="catalog-view-tabs" role="group" aria-label="工具与连接分组">
        <button type="button" :aria-pressed="!mine" @click="changeView(false)">发现</button>
        <button type="button" :aria-pressed="mine" @click="changeView(true)">我的连接
          <span v-if="!catalogError && !busy">{{ connectedCount }}</span>
        </button>
      </div>
      <div class="connection-actions">
        <IntegrationHistory v-if="mine && chat" />
        <NButton text :loading="busy" aria-label="刷新连接状态" title="刷新连接状态" @click="refreshCatalog"><RefreshCw :size="16" /></NButton>
      </div>
    </div>
    <section v-if="apps.length || current || busy || catalogError || (canManage && !mine && !term)" aria-labelledby="apps-heading" :aria-busy="busy">
      <div class="group-title">
        <h2 id="apps-heading">{{ mine ? '我的账号' : '应用连接器' }}</h2>
        <small>{{ mine ? '只显示本人的账号' : '连接后，在对话中选择本次使用范围' }}</small>
      </div>
      <p v-if="catalogError" class="agent-error" role="alert">无法加载连接。{{ catalogError }} <NButton text @click="loadCatalog">重试</NButton></p>
      <p v-else-if="busy && !apps.length" role="status">正在加载连接…</p>
      <CatalogHighlights v-if="!mine && !term && !busy && !catalogError" :groups="groups.highlights" @open="showDetail">
        <template #icon="{ item }"><component :is="appIcon(item)" :size="21" /></template>
      </CatalogHighlights>
      <CatalogCategories v-if="!mine && (groups.categories.length || canManage)" v-model="category" :options="groups.categories"
        label="连接器分类" surface="apps" :custom="layout?.custom" :editable="canManage" />
      <p v-if="current && !apps.length && !busy && !catalogError">此分类没有匹配的连接器。<NButton text @click="category = ''">{{ term ? '在全部中搜索' : '查看全部分类' }}</NButton></p>
      <div class="connector-grid">
        <article v-for="app in apps" :key="app.id" class="connector-card">
          <button class="overview" type="button" :aria-label="'查看' + app.name + '详情'" @click="showDetail(app)">
            <span class="symbol" :class="app.service?.kind ?? app.id"><component :is="appIcon(app)" :size="23" /></span>
            <span class="title"><strong>{{ app.name }}</strong><small>{{ app.category }}</small></span>
            <span v-if="current?.notes.get(app.id)" class="catalog-recommendation">{{ current.notes.get(app.id) }}</span>
            <span v-if="mine && app.service?.connection" class="summary">
              {{ app.service.connection.account_label }} · {{ app.service.connection.last_used_at ? '上次使用 ' + formatTime(app.service.connection.last_used_at) : '尚未使用' }}
            </span>
            <span v-else-if="app.service?.kind === 'github' && !app.service.connection" class="summary">
              只读 · {{ app.service.actions.map(action => action.name).join('、') }}。点击连接后在 GitHub 授权。
            </span>
            <span v-else class="summary">{{ app.description }}</span>
          </button>
          <div class="card-footer">
            <span class="status" :class="app.service?.actions.length ? app.service.connection?.status : undefined">{{ app.service?.auth_mode === 'cli' && !app.service.cli_ready ? 'CLI 未就绪' : connectorStatus(app.service) }}</span>
            <NButton size="small" :type="app.service && !app.service.connection ? 'primary' : 'default'" :disabled="busy"
              @click="activate(app)">
              <template v-if="app.service && !app.service.connection && app.service.actions.length" #icon><Plus :size="15" aria-hidden="true" /></template>
              {{ cardAction(app) }}
            </NButton>
          </div>
        </article>
      </div>
    </section>
    <section v-if="hasDevices" class="devices" aria-labelledby="devices-heading">
      <div class="group-title"><h2 id="devices-heading">空间设备</h2><small>按项目空间管理本地目录</small></div>
      <article v-for="{space, binding} in devices" :key="binding.id" class="entry">
        <span class="symbol pc"><Monitor :size="23" /></span>
        <div class="info">
          <strong>{{ binding.device_name || '桌面目录' }} · {{ space.name }}</strong>
          <p>{{ binding.root_name || '等待连接电脑上的目录' }}
            <span v-if="binding.pending_writes"> · {{ binding.pending_writes }} 项待写回</span>
            <span v-if="binding.conflicts"> · {{ binding.conflicts }} 项冲突</span>
            <span v-if="binding.create_only"> · 仅新建</span>
          </p>
        </div>
        <span class="status" :class="binding.online ? 'connected' : 'expired'">{{ binding.status === 'pairing' ? '正在配对' : binding.online ? '设备在线' : '设备离线' }}</span>
        <NButton @click="currentSpace = space">查看空间</NButton>
      </article>
      <article v-if="pairEntry" class="entry pair">
        <span class="symbol folder"><FolderOpen :size="23" /></span>
        <div class="info"><strong>连接桌面目录</strong><p>先选择项目空间，再配对电脑。可按需引用文件和查看成果写回状态。</p></div>
        <NButton @click="pickSpace()">选择空间</NButton>
      </article>
    </section>
    <p v-if="toolError && !mine" class="agent-error" role="alert">{{ toolError }} <NButton text @click="loadTools">重试</NButton></p>
    <ToolShortcuts v-if="hasShortcuts" v-model:category="category" :tools="tools" :query="query" :layout="layout" :editable="canManage" />
    <div v-if="!busy && !toolBusy && !catalogError && (mine || !toolError) && !current && !apps.length && !hasDevices && !hasShortcuts" class="catalog-no-results">
      <Search :size="28" />
      <h3>{{ term ? '没有找到匹配内容' : mine ? '还没有连接账号或设备' : '暂无已开放的服务或工具' }}</h3>
      <p>{{ term ? '试试其他服务名称或任务关键词。' : mine ? '到发现页选择已开放的服务或使用内置工具。' : '管理员开放服务后，你可以在这里连接。' }}</p>
      <NButton v-if="term" @click="emit('clear')">清除筛选</NButton>
      <NButton v-else-if="mine" @click="changeView(false)">浏览可用服务</NButton>
    </div>
    <IntegrationAdmin v-if="managing && canManage" @close="managing = false" @changed="refreshCatalog" />
    <IntegrationConnect v-if="connecting" v-bind="connecting" @connected="onConnected" @close="connecting = undefined" />
    <FeishuConnectorDialog v-if="detail && feishu && !confirmDisconnect" :card="detail" :chat="chat" :can-manage="canManage"
      @close="detail = undefined" @configure="detail = undefined; openAdmin()" @supplement="supplementSend"
      @use="(index, skill) => account && useApp(account, index, skill)" @disconnect="confirmDisconnect = true" />
    <NModal v-else-if="detail" :show="true" preset="card" :title="detail.name" class="service-modal"
      :style="{ width: 'min(520px, 94vw)' }" :mask-closable="!disconnecting" :close-on-esc="!disconnecting" :closable="!disconnecting"
      @update:show="detail = undefined">
      <template v-if="confirmDisconnect && account?.connection">
        <p>确认{{ feishu ? '解绑' : '断开' }} {{ account.name }} 的账号「{{ account.connection.account_label }}」？</p>
          <p v-if="account.auth_mode === 'cli'">解绑将移除此海工账号的飞书 CLI 配置。</p>
        <p>断开后，使用此账号的任务和回答将无法继续查看。重新连接不会恢复这些副本。已交付的文件或已发送的内容不会自动撤回。</p>
        <div class="account-actions">
          <NButton :disabled="disconnecting" @click="confirmDisconnect = false">取消</NButton>
          <NButton type="error" :loading="disconnecting" @click="disconnect">{{ feishu ? '确认解绑' : '确认断开' }}</NButton>
        </div>
      </template>
      <div v-else class="detail">
        <div class="detail-intro">
          <span class="symbol" :class="account?.kind ?? detail.id"><component :is="appIcon(detail)" :size="23" /></span>
          <div>
            <span class="status" :class="account?.actions.length ? account.connection?.status : undefined">{{ connectorStatus(account) }}</span>
            <p>{{ detail.description }}</p>
          </div>
        </div>
        <p v-if="!account" class="setup">{{ detail.template?.setup || '请联系管理员配置并开放此应用。' }}</p>
        <template v-else>
          <p v-if="account.connection">使用账号　{{ account.connection.account_label }}</p>
          <section v-if="account.actions.length" class="access">
            <strong>已开放的操作</strong>
            <p v-for="action in account.actions" :key="action.key">{{ effectLabel[action.effect] }} · {{ action.name }} <span v-if="action.audience">（{{ action.audience }}）</span></p>
            <p v-if="account.kind === 'github'">在对话中选择一个仓库。仅查询开放的 PR，不会提交或推送代码。</p>
          </section>
        </template>
        <section v-if="detail.examples.length" class="examples">
          <strong>试试这样用</strong>
          <small v-if="account && chat">点击示例带入对话草稿，确认发送后才执行。</small>
          <div v-for="example in detail.examples" :key="example.index">
            <button v-if="account && chat" type="button"
              @click="useApp(account, example.index)">
              {{ example.draft }} <ArrowUpRight :size="16" aria-hidden="true" />
            </button>
            <p v-else>{{ example.draft }}</p>
          </div>
        </section>
        <div class="account-actions">
          <NButton v-if="!account && canManage" @click="detail = undefined; openAdmin()">查看接入管理</NButton>
          <NButton v-if="account?.connection" @click="confirmDisconnect = true">断开账号</NButton>
          <NButton v-if="account && account.actions.length && (chat || account.connection?.status !== 'connected')" type="primary" @click="useApp(account)">
            {{ !account.connection ? '连接' : account.connection.status === 'expired' ? '重新连接' : '去试试' }}
          </NButton>
        </div>
      </div>
    </NModal>
    <NModal v-model:show="pickingSpace" preset="card" title="选择要连接的项目空间" :style="{ width: 'min(440px, 94vw)' }">
      <p v-if="loadingSpaces" role="status">正在加载项目空间…</p>
      <p v-else-if="spaceError" role="alert">{{ spaceError }} <NButton text @click="pickSpace()">重试</NButton></p>
      <template v-else-if="spaces?.items.length">
        <button v-for="space in spaces.items" :key="space.id" type="button" class="space-entry"
          @click="pickingSpace = false; currentSpace = space">{{ space.name }}</button>
        <div v-if="spaces.total > spaces.page_size" class="account-actions">
          <NButton size="small" :disabled="spaces.page <= 1" @click="pickSpace(spaces.page - 1)">上一页</NButton>
          <NButton size="small" :disabled="spaces.page * spaces.page_size >= spaces.total" @click="pickSpace(spaces.page + 1)">下一页</NButton>
        </div>
      </template>
      <p v-else>暂无可用空间，请先在工作台新建项目空间。</p>
    </NModal>
    <WorkspaceFiles v-if="currentSpace" :space="currentSpace" initial-tab="local" disabled
      @close="currentSpace = undefined; loadCatalog()" />
  </div>
</template>

<style scoped>
.switcher, .group-title, .account-actions, .connection-actions { display:flex; align-items:center; justify-content:space-between; gap:12px; flex-wrap:wrap; }
.switcher { border-bottom:1px solid var(--border); margin-bottom:22px; }
.switcher .catalog-view-tabs button { padding:6px 0 12px; margin-bottom:-1px; border-bottom:2px solid transparent; }
.switcher .catalog-view-tabs button[aria-pressed=true] { color:var(--accent); border-color:currentColor; }
.switcher .catalog-view-tabs span { background:var(--surface-raised); border-radius:5px; padding:1px 6px; }
.group-title { margin-bottom:8px; }
.group-title h2 { margin:0; font-size:17px; }
.group-title small, .status { color:var(--text-muted); font-size:13px; }
.connector-grid { display:grid; grid-template-columns:repeat(auto-fill,minmax(min(276px,100%),1fr)); gap:14px; }
.connector-card { display:flex; flex-direction:column; justify-content:space-between; min-width:0; border:1px solid var(--border-soft); border-radius:15px; background:var(--surface); }
.connector-card:hover,.connector-card:focus-within { border-color:var(--border-accent); background:var(--surface-sunken); }
.overview,.examples button { border:0; font:inherit; color:inherit; background:none; text-align:left; cursor:pointer; overflow-wrap:anywhere; }
.overview { width:100%; flex:1; display:grid; align-items:center; align-content:start; grid-template-columns:42px minmax(0,1fr); gap:12px; padding:18px 18px 0; border-radius:15px 15px 0 0; }
.overview:focus-visible,.examples button:focus-visible { outline:2px solid var(--focus-ring); outline-offset:2px; }
.overview .catalog-recommendation { grid-column:1/-1; margin-top:0 }
.title strong { display:block; color:var(--text-primary); font-size:16px; }
.title small,.examples small { display:block; color:var(--text-muted); margin-top:3px; font-size:13px; }
.summary { display:-webkit-box; -webkit-box-orient:vertical; -webkit-line-clamp:2; grid-column:1/-1; overflow:hidden; line-height:1.65; font-size:14px; color:var(--text-secondary); }
.card-footer { display:flex; align-items:center; justify-content:space-between; gap:8px; flex-wrap:wrap; padding:16px 18px; }
.symbol.github { background:var(--text-primary); color:var(--surface); }
.symbol.feishu { background:var(--surface-raised); }
.symbol.feishu svg { width:32px; height:32px; }
.symbol.mcp,.symbol.remote-mcp { background:var(--violet-soft); color:var(--violet); }
.devices { margin-top:28px; }
.detail { max-height:72dvh; overflow:auto; padding:3px; overflow-wrap:anywhere; color:var(--text-secondary); }
.detail p { margin:5px 0; }
.detail-intro { display:grid; grid-template-columns:42px minmax(0,1fr); gap:14px; }
.detail strong { font-weight:650; color:var(--text-primary); }
.examples,.setup,.access { margin-top:16px; }
.detail .setup,.access { padding:13px 15px; border-radius:10px; background:var(--surface-sunken); font-size:14px; }
.detail .setup { margin-top:14px; }
.examples button,.examples p { display:flex; align-items:center; justify-content:space-between; gap:10px; width:100%; box-sizing:border-box; padding:11px 13px; margin:8px 0; background:var(--surface-raised); border-radius:9px; }
.examples button:hover { color:var(--accent); background:var(--accent-soft); }
.examples button svg { flex:none; }
.account-actions:empty { display:none; }
.entry { display:grid; align-items:center; grid-template-columns:42px minmax(0,1fr) minmax(112px,auto) 96px; gap:16px; padding:17px 2px; border-bottom:1px solid var(--border-soft); }
.entry:last-child { margin-bottom:28px; }
.entry.pair > .n-button { grid-column:4; }
.symbol { display:grid; place-items:center; height:42px; width:42px; background:var(--accent-soft); color:var(--accent); border-radius:11px; }
.symbol.pc { color:var(--violet); background:var(--violet-soft); }
.symbol.folder { color:var(--success); background:var(--success-soft); }
.info strong { font-size:15px; font-weight:650; color:var(--text-primary); }
.space-entry { font-family:inherit; border:0; background:none; padding:0; text-align:left; cursor:pointer; }
.space-entry:hover { color:var(--accent); }
.space-entry:focus-visible { outline:2px solid var(--focus-ring); outline-offset:3px; }
.info,.space-entry,.service-modal p { overflow-wrap:anywhere; }
.info p { margin:4px 0 0; font-size:14px; color:var(--text-secondary); }
.status::before { content:''; display:inline-block; width:7px; height:7px; margin-right:7px; border-radius:50%; background:currentColor; }
.connected { color:var(--success); }
.expired { color:var(--warning); }
.account-actions { margin-top:20px; justify-content:flex-end; }
.space-entry { width:100%; padding:12px 6px; color:var(--text-primary); border-bottom:1px solid var(--border-soft); }
@media (max-width:740px) {
  .group-title { gap:4px; }
  .entry { grid-template-columns:42px minmax(0,1fr) auto; gap:8px 10px; padding:14px 0; }
  .entry .info { grid-column:2/4; }
  .entry .status { grid-column:2; }
  .entry .n-button,.entry.pair > .n-button { grid-column:3; }
  .entry .n-button { font-size:13px; padding:0 10px; }
  .info p { font-size:13px; }
}
</style>

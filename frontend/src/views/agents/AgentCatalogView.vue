<!-- 展示专家、技能和工具目录，支持查询个人收藏、查看能力详情并发起会话。 -->
<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { NButton, NInput, NModal, NSpin, useMessage } from 'naive-ui'
import { ArrowUpRight, Bookmark, Bot, Check, FileDown, FilePenLine, FileText, Layers, ListChecks, Plus, RefreshCw, Search, Settings2, Wrench } from 'lucide-vue-next'
import { agentCatalog, type AgentDefinition } from '../../api/agents'
import { useAuth } from '../../stores/auth'
import { useConversations } from '../../stores/conversations'
import { setSkillAuto, skillDetail } from '../../api/skills'
import { recommendedSkills, skillSuites, type MarketSkill, type SkillSuite } from '../../api/skillMarket'
import type { ChatSkill } from '../../api/conversation'
import { listTools, type ToolDefinition } from '../../api/tools'
import { addToLibrary, listLibrary, removeFromLibrary, type LibraryItem, type LibraryKind } from '../../api/capabilityLibrary'
import ExpertAvatar from '../../components/ExpertAvatar.vue'
import ExpertDetail from '../../components/ExpertDetail.vue'
import SkillDetail from '../../components/SkillDetail.vue'
import SkillHubPanel from '../../components/SkillHubPanel.vue'
import SkillSuites from '../../components/SkillSuites.vue'

import { initialCapabilityText, skillChoice, toolChoice, type CapabilityChoice } from '../../api/turnCapabilities'
import { draftKey, readConversationDraft, writeConversationDraft } from '../../lib/conversationDrafts'
const destination = ref('')
const router = useRouter(), route = useRoute(), auth = useAuth(), chats = useConversations(), toast = useMessage()
type Tab = 'agents' | 'skills' | 'tools'
interface Entry {
  key: string; name: string; description: string; category: string; tags: string[]; meta: string
  icon: typeof Bot; agent?: AgentDefinition; skill?: MarketSkill; tool?: ToolDefinition
}
const tabs = [{ key: 'agents', label: 'Agent', display: '专家', icon: Bot, permission: 'agents:use' },
  { key: 'skills', label: '技能', display: '技能', icon: Layers, permission: 'skills:use' },
  { key: 'tools', label: 'Tool', display: '工具', icon: Wrench, permission: 'agents:use' }] as const
const marketTabs = [{ key: 'recommended', label: '推荐' }, { key: 'skillhub', label: 'SkillHub' }, { key: 'suites', label: '套件' }] as const
const marketTab = ref<(typeof marketTabs)[number]['key']>('recommended')
const hubTotal = ref<number | null>(null), featurePage = ref(0)
const suites = ref<SkillSuite[]>([]), suitesBusy = ref(false), suitesError = ref('')
let suitesEpoch = 0
/** tab: 从路由恢复已授权分类，无权访问的标签不能仅凭查询参数开启。 */
const tab = computed<Tab>(() => {
  const requested = tabs.find(/** 按稳定标识匹配或排除当前目标，避免标题重名造成错选。 */ item => item.key === route.query.tab)
  return requested && auth.can(requested.permission) ? requested.key : auth.can('agents:use') ? 'agents' : 'skills'
})
/** label: 读取当前分类对应的名称，统一列表与详情文案。 */
const label = computed(() => tabs.find(/** 按稳定标识匹配或排除当前目标，避免标题重名造成错选。 */ item => item.key === tab.value)!.label)
/** canManage: 同时要求内置管理员身份及 Agent、Skill 管理权限。 */
const canManage = computed(() => auth.user?.is_system_admin && auth.can('agents:manage') && auth.can('skills:manage'))
const canSummon = computed(() => auth.can('chat:use') && auth.can('agents:use'))
const agents = ref<AgentDefinition[]>([]), skills = ref<MarketSkill[]>([]), tools = ref<ToolDefinition[]>([])
const selected = ref<Entry | null>(null), show = ref(false), category = ref('全部')
const skillExamples = ref<string[]>([]), skillDetailError = ref(''), loadingSkillExamples = ref(false)
const savingAuto = ref(false)
async function toggleSkillAuto(skill: ChatSkill) {
  savingAuto.value = true
  try { skill.auto_enabled = (await setSkillAuto(skill.id, !skill.auto_enabled)).auto_enabled }
  catch (error) { toast.error((error as Error).message) }
  finally { savingAuto.value = false }
}
let skillDetailEpoch = 0
const loading = ref(false), summoning = ref(false), error = ref(''), search = ref('')
const library = ref<LibraryItem[]>([]), pending = ref(new Set<string>()), sort = ref('recommended')
const expertType = ref<'agent' | 'team'>('agent')
/** mine: 从路由读取个人能力视图，工具目录不提供个人添加语义。 */
const mine = computed(() => route.query.view === 'mine' && tab.value !== 'tools')
/** displayLabel: 取得当前分类的展示用名称，避免专家与后台定义名称混淆。 */
const displayLabel = computed(() => tab.value === 'agents' && !mine.value && expertType.value === 'team'
  ? '专家团' : tabs.find(item => item.key === tab.value)!.display)
/** personalLabel: 按专家或技能分类生成个人引用入口文案。 */
const personalLabel = computed(() => tab.value === 'agents' ? '我的专家' : '已添加技能')
/** 从专家或技能卡片取得持久定义 ID，用于个人能力库引用，不能用显示名称代替。 */
function ident(item: Entry) { return item.agent?.id || item.skill?.id }
/** 检查当前分类下是否已添加对应定义，个人添加状态不代表运行版本锁。 */
function saved(item: Entry) { return library.value.some(/** 同时比较目标类型和定义 ID，避免专家与技能引用被混同。 */ row => row.kind === tab.value && row.definition_id === ident(item)) }
/** savedCount: 根据个人库真实引用统计当前分类已添加数量。 */
const savedCount = computed(() => entries.value.filter(saved).length
  + (tab.value === 'skills' ? suites.value.filter(item => item.installed).length : 0))
const detailSaving = computed(() => !!selected.value && pending.value.has(ident(selected.value) || ''))
/** entries: 将专家、技能、工具适配为统一卡片结构，保留各自真实能力字段。 */
const entries = computed<Entry[]>(() => tab.value === 'agents' ? agents.value.map(/** 提取记录的分类字段，外层再去重形成实际分类导航。 */ agent => ({
  key: agent.key, name: agent.name, description: agent.presentation?.description || agent.description,
  category: agent.presentation?.category_label || agent.category, tags: agent.tags,
  meta: agent.release_no ? `发布 v${agent.release_no}` : agent.presentation?.source_version || '',
  icon: FilePenLine, agent,
})) : tab.value === 'skills' ? skills.value.map(/** 把专家、技能和工具目录记录适配为所需列表或选项，保留稳定标识及真实状态。 */ skill => ({
  key: skill.key, name: skill.name, description: skill.description, category: skill.category,
  tags: [skill.category], meta: `${skill.release_no ? '发布 v' + skill.release_no : 'v' + skill.version} · ${skill.chat_available ? '可在对话中使用' : '由 Agent 调用'}`, icon: skill.stage === 'reviewing' ? ListChecks : Layers, skill,
})) : tools.value.filter(tool => tool.direct_supported || canManage.value).map(/** 提取记录的分类字段，外层再去重形成实际分类导航。 */ tool => ({
  key: tool.key, name: tool.name, description: tool.description, category: tool.category,
  tags: tool.output_formats, meta: tool.available ? (tool.invocation_mode === 'planner' ? '已接入 · 规划执行' : '已接入 · 随 Agent 使用') : '暂不可用', icon: tool.key === 'export-pdf' ? FileDown : FileText, tool,
})))
const typeEntries = computed(() => tab.value === 'agents' && !mine.value
  ? entries.value.filter(item => (item.agent?.expert_type ?? 'agent') === expertType.value)
  : entries.value)
/** categories: 从当前目录提取并去重分类标签，不硬编码不存在的市场分类。 */
const categories = computed(() => ['全部', ...new Set(typeEntries.value.map(item => item.category).filter(Boolean))])
/** filtered: 组合个人引用、分类、搜索和排序条件，排序只作用于派生列表。 */
const filtered = computed(() => {
  const result = typeEntries.value.filter(/** 按当前搜索文本匹配名称、说明或标签，输入与目标统一规范化后比较。 */ item => (!mine.value || saved(item)) && (category.value === '全部' || item.category === category.value)
    && `${item.name} ${item.agent?.presentation?.alias || ''} ${item.description} ${item.key} ${item.tags.join(' ')}`.toLocaleLowerCase().includes(search.value.trim().toLocaleLowerCase()))
  if (tab.value === 'agents') return result
  if (tab.value === 'skills' && sort.value === 'recommended') result.sort((a, b) =>
    Number(!!b.skill?.featured) - Number(!!a.skill?.featured)
    || (b.skill?.use_count || 0) - (a.skill?.use_count || 0)
    || (b.skill?.install_count || 0) - (a.skill?.install_count || 0)
    || (b.skill?.updated_at || '').localeCompare(a.skill?.updated_at || ''))
  if (sort.value === 'name') result.sort(/** 按中文名称比较目录项，仅排序当前派生列表，不改写服务端顺序。 */ (a, b) => a.name.localeCompare(b.name, 'zh-CN'))
  if (sort.value === 'newest') result.sort((a, b) => (b.skill?.updated_at || '').localeCompare(a.skill?.updated_at || ''))
  if (sort.value === 'uses') result.sort((a, b) => (b.skill?.use_count || 0) - (a.skill?.use_count || 0))
  if (sort.value === 'additions') result.sort((a, b) => (b.skill?.install_count || 0) - (a.skill?.install_count || 0))
  return result
})
const featured = computed(() => entries.value.filter(item => item.skill?.featured))
const featuredCards = computed(() => Array.from({ length: Math.min(featured.value.length, 2) }, (_, index) =>
  featured.value[(featurePage.value + index) % featured.value.length]!))
const showLocal = computed(() => tab.value !== 'skills' || mine.value || marketTab.value === 'recommended')
const localCount = computed(() => entries.value.filter(item =>
  `${item.name} ${item.description} ${item.key} ${item.category}`.toLocaleLowerCase().includes(search.value.trim().toLocaleLowerCase())).length)
const suiteCount = computed(() => suites.value.filter(item => item.available &&
  [item.name, item.description, item.source, ...item.skills.map(skill => skill.name)].some(value =>
    value.toLocaleLowerCase().includes(search.value.trim().toLocaleLowerCase()))).length)

async function loadSuites() {
  const epoch = ++suitesEpoch
  suitesBusy.value = true; suitesError.value = ''
  try {
    const result = await skillSuites()
    if (epoch === suitesEpoch) suites.value = result.items
  } catch (e) { if (epoch === suitesEpoch) suitesError.value = (e as Error).message }
  finally { if (epoch === suitesEpoch) suitesBusy.value = false }
}

function updateSuite(suite: SkillSuite) {
  suites.value = suites.value.map(item => item.id === suite.id ? suite : item)
}

function openSuiteSkill(id: string) {
  const item = entries.value.find(item => item.skill?.id === id)
  if (item) open(item)
}
let loadEpoch = 0
/** 并行读取当前目录与个人引用，使用加载代次避免切换分类后采用旧结果。 */
async function load() {
  const epoch = ++loadEpoch, current = tab.value
  loading.value = true; error.value = ''
  try {
    const [additions, data] = await Promise.all([listLibrary().catch(() => null), current === 'agents'
      ? agentCatalog().then(/** 从成功目录响应提取实际记录列表，失败仍沿原 Promise 链向上抛出。 */ result => result.items) : current === 'skills' ? recommendedSkills().then(result => result.items) : listTools()])
    if (epoch !== loadEpoch) return
    if (additions) library.value = additions.items
    if (current === 'agents') agents.value = data as AgentDefinition[]
    else if (current === 'skills') skills.value = data as MarketSkill[]
    else tools.value = data as ToolDefinition[]
  } catch (e) { if (epoch === loadEpoch) error.value = (e as Error).message }
  finally { if (epoch === loadEpoch) loading.value = false }
}
/** 切换专家、技能或工具分类，重置筛选并按需刷新对应目录。 */
function changeTab(value: Tab) {
  if (value !== tab.value) void router.push({ path: '/agents', query: value === 'agents' ? {} : { tab: value } })
}
/** 切换全部与个人已添加视图，保留当前分类的真实能力边界。 */
function toggleMine() {
  category.value = '全部'; search.value = ''
  void router.push({ path: '/agents', query: { ...(tab.value === 'agents' ? {} : { tab: tab.value }), ...(mine.value ? {} : { view: 'mine' }) } })
}
function changeMarket(source: (typeof marketTabs)[number]['key']) {
  if (mine.value) toggleMine()
  marketTab.value = source
  category.value = '全部'
}
function selectExpertType(type: 'agent' | 'team') {
  if (type === expertType.value && !mine.value) return
  expertType.value = type
  category.value = '全部'
  if (mine.value) toggleMine()
}
/** 按目标类型添加或移除个人引用，失败时保留可重试状态，不修改组织定义。 */
async function toggleSaved(item: Entry) {
  const id = ident(item), kind = item.agent ? 'agents' : 'skills'
  if (!id || pending.value.has(id)) return
  const wasSaved = library.value.some(/** 同时比较目标类型和定义 ID，避免专家与技能引用被混同。 */ row => row.kind === kind && row.definition_id === id)
  pending.value = new Set([...pending.value, id])
  try {
    if (wasSaved) {
      await removeFromLibrary(kind as LibraryKind, id)
      library.value = library.value.filter(/** 同时比较目标类型和定义 ID，避免专家与技能引用被混同。 */ row => !(row.kind === kind && row.definition_id === id))
    } else {
      library.value = [...library.value, await addToLibrary(kind as LibraryKind, id)]
      if (kind === 'skills') void recommendedSkills().then(result => {
        const current = skills.value.find(skill => skill.id === id)
        const updated = result.items.find(skill => skill.id === id)
        if (current && updated) current.install_count = Math.max(current.install_count, updated.install_count)
      }).catch(() => {})
    }
    toast.success(wasSaved ? '已从个人列表移除' : '已添加到个人列表')
  } catch (e) { toast.error((e as Error).message) }
  finally { pending.value = new Set([...pending.value].filter(/** 按稳定标识匹配或排除当前目标，避免标题重名造成错选。 */ value => value !== id)) }
}
/** 处理分类标签的方向键与边界导航，支持键盘访问目录。 */
function onTabKey(event: KeyboardEvent, index: number) {
  if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return
  event.preventDefault()
  const available = tabs.filter(/** 按实际权限筛选可访问项，前端过滤不能替代后端授权。 */ item => auth.can(item.permission))
  const current = available.findIndex(/** 按稳定标识匹配或排除当前目标，避免标题重名造成错选。 */ item => item.key === tabs[index]!.key)
  const next = event.key === 'Home' ? 0 : event.key === 'End' ? available.length - 1
    : (current + (event.key === 'ArrowRight' ? 1 : -1) + available.length) % available.length
  const target = available[next]!
  document.getElementById(`catalog-tab-${target.key}`)?.focus()
  changeTab(target.key)
}
/** 打开卡片详情，仅展示定义及能力说明，不自动触发模型调用。 */
function open(item: Entry) {
  selected.value = item; show.value = true; destination.value = typeof route.query.from === 'string' ? route.query.from : ''
  const epoch = ++skillDetailEpoch
  skillExamples.value = []
  skillDetailError.value = ''
  const skill = item.skill
  loadingSkillExamples.value = !!skill
  if (!skill) return
  void skillDetail(skill.id).then(value => {
    if (epoch !== skillDetailEpoch) return
    if (value.release_id === skill.release_id && value.version === skill.version) {
      skillExamples.value = value.examples
    } else {
      skillDetailError.value = '技能版本已更新，刷新目录后可查看当前版本的示例。'
    }
  }).catch(e => {
    if (epoch === skillDetailEpoch) skillDetailError.value = `使用示例加载失败：${(e as Error).message}`
  }).finally(() => {
    if (epoch === skillDetailEpoch) loadingSkillExamples.value = false
  })
}
function useChoice(choice: CapabilityChoice, example?: string) {
  if (choice.reason || !auth.user) return
  const id = destination.value
  const key = draftKey(auth.user.org.id, auth.user.membership_id, id)
  const draft = readConversationDraft(key)
  writeConversationDraft(key, { ...draft, expert: undefined, entryScene: 'chat', capability: choice, text: draft.text || example || initialCapabilityText(choice) })
  show.value = false
  void router.push(id ? '/chat/' + encodeURIComponent(id) : '/')
}
/** 创建绑定所选技能的普通会话并导航，实际模型调用等待用户发送。 */
async function useSkillInChat(example?: string) {
  const skill = selected.value?.skill
  if (!skill?.chat_available || !auth.can('chat:use') || summoning.value) return
  summoning.value = true
  try {
    useChoice(skillChoice(skill), example)
  } catch (e) { toast.error((e as Error).message) }
  finally { summoning.value = false }
}
/** 按当前分类导航到 Agent/Skill 管理页，最终权限由路由守卫和后端检查。 */
function manage() { void router.push({ path: '/admin/agents-skills', query: tab.value === 'skills' ? { tab: 'skills' } : {} }) }
function manageHubSkill(key: string) { void router.push({ path: '/admin/agents-skills', query: { tab: 'skills', q: key } }) }
async function openHubSkill(id: string) {
  await load()
  openSuiteSkill(id)
}
/** 把专家选择交给首页草稿，示例只填入尚未编辑的输入框。 */
function summon(agent: AgentDefinition | undefined, example?: number) {
  const user = auth.user
  if (!agent || !user || !canSummon.value) return
  const key = draftKey(user.org.id, user.membership_id, '')
  const draft = readConversationDraft(key)
  writeConversationDraft(key, {
    ...draft,
    expert: { key: agent.key, name: agent.name, releaseId: agent.release_id },
    entryScene: 'expert',
    capability: undefined,
    text: example !== undefined && !draft.text.trim() ? (agent.examples[example] || draft.text) : draft.text,
  })
  show.value = false
  void router.push('/')
}
onMounted(/** 恢复旧版运行链接或加载当前能力目录，不自动执行选中专家。 */ () => {
  if (typeof route.query.run === 'string') { void router.replace({ path: '/agents/manuscript', query: { run: route.query.run } }); return }
  void load(); if (tab.value === 'skills') void loadSuites()
  void chats.load().catch(() => {})
})
watch(tab, /** 能力分类变化时重置搜索、排序和详情面板，再加载当前目录。 */ () => {
  search.value = ''; category.value = '全部'; sort.value = 'recommended'; show.value = false
  marketTab.value = 'recommended'; hubTotal.value = null; featurePage.value = 0
  void load(); if (tab.value === 'skills') void loadSuites()
})
</script>

<template>
  <section class="capability-catalog" aria-label="能力中心 能力目录">
    <h1 class="catalog-screen-reader">能力中心</h1>
    <header class="capability-header">
      <div class="capability-tabs" role="tablist" aria-label="能力类别">
        <button v-for="(item, index) in tabs" :id="`catalog-tab-${item.key}`" :key="item.key" role="tab" type="button"
          :aria-label="item.label" :aria-selected="tab === item.key" aria-controls="capability-panel" :tabindex="tab === item.key ? 0 : -1"
          :disabled="!auth.can(item.permission)" :title="auth.can(item.permission) ? item.label : `当前角色无 ${item.label} 查看权限`"
          @keydown="onTabKey($event, index)" @click="changeTab(item.key)"><component :is="item.icon" :size="21" />{{ item.display }}</button>
      </div>
      <div class="capability-header-actions">
        <NInput v-model:value="search" clearable :maxlength="100" :placeholder="`搜索${displayLabel}`" :input-props="{ 'aria-label': `搜索 ${label}` }"><template #prefix><Search :size="15" /></template></NInput>
        <NButton v-if="tab !== 'tools'" :aria-pressed="mine" @click="toggleMine"><Bookmark :size="15" />{{ personalLabel }}<span class="catalog-count">{{ savedCount }}</span></NButton>
        <NButton v-if="canManage" class="catalog-manage" @click="manage"><Settings2 :size="15" />管理</NButton>
      </div>
    </header>
    <div id="capability-panel" role="tabpanel" :aria-labelledby="`catalog-tab-${tab}`" :aria-busy="loading" class="catalog-tab-panel">
      <section v-if="tab === 'skills' && !mine && !search.trim() && !error && featuredCards.length"
        class="skill-featured" aria-labelledby="catalog-feature-title">
        <div class="catalog-section-heading">
          <h2 id="catalog-feature-title" class="skill-market-heading">精选技能</h2>
          <NButton v-if="featured.length > featuredCards.length" size="small" secondary @click="featurePage = (featurePage + featuredCards.length) % featured.length"><RefreshCw :size="13" />换一批</NButton>
        </div>
        <div class="skill-featured-grid">
          <button v-for="item in featuredCards" :key="item.key" type="button" class="catalog-detail-card skill-featured-card" :aria-label="`精选 ${item.name}`" @click="open(item)">
            <span class="catalog-detail-heading"><span class="capability-avatar" :class="item.skill?.stage"><component :is="item.icon" :size="22" /></span>
              <span class="capability-card-copy"><strong>{{ item.name }}</strong><span class="capability-card-description">{{ item.description }}</span></span>
            </span>
          </button>
        </div>
      </section>
      <div class="catalog-section-heading catalog-list-heading">
        <div v-if="tab === 'agents'" class="catalog-view-tabs" role="group" aria-label="专家目录分组">
          <button type="button" :aria-pressed="!mine && expertType === 'agent'" @click="selectExpertType('agent')">专家</button>
          <button type="button" :aria-pressed="!mine && expertType === 'team'" @click="selectExpertType('team')">专家团</button>
        </div>
        <template v-else-if="tab === 'skills'">
          <div class="catalog-view-tabs skill-market-tabs" role="group" aria-label="技能市场来源">
            <button v-for="item in marketTabs" :key="item.key" type="button" :aria-label="item.label"
              :aria-pressed="!mine && marketTab === item.key" @click="changeMarket(item.key)">{{ item.label }}
              <span v-if="search.trim() && !mine">{{ item.key === 'recommended' ? localCount : item.key === 'suites' ? suiteCount : (hubTotal ?? '') }}</span>
            </button>
          </div>
          <label v-if="showLocal" class="catalog-sort">排序<select v-model="sort" aria-label="目录排序"><option value="recommended">综合</option><option value="uses">使用量</option><option value="additions">添加量</option><option value="newest">最新</option><option value="name">名称</option></select></label>
        </template>
        <template v-else>
          <div class="catalog-view-tabs">
            <button type="button" :aria-pressed="true">可用工具</button>
          </div>
          <label class="catalog-sort">排序<select v-model="sort" aria-label="目录排序"><option value="recommended">综合</option><option value="name">名称</option></select></label>
        </template>
      </div>
      <template v-if="showLocal">
      <nav class="capability-categories" aria-label="内容分类"><button v-for="item in categories" :key="item" type="button" :aria-pressed="category === item" @click="category = item">{{ item }}</button></nav>
      <p v-if="!loading" class="catalog-screen-reader" role="status">{{ category }} {{ label }}：{{ filtered.length }} 项结果</p>
      <p v-if="error" class="agent-error" role="alert">{{ error }} <NButton text @click="load">重试</NButton></p>
      <NSpin :show="loading">
        <div v-if="!error" class="capability-grid">
          <article v-for="item in filtered" :key="`${tab}-${item.key}`" class="capability-tile"
            :class="[`capability-${tab}`, { 'catalog-detail-tile': item.agent || item.skill, 'capability-tile-summon': item.agent && canSummon }]">
            <template v-if="item.agent || item.skill">
              <button type="button" class="catalog-detail-card" aria-haspopup="dialog"
                :aria-label="`查看${item.name}${item.skill ? '技能' : item.name.endsWith('专家') || item.agent?.expert_type === 'team' ? '' : '专家'}`" @click="open(item)">
                <span class="catalog-detail-heading" :class="{ 'catalog-expert-heading': item.agent }">
                  <ExpertAvatar v-if="item.agent" :agent="item.agent" />
                  <span v-else class="capability-avatar" :class="item.skill?.stage"><component :is="item.icon" :size="24" :stroke-width="1.6" /></span>
                  <span class="capability-card-copy">
                    <strong :title="item.name">{{ item.name }}</strong>
                    <span class="capability-card-description">{{ item.description || '暂无说明' }}</span>
                  </span>
                </span>
                <span class="catalog-card-tags"><span v-for="tag in item.tags.slice(0, 3)" :key="tag">{{ tag }}</span></span>
                <span class="catalog-card-footer">
                  <span>{{ item.meta }}</span>
                  <span v-if="item.skill && !mine" class="skill-market-meta" :title="`上线后受理的使用次数 ${item.skill.use_count}，个人添加次数 ${item.skill.install_count}`">{{ item.skill.use_count }} 次使用 · {{ item.skill.install_count }} 次添加</span>
                  <span v-if="saved(item)"><Check :size="12" />{{ item.skill ? '已添加' : '已收藏' }}</span>
                  <span v-else-if="item.agent">{{ item.agent.expert_type === 'team' ? '专家团' : '单专家' }}</span>
                </span>
              </button>
              <div v-if="item.agent && canSummon" class="catalog-card-actions">
                <button type="button" class="catalog-summon-button" :aria-label="`召唤${item.name}`" @click="summon(item.agent)">召唤</button>
              </div>
              <div v-if="item.skill && !mine && !saved(item)" class="catalog-card-actions skill-market-add">
                <button type="button" class="catalog-summon-button" :aria-label="`添加 ${item.name}`" :disabled="pending.has(item.skill.id)" @click="toggleSaved(item)"><Plus :size="15" /></button>
              </div>
            </template>
            <template v-else>
              <button type="button" class="capability-card" :aria-label="`查看${item.name}工具`" @click="open(item)">
                <span class="capability-avatar" :class="item.tool?.key"><component :is="item.icon" :size="24" :stroke-width="1.6" /></span>
                <span class="capability-card-copy"><strong>{{ item.name }}</strong><span class="capability-card-description">{{ item.description || '暂无说明' }}</span></span>
              </button>
              <div class="catalog-card-tags"><span v-for="tag in item.tags.slice(0, 3)" :key="tag">{{ tag }}</span></div>
              <footer class="catalog-card-footer"><span :class="{ unavailable: item.tool && !item.tool.available }">{{ item.meta }}</span><span>{{ item.tool?.direct_available ? '可在对话中使用' : '流程工具' }}</span></footer>
            </template>
          </article>
        </div>
        <div v-if="!loading && !filtered.length && !error && !(tab === 'skills' && mine && suites.some(item => item.installed))" class="catalog-no-results">
          <Search :size="30" :stroke-width="1.2" />
          <h3>{{ search ? '没有找到匹配内容' : mine ? '还没有添加内容' : `当前暂无可用${tab === 'agents' ? displayLabel : ' ' + label}` }}</h3>
          <p v-if="search">试试其他关键词，或切换分类。</p>
          <p v-else-if="mine">{{ tab === 'agents' ? '打开专家详情即可收藏常用专家。' : '在技能详情中添加常用技能。' }}</p>
          <p v-else>可联系系统管理员检查显示、启用状态及使用权限。</p>
          <NButton v-if="mine" @click="toggleMine">浏览{{ displayLabel }}</NButton>
          <NButton v-else-if="search || category !== '全部'" @click="search = ''; category = '全部'">清除筛选</NButton>
        </div>
      </NSpin>
      </template>
      <SkillHubPanel v-if="tab === 'skills' && !mine" :search="search" :active="marketTab === 'skillhub'" :can-import="!!canManage"
        @manage="manageHubSkill" @changed="load" @open-skill="openHubSkill" @total="hubTotal = $event" />
      <SkillSuites v-if="tab === 'skills' && (mine || marketTab === 'suites')" :suites="suites" :search="search" :mine="mine"
        :loading="suitesBusy" :error="suitesError" @retry="loadSuites" @changed="updateSuite" @open-skill="openSuiteSkill" />
      <p v-if="tab !== 'skills'" class="catalog-directory-note">{{ tab === 'tools' ? '工具由规划执行或专家流程按需调用。第三方服务连接器尚未接入。' : '仅展示当前组织已启用且你有权使用的能力。添加到个人列表后，可随时查看和使用。' }}<button v-if="tab === 'agents' && auth.can('agents:use')" type="button" @click="router.push('/agents/manuscript')">我的文稿<ArrowUpRight :size="13" /></button></p>
    </div>
    <ExpertDetail v-if="selected?.agent" v-model:open="show" v-model:destination="destination"
      :agent="selected.agent" :busy="summoning" :saving="detailSaving" :saved="saved(selected)"
      :can-chat="canSummon" :conversations="chats.items" @summon="summon(selected?.agent, $event)" @save="toggleSaved(selected)" @use="useChoice" />
    <SkillDetail v-else-if="selected?.skill" v-model:open="show" v-model:destination="destination"
      :skill="selected.skill" :category="selected.category" :can-chat="auth.can('chat:use')" :conversations="chats.items"
      :saved="saved(selected)" :saving="detailSaving" :saving-auto="savingAuto"
      :examples="skillExamples" :loading-examples="loadingSkillExamples" :detail-error="skillDetailError"
      @use="useSkillInChat" @save="toggleSaved(selected)" @toggle-auto="toggleSkillAuto(selected.skill)" />
    <NModal v-else-if="selected?.tool" v-model:show="show" preset="card" :title="selected.name" :aria-label="selected.name" class="agent-detail-modal" :style="{ width: '700px', maxWidth: 'calc(100vw - 32px)' }">
      <label v-if="auth.can('chat:use')" class="turn-destination">使用位置 <select v-model="destination"><option value="">新对话草稿</option><option v-for="chat in chats.items" :key="chat.id" :value="chat.id">{{ chat.title }}</option></select></label>
      <div class="agent-detail-identity"><span class="agent-avatar"><component :is="selected.icon" :size="32" /></span><div><h2>{{ selected.name }}</h2><span>{{ selected.category }} · v{{ selected.tool.version }}</span></div></div>
      <p class="agent-detail-description">{{ selected.description }}</p><div class="agent-card-tags"><span v-for="tag in selected.tags" :key="tag">{{ tag }}</span></div>
      <section class="agent-detail-section"><h3>工具状态</h3><p class="catalog-tool-state" :class="{ unavailable: !selected.tool.available }"><Check v-if="selected.tool.available" :size="16" />{{ selected.tool.available ? (selected.tool.direct_available ? '可在本条对话中使用' : '已接入，可由 Agent 调用') : selected.tool.unavailable_reason }}</p></section>
      <section class="agent-detail-section"><h3>使用方式</h3><p v-if="toolChoice(selected.tool).reason">{{ toolChoice(selected.tool).reason }}</p><NButton type="primary" :disabled="!auth.can('chat:use') || !!toolChoice(selected.tool).reason" @click="useChoice(toolChoice(selected.tool))">在对话中使用</NButton></section>
    </NModal>
  </section>
</template>

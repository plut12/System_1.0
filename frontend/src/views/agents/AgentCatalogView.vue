<!-- 展示专家、技能和工具目录，支持查询个人收藏、查看能力详情并发起会话。 -->
<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { NButton, NInput, NModal, NSpin, useMessage } from 'naive-ui'
import { ArrowUpRight, Bookmark, Bot, Check, FileDown, FilePenLine, FileText, Layers, ListChecks, Plus, Search, Settings2, Wrench } from 'lucide-vue-next'
import { agentCatalog, type AgentDefinition } from '../../api/agents'
import { api } from '../../api/client'
import { useAuth } from '../../stores/auth'
import { useConversations, type Conversation } from '../../stores/conversations'
import { listSkills, type SkillDefinition } from '../../api/skills'
import { listTools, type ToolDefinition } from '../../api/tools'
import { addToLibrary, listLibrary, removeFromLibrary, type LibraryItem, type LibraryKind } from '../../api/capabilityLibrary'

import { initialCapabilityText, expertChoice, operationChoices, skillChoice, toolChoice, type CapabilityChoice } from '../../api/turnCapabilities'
import { draftKey, readConversationDraft, writeConversationDraft } from '../../lib/conversationDrafts'
const destination = ref('')
const router = useRouter(), route = useRoute(), auth = useAuth(), chats = useConversations(), toast = useMessage()
type Tab = 'agents' | 'skills' | 'tools'
interface Entry {
  key: string; name: string; description: string; category: string; tags: string[]; meta: string
  icon: typeof Bot; agent?: AgentDefinition; skill?: SkillDefinition; tool?: ToolDefinition
}
const tabs = [{ key: 'agents', label: 'Agent', display: '专家', icon: Bot, permission: 'agents:use' },
  { key: 'skills', label: '技能', display: '技能', icon: Layers, permission: 'skills:use' },
  { key: 'tools', label: 'Tool', display: '工具', icon: Wrench, permission: 'agents:use' }] as const
const stageLabels: Record<string, string> = { planning: '提纲规划', drafting: '正文起草', reviewing: '审校修订', custom: '自定义' }
/** tab: 从路由恢复已授权分类，无权访问的标签不能仅凭查询参数开启。 */
const tab = computed<Tab>(() => {
  const requested = tabs.find(/** 按稳定标识匹配或排除当前目标，避免标题重名造成错选。 */ item => item.key === route.query.tab)
  return requested && auth.can(requested.permission) ? requested.key : auth.can('agents:use') ? 'agents' : 'skills'
})
/** label: 读取当前分类对应的名称，统一列表与详情文案。 */
const label = computed(() => tabs.find(/** 按稳定标识匹配或排除当前目标，避免标题重名造成错选。 */ item => item.key === tab.value)!.label)
/** canManage: 同时要求内置管理员身份及 Agent、Skill 管理权限。 */
const canManage = computed(() => auth.user?.is_system_admin && auth.can('agents:manage') && auth.can('skills:manage'))
const agents = ref<AgentDefinition[]>([]), skills = ref<SkillDefinition[]>([]), tools = ref<ToolDefinition[]>([])
const selected = ref<Entry | null>(null), show = ref(false), category = ref('全部')
const loading = ref(false), summoning = ref(false), error = ref(''), search = ref('')
const library = ref<LibraryItem[]>([]), pending = ref(new Set<string>()), sort = ref('recommended')
/** mine: 从路由读取个人能力视图，工具目录不提供个人添加语义。 */
const mine = computed(() => route.query.view === 'mine' && tab.value !== 'tools')
/** displayLabel: 取得当前分类的展示用名称，避免专家与后台定义名称混淆。 */
const displayLabel = computed(() => tabs.find(/** 按稳定标识匹配或排除当前目标，避免标题重名造成错选。 */ item => item.key === tab.value)!.display)
/** personalLabel: 按专家或技能分类生成个人引用入口文案。 */
const personalLabel = computed(() => tab.value === 'agents' ? '我的专家' : '已添加技能')
/** 从专家或技能卡片取得持久定义 ID，用于个人能力库引用，不能用显示名称代替。 */
function ident(item: Entry) { return item.agent?.id || item.skill?.id }
/** 检查当前分类下是否已添加对应定义，个人添加状态不代表运行版本锁。 */
function saved(item: Entry) { return library.value.some(/** 同时比较目标类型和定义 ID，避免专家与技能引用被混同。 */ row => row.kind === tab.value && row.definition_id === ident(item)) }
/** savedCount: 根据个人库真实引用统计当前分类已添加数量。 */
const savedCount = computed(() => entries.value.filter(saved).length)
/** entries: 将专家、技能、工具适配为统一卡片结构，保留各自真实能力字段。 */
const entries = computed<Entry[]>(() => tab.value === 'agents' ? agents.value.map(/** 提取记录的分类字段，外层再去重形成实际分类导航。 */ agent => ({
  key: agent.key, name: agent.name, description: agent.description, category: agent.category,
  tags: agent.tags, meta: agent.executor_key === 'workbuddy' ? '按任务选择能力' : `${agent.steps.length} 个运行步骤`, icon: FilePenLine, agent,
})) : tab.value === 'skills' ? skills.value.map(/** 把专家、技能和工具目录记录适配为所需列表或选项，保留稳定标识及真实状态。 */ skill => ({
  key: skill.key, name: skill.name, description: skill.description, category: stageLabels[skill.stage] || '自定义',
  tags: [stageLabels[skill.stage] || '自定义'], meta: `v${skill.version} · ${skill.chat_available ? '可在对话中使用' : '由 Agent 调用'}`, icon: skill.stage === 'reviewing' ? ListChecks : Layers, skill,
})) : tools.value.filter(tool => tool.direct_supported || canManage.value).map(/** 提取记录的分类字段，外层再去重形成实际分类导航。 */ tool => ({
  key: tool.key, name: tool.name, description: tool.description, category: tool.category,
  tags: tool.output_formats, meta: tool.available ? (tool.invocation_mode === 'planner' ? '已接入 · 规划执行' : '已接入 · 随 Agent 使用') : '暂不可用', icon: tool.key === 'export-pdf' ? FileDown : FileText, tool,
})))
/** categories: 从当前目录提取并去重分类标签，不硬编码不存在的市场分类。 */
const categories = computed(() => ['全部', ...new Set(entries.value.map(/** 提取记录的分类字段，外层再去重形成实际分类导航。 */ item => item.category).filter(Boolean))])
/** filtered: 组合个人引用、分类、搜索和排序条件，排序只作用于派生列表。 */
const filtered = computed(() => {
  const result = entries.value.filter(/** 按当前搜索文本匹配名称、说明或标签，输入与目标统一规范化后比较。 */ item => (!mine.value || saved(item)) && (category.value === '全部' || item.category === category.value)
    && `${item.name} ${item.description} ${item.key} ${item.tags.join(' ')}`.toLocaleLowerCase().includes(search.value.trim().toLocaleLowerCase()))
  if (sort.value === 'name') result.sort(/** 按中文名称比较目录项，仅排序当前派生列表，不改写服务端顺序。 */ (a, b) => a.name.localeCompare(b.name, 'zh-CN'))
  if (sort.value === 'newest') result.reverse()
  return result
})
let loadEpoch = 0
/** 并行读取当前目录与个人引用，使用加载代次避免切换分类后采用旧结果。 */
async function load() {
  const epoch = ++loadEpoch, current = tab.value
  loading.value = true; error.value = ''
  try {
    const [additions, data] = await Promise.all([listLibrary(), current === 'agents'
      ? agentCatalog().then(/** 从成功目录响应提取实际记录列表，失败仍沿原 Promise 链向上抛出。 */ result => result.items) : current === 'skills' ? listSkills() : listTools()])
    if (epoch !== loadEpoch) return
    library.value = additions.items
    if (current === 'agents') agents.value = data as AgentDefinition[]
    else if (current === 'skills') skills.value = data as SkillDefinition[]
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
    } else library.value = [...library.value, await addToLibrary(kind as LibraryKind, id)]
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
function open(item: Entry) { selected.value = item; show.value = true; destination.value = typeof route.query.from === 'string' ? route.query.from : '' }
function useChoice(choice: CapabilityChoice) {
  if (choice.reason || !auth.user) return
  const id = destination.value
  const key = draftKey(auth.user.org.id, auth.user.membership_id, id)
  const draft = readConversationDraft(key)
  writeConversationDraft(key, { ...draft, capability: choice, text: draft.text || initialCapabilityText(choice) })
  show.value = false
  void router.push(id ? '/chat/' + encodeURIComponent(id) : '/')
}
/** 从详情进入专家分类，统一关闭弹窗并重置当前浏览状态。 */
function browseAgents() { show.value = false; changeTab('agents') }
/** 创建绑定所选技能的普通会话并导航，实际模型调用等待用户发送。 */
async function useSkillInChat() {
  const skill = selected.value?.skill
  if (!skill?.chat_available || summoning.value) return
  summoning.value = true
  try {
    useChoice(skillChoice(skill))
  } catch (e) { toast.error((e as Error).message) }
  finally { summoning.value = false }
}
/** 按当前分类导航到 Agent/Skill 管理页，最终权限由路由守卫和后端检查。 */
function manage() { void router.push({ path: '/admin/agents-skills', query: tab.value === 'skills' ? { tab: 'skills' } : {} }) }
/** 创建绑定专家的新个人会话，可带入示例要求；不在目录中直接执行文稿流程。 */
async function summon(example?: number) {
  const agent = selected.value?.agent
  if (!agent || summoning.value) return
  summoning.value = true
  try {
    const conversation = await api<Conversation>('/conversations', { method: 'POST', body: JSON.stringify({ title: '新会话', agent_key: agent.key }) })
    show.value = false; await chats.load()
    await router.push({ path: `/chat/${conversation.id}`, query: example === undefined ? {} : { example: String(example) } })
  } catch (e) { toast.error((e as Error).message) }
  finally { summoning.value = false }
}
onMounted(/** 恢复旧版运行链接或加载当前能力目录，不自动执行选中专家。 */ () => {
  if (typeof route.query.run === 'string') { void router.replace({ path: '/agents/manuscript', query: { run: route.query.run } }); return }
  void load(); void chats.load().catch(() => {})
})
watch(tab, /** 能力分类变化时重置搜索、排序和详情面板，再加载当前目录。 */ () => { search.value = ''; category.value = '全部'; sort.value = 'recommended'; show.value = false; void load() })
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
        <NInput v-model:value="search" clearable :placeholder="`搜索${displayLabel}`" :input-props="{ 'aria-label': `搜索 ${label}` }"><template #prefix><Search :size="15" /></template></NInput>
        <NButton v-if="tab !== 'tools'" :aria-pressed="mine" @click="toggleMine"><Bookmark :size="15" />{{ personalLabel }}<span class="catalog-count">{{ savedCount }}</span></NButton>
        <NButton v-if="canManage" class="catalog-manage" @click="manage"><Settings2 :size="15" />管理</NButton>
      </div>
    </header>
    <div id="capability-panel" role="tabpanel" :aria-labelledby="`catalog-tab-${tab}`" :aria-busy="loading" class="catalog-tab-panel">
      <div class="catalog-section-heading catalog-list-heading"><div class="catalog-view-tabs"><button type="button" :aria-pressed="!mine" @click="mine && toggleMine()">{{ tab === 'tools' ? '可用工具' : tab === 'agents' ? '专家' : '全部技能' }}</button><button v-if="tab !== 'tools'" type="button" :aria-pressed="mine" @click="!mine && toggleMine()">{{ personalLabel }}<span>{{ savedCount }}</span></button></div><label class="catalog-sort">排序<select v-model="sort" aria-label="目录排序"><option value="recommended">综合</option><option v-if="tab !== 'tools'" value="newest">最新</option><option value="name">名称</option></select></label></div>
      <nav class="capability-categories" aria-label="内容分类"><button v-for="item in categories" :key="item" type="button" :aria-pressed="category === item" @click="category = item">{{ item }}</button></nav>
      <p v-if="!loading" class="catalog-screen-reader" role="status">{{ category }} {{ label }}：{{ filtered.length }} 项结果</p>
      <p v-if="error" class="agent-error" role="alert">{{ error }} <NButton text @click="load">重试</NButton></p>
      <NSpin :show="loading">
        <div v-if="!error" class="capability-grid">
          <article v-for="item in filtered" :key="`${tab}-${item.key}`" class="capability-tile" :class="`capability-${tab}`">
          <button type="button" class="capability-card" :class="{ 'agent-discovery-card': item.agent }" :aria-label="`查看${item.name}${item.agent ? '专家' : item.skill ? '技能' : '工具'}`" @click="open(item)">
            <span class="capability-avatar" :class="item.skill?.stage || item.tool?.key"><component :is="item.icon" :size="24" :stroke-width="1.6" /></span>
            <span class="capability-card-copy"><strong>{{ item.name }}</strong><span class="capability-card-description">{{ item.description || '暂无说明' }}</span></span>
          </button>
          <button v-if="tab !== 'tools'" type="button" class="catalog-add-button" :class="{ saved: saved(item) }" :aria-label="`${saved(item) ? '移除' : '添加'}${item.name}`" :title="saved(item) ? '从个人列表移除' : '添加到个人列表'" :disabled="pending.has(ident(item) || '')" :aria-pressed="saved(item)" @click="toggleSaved(item)"><Check v-if="saved(item)" :size="16" /><Plus v-else :size="16" /></button>
          <div class="catalog-card-tags"><span v-for="tag in item.tags.slice(0, 3)" :key="tag">{{ tag }}</span></div>
          <footer class="catalog-card-footer"><span :class="{ unavailable: item.tool && !item.tool.available }">{{ item.meta }}</span><span v-if="saved(item)"><Check :size="12" />已添加</span><span v-else>{{ item.agent ? '进入会话后运行' : item.skill ? '专业工作方法' : item.tool?.direct_available ? '可在对话中使用' : '流程工具' }}</span></footer>
          </article>
        </div>
        <div v-if="!loading && !filtered.length && !error" class="catalog-no-results"><Search :size="30" :stroke-width="1.2" /><h3>{{ search ? '没有找到匹配内容' : mine ? '还没有添加内容' : `当前暂无可用 ${label}` }}</h3><p>{{ mine ? '浏览目录，点击卡片右上角的加号，保存常用能力。' : search ? '试试其他关键词，或切换分类。' : '可联系系统管理员检查显示、启用状态及使用权限。' }}</p><NButton v-if="mine" @click="toggleMine">浏览{{ displayLabel }}</NButton><NButton v-else-if="search || category !== '全部'" @click="search = ''; category = '全部'">清除筛选</NButton></div>
      </NSpin>
      <p class="catalog-directory-note">{{ tab === 'tools' ? '工具由规划执行或专家流程按需调用。第三方服务连接器尚未接入。' : '仅展示当前组织已启用且你有权使用的能力。添加到个人列表后，可随时查看和使用。' }}<button v-if="tab === 'agents' && auth.can('agents:use')" type="button" @click="router.push('/agents/manuscript')">我的文稿<ArrowUpRight :size="13" /></button></p>
    </div>
    <NModal v-model:show="show" preset="card" :title="selected?.name" class="agent-detail-modal" :style="{ width: '700px', maxWidth: 'calc(100vw - 32px)' }" :mask-closable="!summoning">
      <template v-if="selected">
        <label v-if="auth.can('chat:use')" class="turn-destination">使用位置 <select v-model="destination"><option value="">新对话草稿</option><option v-for="chat in chats.items" :key="chat.id" :value="chat.id">{{ chat.title }}</option></select></label>
        <div class="agent-detail-identity"><span class="agent-avatar"><component :is="selected.icon" :size="32" /></span><div><h2>{{ selected.name }}</h2><span>{{ selected.category }} · v{{ selected.agent?.version || selected.skill?.version || selected.tool?.version }}</span></div><NButton v-if="selected.agent" type="primary" :loading="summoning" :disabled="!auth.can('chat:use') || !!selected.agent.turn_unavailable_reason" :title="selected.agent.turn_unavailable_reason || undefined" @click="useChoice(expertChoice(selected.agent))">本条请专家处理</NButton></div>
        <p class="agent-detail-description">{{ selected.description }}</p><div class="agent-card-tags"><span v-for="tag in selected.tags" :key="tag">{{ tag }}</span></div>
        <NButton v-if="selected.agent || selected.skill" class="catalog-detail-save" :loading="pending.has(ident(selected) || '')" @click="toggleSaved(selected)"><Bookmark :size="15" />{{ saved(selected) ? '从个人列表移除' : '添加到个人列表' }}</NButton>
        <template v-if="selected.agent">
          <button type="button" @click="summon()">打开专属专家会话</button>
          <NButton v-for="op in operationChoices(selected.agent)" :key="op.selection.key" :disabled="!auth.can('chat:use')" @click="useChoice(op)">{{ op.label }}</NButton>
          <section class="agent-detail-section"><h3>可以帮你做</h3><ul><li v-for="ability in selected.agent.abilities" :key="ability"><Check :size="16" />{{ ability }}</li></ul></section>
          <section class="agent-detail-section"><h3>运行流程</h3><p v-if="selected.agent.executor_key === 'workbuddy' && !selected.agent.steps.length">根据任务选择步骤、关联技能和可用工具；需要补充信息或工具许可时会在会话中提示。</p><ol v-else class="agent-detail-steps"><li v-for="(step, index) in selected.agent.steps" :key="step.key"><b>{{ index + 1 }}</b>{{ step.label }}</li></ol></section>
          <section class="agent-detail-section"><h3>从一个问题开始</h3><button v-for="(example, index) in selected.agent.examples" :key="example" class="agent-example" :disabled="summoning || !auth.can('chat:use')" @click="summon(index)"><span>{{ example }}</span><ArrowUpRight :size="16" /></button></section>
          <p class="agent-detail-footnote">{{ selected.agent.executor_key === 'workbuddy' ? '召唤后进入个人会话，选择模型并描述任务。专家按需规划、使用关联技能和受限工具，执行记录保存在会话中。' : '召唤后进入个人会话，选择模型并点击运行。流程、文稿和导出文件会保存在会话中。' }}</p><p v-if="!auth.can('chat:use')" class="agent-warning">当前角色没有会话权限。</p>
        </template>
        <template v-else-if="selected.skill">
          <section class="agent-detail-section"><h3>技能说明</h3><p class="catalog-skill-instructions">{{ selected.skill.instructions || '暂无补充指令。' }}</p></section>
          <section class="agent-detail-section"><h3>使用方式</h3><p class="agent-detail-description">{{ selected.skill.chat_available ? '在对话中输入任务，模型将按此技能的工作方法执行并流式输出结果。' : selected.skill.chat_unavailable_reason }}</p><div class="catalog-skill-actions"><NButton v-if="selected.skill.chat_available" type="primary" :loading="summoning" :disabled="!auth.can('chat:use')" @click="useSkillInChat">在对话中使用</NButton><NButton v-if="auth.can('agents:use')" @click="browseAgents">查看专家</NButton></div></section>
        </template>
        <template v-else-if="selected.tool">
          <section class="agent-detail-section"><h3>工具状态</h3><p class="catalog-tool-state" :class="{ unavailable: !selected.tool.available }"><Check v-if="selected.tool.available" :size="16" />{{ selected.tool.available ? (selected.tool.direct_available ? '可在本条对话中使用' : '已接入，可由 Agent 调用') : selected.tool.unavailable_reason }}</p></section>
          <section class="agent-detail-section"><h3>使用方式</h3><p v-if="toolChoice(selected.tool).reason">{{ toolChoice(selected.tool).reason }}</p><NButton type="primary" :disabled="!auth.can('chat:use') || !!toolChoice(selected.tool).reason" @click="useChoice(toolChoice(selected.tool))">在对话中使用</NButton></section>
        </template>
      </template>
    </NModal>
  </section>
</template>

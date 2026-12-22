<!-- 组织会话输入框的添加菜单，供用户选择会话模式、技能、专家及附件等操作。 -->
<script setup lang="ts">
import { computed, nextTick, onUnmounted, ref, watch } from 'vue'
import { NButton, NInput, NPopover, NSpin, NTooltip } from 'naive-ui'
import { ArrowLeft, ArrowUpRight, BookOpen, Bot, Check, ChevronRight, FolderOpen, Layers, ListChecks, Paperclip, Plug, Plus, Search, Settings2, Upload } from 'lucide-vue-next'
import ComposerModeOptions from './ComposerModeOptions.vue'
import { agentCatalog, type AgentDefinition } from '../api/agents'
import type { ChatMode, ChatSkill } from '../api/conversation'
import { matchesSkill, sameSkill, skillUnavailableReason, type TurnSelection } from '../api/turnCapabilities'
import { useAuth } from '../stores/auth'

const props = defineProps<{
  disabled: boolean; scopeKey: string; agent?: { name: string }; agentFiles?: boolean; agentSettingsLabel?: string; agentFilesUnavailableReason?: string
  suppressHint?: boolean; showAgentSettings?: boolean
  expertDraft?: boolean
  connectionPicker?: boolean
  turnPicker?: boolean
  codeTask?: boolean
  askFilesEnabled?: boolean
  mode?: ChatMode
  skills: ChatSkill[]; activeSkill?: TurnSelection; optionsLoading: boolean; optionsError: string
}>()
const emit = defineEmits<{
  upload: []; 'pick-files': []; 'agent-settings': []; 'agent-change': [key: string, releaseId: string | undefined, name: string]
  'skill-change': [id: string]; 'refresh-options': []; 'browse-agents': []; 'browse-skills': []; 'pick-knowledge': []
  'connection-picker': []
  'turn-picker': []
  'mode-change': [mode: ChatMode]
}>()
type Panel = 'files' | 'mode' | 'agents' | 'skills' | 'knowledge'
const show = defineModel<boolean>('show', { required: true })
const auth = useAuth(), panel = ref<Panel | null>(null)
const trigger = ref<HTMLButtonElement>(), menu = ref<HTMLElement>()
const hintVisible = ref(false)
const hintBlocked = computed(() => props.disabled || props.suppressHint || show.value)
let hintTimer: ReturnType<typeof setTimeout> | undefined
function hideHint() {
  clearTimeout(hintTimer)
  hintTimer = undefined
  hintVisible.value = false
}
function hoverHint(event: PointerEvent) {
  hideHint()
  if (event.pointerType === 'touch' || hintBlocked.value) return
  hintTimer = setTimeout(() => { if (!hintBlocked.value) hintVisible.value = true }, 350)
}
watch(hintBlocked, blocked => { if (blocked) hideHint() }, { flush: 'sync' })
onUnmounted(hideHint)
const agentSearch = ref(''), skillSearch = ref(''), agents = ref<AgentDefinition[]>([])
const loadingAgents = ref(false), agentError = ref('')
let agentEpoch = 0, agentsLoaded = false
/** categories: 按专家绑定和文件、技能权限设置各分类可用性及禁用原因。 */
const expertContext = computed(() => !!props.agent || !!props.expertDraft)
const categories = computed(() => [
  { key: 'files' as const, label: '添加文件', aria: '添加文件', icon: Paperclip,
    disabled: (expertContext.value && !props.agentFiles) || (!auth.can('files:read') && !auth.can('files:write')),
    reason: expertContext.value && !props.agentFiles ? props.agentFilesUnavailableReason || '当前专家请通过写作设置提供参考材料' : '当前角色没有文件权限' },
  { key: 'mode' as const, label: '模式', aria: '选择模式', icon: ListChecks,
    disabled: expertContext.value, reason: '专家会话使用其自己的执行流程' },
  { key: 'agents' as const, label: '专家', aria: '选择专家', icon: Bot,
    disabled: !auth.can('agents:use') || !auth.can('chat:use'), reason: '当前角色没有专家使用权限' },
  { key: 'skills' as const, label: '技能', aria: '选择技能', icon: Layers,
    disabled: expertContext.value || !auth.can('skills:use'),
    reason: expertContext.value ? '专家会话使用其关联技能' : '当前角色没有技能使用权限' },
  { key: 'knowledge' as const, label: '使用知识库', aria: '使用知识库', icon: BookOpen,
    disabled: expertContext.value || props.mode === 'plan' || !auth.can('rag:read'), reason: '知识库用于有读取权限的普通 Ask 对话' },
].filter(item => !props.codeTask || item.key === 'files'))
const titles: Record<Panel, string> = { files: '添加文件', mode: '选择模式', agents: '选择专家', skills: '选择技能', knowledge: '使用知识库' }
/** filteredAgents: 按专家名称、介绍和标签执行不区分大小写的本地搜索。 */
const filteredAgents = computed(() => agents.value.filter(/** 按当前搜索文本匹配名称、说明或标签，输入与目标统一规范化后比较。 */ row => `${row.name} ${row.description} ${row.tags.join(' ')}`.toLocaleLowerCase().includes(agentSearch.value.trim().toLocaleLowerCase())))
const filteredSkills = computed(() => props.skills
  .filter(skill => matchesSkill(skill, skillSearch.value))
  .map(skill => ({
    skill,
    selected: sameSkill(props.activeSkill, skill),
    reason: skillUnavailableReason(skill, auth.can('agents:use')),
  })))

/** 关闭根菜单和二级面板，可在 DOM 更新后把键盘焦点还给添加按钮。 */
function close(focus = false) {
  panel.value = null; show.value = false
  if (focus) void nextTick(/** 等待本轮 DOM 更新后恢复可见控件焦点，避免把焦点交给已隐藏元素。 */ () => trigger.value?.focus())
}
/** 菜单打开时优先处理 Esc，关闭浮层并恢复焦点，避免外层同时响应。 */
function dismissOnEscape(event: KeyboardEvent) {
  if (event.key === 'Escape' && !event.isComposing && event.keyCode !== 229 && show.value) {
    event.preventDefault(); event.stopPropagation(); close(true)
  }
}
/** 先关闭菜单再分发文件、设置或目录动作，防止弹窗与旧浮层叠加。 */
function action(name: 'upload' | 'pick-files' | 'agent-settings' | 'browse-agents' | 'browse-skills') {
  const actions = {
    upload: /** 把本地上传动作交给输入区，菜单本身不持有文件或上传连接。 */ () => emit('upload'), 'pick-files': /** 请求打开文件空间选择器，实际文件授权和分页由输入区负责。 */ () => emit('pick-files'), 'agent-settings': /** 打开当前专家的写作设置，不切换或自动运行专家。 */ () => emit('agent-settings'),
    'browse-agents': /** 关闭快捷菜单后请求打开完整专家选择弹窗。 */ () => emit('browse-agents'), 'browse-skills': /** 关闭快捷菜单后进入完整技能目录。 */ () => emit('browse-skills'),
  }
  close(); actions[name]()
}
/** 按需加载授权专家目录，以请求代次丢弃关闭菜单或切换会话后的旧响应。 */
async function loadAgents() {
  if (loadingAgents.value || !auth.can('agents:use')) return
  const epoch = ++agentEpoch
  loadingAgents.value = true; agentError.value = ''
  try {
    const data = await agentCatalog()
    if (epoch === agentEpoch) { agents.value = data.items; agentsLoaded = true }
  } catch (e) { if (epoch === agentEpoch) agentError.value = (e as Error).message }
  finally { if (epoch === agentEpoch) loadingAgents.value = false }
}
/** 在菜单可用时进入指定分类，专家懒加载、技能刷新均按实际面板触发。 */
function activate(key: Panel) {
  if (!show.value || categories.value.find(/** 按稳定标识匹配或排除当前目标，避免标题重名造成错选。 */ row => row.key === key)?.disabled || props.disabled) return
  if (key === 'knowledge') { close(); emit('pick-knowledge'); return }
  const changed = panel.value !== key
  panel.value = key
  if (key === 'agents' && !agentsLoaded) void loadAgents()
  if (key === 'skills' && changed) emit('refresh-options')
}
/** 仅在支持悬浮的桌面宽度开启鼠标进入，避免触屏合成 mouseenter 吞掉点击。 */
function hoverPanel(key: Panel) {
  if (!window.matchMedia('(min-width: 641px) and (hover: hover)').matches) return
  if (key === 'knowledge') { panel.value = null; return }
  activate(key)
}
/** 知识库是独立弹层入口；键盘聚焦时同样收起上一分类的预览。 */
function focusCategory(key: Panel) { if (key === 'knowledge') panel.value = null }
/** 关闭菜单并通知上层创建专家会话，菜单不直接提交推理请求。 */
function chooseAgent(item: AgentDefinition) { close(); emit('agent-change', item.key, item.release_id, item.name) }
/** 关闭菜单并通知上层保存技能选择，保留当前输入草稿。 */
function chooseSkill(id: string) { close(); emit('skill-change', id) }
/** 通知上层切换 Ask/Plan 并恢复按钮焦点，持久化失败由上层处理。 */
function chooseMode(mode: ChatMode) { close(true); emit('mode-change', mode) }
/** 移动端从二级内容返回分类，并将焦点还给原分类按钮。 */
async function back() {
  const key = panel.value
  panel.value = null
  await nextTick()
  menu.value?.querySelector<HTMLButtonElement>(`[data-panel="${key}"]`)?.focus()
}
/** 处理分类方向键、进入和返回，进入面板时跳过不可见或禁用控件。 */
function onKey(event: KeyboardEvent) {
  if (event.isComposing || event.keyCode === 229) return
  if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); close(true); return }
  const target = event.target as HTMLElement
  if (panel.value === 'skills' && target.matches('input, [role="option"]') && ['ArrowDown', 'ArrowUp'].includes(event.key)) {
    event.preventDefault()
    const choices = [...menu.value!.querySelectorAll<HTMLElement>('.composer-add-results button:not(:disabled)')]
    const index = choices.indexOf(target)
    const next = event.key === 'ArrowDown' ? index + 1 : index < 0 ? choices.length - 1 : index - 1
    const focusTarget = choices[next] ?? menu.value?.querySelector<HTMLInputElement>('.composer-add-panel input')
    focusTarget?.focus()
    return
  }
  // 搜索框内的左右方向键只移动光标。
  if (target.matches('input')) return
  if (event.key === 'ArrowLeft' && panel.value) { event.preventDefault(); void back(); return }
  if (!target.matches('.composer-add-category')) return
  const choices = [...menu.value!.querySelectorAll<HTMLButtonElement>('.composer-add-category:not(:disabled)')]
  const index = choices.indexOf(target as HTMLButtonElement)
  if (['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) {
    event.preventDefault()
    const next = event.key === 'Home' ? 0 : event.key === 'End' ? choices.length - 1
      : (index + (event.key === 'ArrowDown' ? 1 : -1) + choices.length) % choices.length
    choices[next]?.focus()
  } else if (event.key === 'ArrowRight') {
    event.preventDefault(); activate(target.dataset.panel as Panel)
    if (!show.value) return
    void nextTick(/** 等待本轮 DOM 更新后恢复可见控件焦点，避免把焦点交给已隐藏元素。 */ () => {
      const content = menu.value?.querySelector('.composer-add-panel')
      const target = content?.querySelector<HTMLElement>('input') ||
        [...content?.querySelectorAll<HTMLButtonElement>('button:not(:disabled)') || []].find(/** 跳过隐藏按钮，只把键盘焦点交给实际可见的面板控件。 */ button => button.getClientRects().length)
      target?.focus()
    })
  }
}
/** 用键盘展开菜单并聚焦第一个可用分类，保留无鼠标操作路径。 */
function openFromKeyboard() {
  show.value = true
  void nextTick(/** 等待本轮 DOM 更新后恢复可见控件焦点，避免把焦点交给已隐藏元素。 */ () => menu.value?.querySelector<HTMLButtonElement>('.composer-add-category:not(:disabled)')?.focus())
}
watch(show, /** 菜单展开时建立 Esc 监听，关闭时移除监听并废弃未完成目录请求。 */ open => {
  if (!open) {
    panel.value = null; agentEpoch++; loadingAgents.value = false
    window.removeEventListener('keydown', dismissOnEscape, true)
  } else {
    panel.value = null; agentSearch.value = ''; skillSearch.value = ''; agentsLoaded = false
    window.addEventListener('keydown', dismissOnEscape, true)
  }
})
watch(/** 明确声明本监听器的响应式来源，只跟踪相关字段而非整个表单或路由对象。 */ () => props.scopeKey, /** 切换会话时关闭菜单并使旧专家目录响应失效，避免显示其他作用域的列表。 */ () => { close(); agents.value = []; agentsLoaded = false })
watch(/** 明确声明本监听器的响应式来源，只跟踪相关字段而非整个表单或路由对象。 */ () => props.disabled, /** 进入上传或生成忙碌状态时关闭菜单，阻止继续选择互斥操作。 */ disabled => { if (disabled) close() })
onUnmounted(/** 组件卸载时取消所属观察、订阅或计时资源，并阻止旧异步响应继续写入页面。 */ () => { agentEpoch++; window.removeEventListener('keydown', dismissOnEscape, true) })
/** 弹窗关闭后回到仍在输入区内的添加按钮，不聚焦已卸载的快捷菜单条目。 */
defineExpose({ focus: () => trigger.value?.focus() })
</script>

<template>
  <NPopover v-model:show="show" trigger="click" placement="top-start" raw :show-arrow="false" :disabled="disabled" :style="{ maxWidth: 'calc(100vw - 28px)', background: 'transparent', boxShadow: 'none' }">
    <template #trigger>
      <NTooltip trigger="manual" :show="hintVisible && !hintBlocked" :animated="false" :show-arrow="false" placement="top" :style="{ background: 'var(--surface)', color: 'var(--text-secondary)', border: '1px solid var(--border-soft)', maxWidth: 'min(280px, calc(100vw - 32px))', boxSizing: 'border-box', whiteSpace: 'normal' }">
        <template #trigger><button ref="trigger" type="button" class="composer-add" :class="{ active: show }" aria-label="添加资料" aria-haspopup="menu"  :aria-expanded="show" :disabled="disabled" @pointerenter="hoverHint" @pointerleave="hideHint" @pointerdown="hideHint" @keydown.down.prevent="openFromKeyboard" @keydown.esc.stop.prevent="close(true)"><Plus :size="21" :stroke-width="1.8" /></button></template>
        可添加文件、切换模式、选择专家、技能、使用知识库
      </NTooltip>
    </template>
    <div v-if="show" ref="menu" class="composer-add-menu" :class="{ 'has-panel': panel }" @keydown="onKey">
      <div class="composer-add-menu-list" role="menu" aria-label="添加内容">
        <button v-if="connectionPicker && !codeTask && auth.can('agents:use')" type="button" role="menuitem" class="composer-add-category" @click="close(); emit('connection-picker')"><Plug :size="17" />使用连接器</button>
        <button v-if="turnPicker && !codeTask" type="button" role="menuitem" class="composer-add-category" @click="close(); emit('turn-picker')"><Layers :size="17" />本条使用能力</button>
        <button v-for="item in categories" :key="item.key" type="button" role="menuitem" class="composer-add-category" :class="{ active: panel === item.key }" :data-panel="item.key" :aria-label="item.aria" aria-haspopup="dialog" :aria-expanded="panel === item.key" :disabled="item.disabled" :title="item.disabled ? item.reason : undefined" @mouseenter="hoverPanel(item.key)" @focus="focusCategory(item.key)" @click="activate(item.key)"><component :is="item.icon" :size="17" /><span class="composer-category-copy">{{ item.label }}<small v-if="item.disabled">{{ item.reason }}</small></span><component :is="item.key === 'knowledge' ? ArrowUpRight : ChevronRight" :size="14" /></button>
        <button v-if="agent && showAgentSettings" type="button" role="menuitem" class="composer-add-category composer-add-settings" @click="action('agent-settings')"><Settings2 :size="17" /><span>{{ agentSettingsLabel || '写作设置' }}</span></button>
      </div>
      <section v-if="panel" class="composer-add-panel" role="dialog" :aria-label="titles[panel]">
        <header class="composer-add-panel-heading"><button type="button" class="composer-add-back" aria-label="返回添加菜单" @click="back"><ArrowLeft :size="16" /></button><strong>{{ titles[panel] }}</strong></header>
        <template v-if="panel === 'files'">
          <button type="button" class="composer-add-action" aria-label="从电脑上传" :disabled="!auth.can('files:write')" @click="action('upload')"><Upload :size="17" /><span>从电脑上传<small>选择本地文件</small></span></button>
          <button type="button" class="composer-add-action" aria-label="从文件空间选择" :disabled="!auth.can('files:read')" @click="action('pick-files')"><FolderOpen :size="17" /><span>从文件空间选择<small>使用已经上传的文件</small></span></button>
          <p v-if="codeTask" class="composer-add-note">沙箱编程支持 CSV、XLSX、TXT 和 MD。最多 10 个个人文件，单份不超过 20 MiB，合计不超过 50 MiB。</p>
          <p v-else class="composer-add-note">每条消息最多 10 个文件，单个不超过 20 MiB。<strong v-if="!expertContext && mode === 'plan'">规划可读取所选个人文件，也可以仅保存到会话。</strong><strong v-else-if="!expertContext && askFilesEnabled">普通问答可根据所选文件回答，也可以仅保存到会话。</strong></p>
        </template>
        <ComposerModeOptions v-else-if="panel === 'mode'" :mode="mode" @select="chooseMode" />
        <template v-else-if="panel === 'agents'">
          <NInput v-model:value="agentSearch" clearable placeholder="搜索专家名称或用途" :input-props="{ 'aria-label': '搜索对话专家' }"><template #prefix><Search :size="14" /></template></NInput>
          <p v-if="agentError" class="composer-add-error" role="alert">{{ agentError }}<NButton text size="tiny" @click="loadAgents">重试</NButton></p>
          <NSpin :show="loadingAgents"><div class="composer-add-results" role="listbox" aria-label="可用专家">
            <button v-for="item in filteredAgents" :key="item.key" type="button" role="option" :aria-label="`召唤${item.name}`" @click="chooseAgent(item)"><Bot :size="18" /><span><strong>{{ item.name }}</strong><small>{{ item.description }}</small></span><ChevronRight :size="14" /></button>
            <p v-if="!filteredAgents.length && !loadingAgents && !agentError" class="composer-add-empty">{{ agentSearch ? '没有找到匹配的专家。' : '当前暂无可用专家。' }}</p>
          </div></NSpin>
          <p class="composer-add-note">选择后新建专家会话，保留当前输入，不自动运行。</p>
          <button type="button" class="composer-add-directory" @click="action('browse-agents')">浏览全部专家<ArrowUpRight :size="14" /></button>
        </template>
        <template v-else-if="panel === 'skills'">
          <NInput v-model:value="skillSearch" clearable placeholder="搜索技能名称或用途" :input-props="{ 'aria-label': '搜索对话技能' }"><template #prefix><Search :size="14" /></template></NInput>
          <p v-if="optionsError" class="composer-add-error" role="alert">{{ optionsError }}<NButton text size="tiny" @click="emit('refresh-options')">重试</NButton></p>
          <NSpin :show="optionsLoading"><div class="composer-add-results" role="listbox" aria-label="可用技能">
            <button v-for="{ skill, selected, reason } in filteredSkills" :key="skill.id" type="button" role="option"
              :aria-selected="selected" :disabled="!!reason" :title="reason || skill.description" @click="chooseSkill(skill.id)">
              <Layers :size="18" />
              <span>
                <strong>{{ skill.name }}<em>{{ skill.release_no ? '发布 v' + skill.release_no : 'v' + skill.version }}</em></strong>
                <small>{{ reason || skill.description }}</small>
              </span>
              <Check v-if="selected" :size="15" />
            </button>
            <p v-if="!filteredSkills.length && !optionsLoading && !optionsError" class="composer-add-empty">{{ skillSearch ? '没有找到匹配的技能。' : '当前暂无可用技能，请联系管理员检查启用状态与权限。' }}</p>
          </div></NSpin>
          <button type="button" class="composer-add-directory" @click="action('browse-skills')">浏览全部技能<ArrowUpRight :size="14" /></button>
        </template>
      </section>
    </div>
  </NPopover>
</template>

<style scoped>
.composer-category-copy{display:flex;flex-direction:column;gap:3px}.composer-category-copy small{font-size:12px;line-height:1.5;font-weight:400;white-space:normal;color:var(--text-muted)}
.composer-add-note strong{display:block;margin-top:8px;font-weight:500;color:var(--warning)}
.composer-add-category:disabled{opacity:1;color:var(--text-muted);background:var(--surface-sunken)}
.composer-add-menu-list{max-height:calc(100dvh - 130px);overflow-y:auto}
</style>

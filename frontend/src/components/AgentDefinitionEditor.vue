<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { NButton, NDynamicTags, NInput, NModal, NSelect, NSwitch, useMessage } from 'naive-ui'
import { ArrowDown, ArrowUp, BookOpen, Bot, Check, Copy, FileText, FolderOpen, History, Plus, Settings2, X } from 'lucide-vue-next'
import { api, formatBytes } from '../api/client'
import { listDefinitions, listExpertReleases, saveDefinition, type ExpertReleaseRecord, type ManagedDefinition } from '../api/definitionCatalog'
import { previewContent, readAgentContent, saveContent, type AgentContent, type ContentEdit, type ContentReview } from '../api/agentContent'
import { agentForm, agentPayload, byteLength, changedFields, labels, maxTextBytes, shift, validKey, type AgentForm } from '../lib/agentEditor'
import { agentIcon, agentIcons } from '../lib/agentIcons'
import AgentSourceFiles from './AgentSourceFiles.vue'

type Executor = { key: string; name: string; version: number; required_skills: string[] }
type Section = 'basic' | 'instructions' | 'card' | 'runtime' | 'files' | 'version'
const props = defineProps<{ row?: ManagedDefinition; canManageFiles: boolean; memberPath?: string }>()
const emit = defineEmits<{
  close: []
  saved: [agent: ManagedDefinition, versions: boolean, created: boolean]
  versions: [agent: ManagedDefinition]
  folder: [agent: ManagedDefinition]
  member: [owner: ManagedDefinition, path: string]
  sync: []
}>()
const toast = useMessage()
const original = agentForm(props.row)
const form = ref(agentForm(props.row))
const sections = computed(() => [
  { key: 'basic', label: '基本信息', icon: Bot },
  { key: 'instructions', label: '角色指令', icon: FileText },
  { key: 'card', label: '卡片与详情', icon: BookOpen },
  { key: 'runtime', label: '流程与技能', icon: Settings2 },
  ...(props.row?.package_id ? [{ key: 'files', label: '实现包文件', icon: FolderOpen }] : []),
  ...(form.value.executor_key === 'workbuddy' ? [{ key: 'version', label: '版本与工具', icon: History }] : []),
] as { key: Section; label: string; icon: typeof Bot }[])
const active = ref<Section>('basic'), pane = ref<HTMLElement>(), navigation = ref<HTMLElement>()
const title = ref<HTMLElement>()
const saving = ref(false), reading = ref(false), error = ref(''), leaving = ref(false)
const copying = ref(false), copyKey = ref('')
const fileEditor = ref<InstanceType<typeof AgentSourceFiles>>(), source = shallowRef<AgentContent>()
const preloadEnabled = ref(false)
const currentRelease = shallowRef<ExpertReleaseRecord>()
const releaseError = ref('')
const texts = ref<Record<string,string>>({}), assets = ref<Record<string,string>>({})
const sourceLoading = ref(false), sourceError = ref(''), review = shallowRef<ContentReview>()
const historicalMember = ref(false)
const executors = ref<Executor[]>([]), executorError = ref(''), skillError = ref('')
const choicesLoading = ref(false), skillMenuOpen = ref(false)
const stageNames: Record<string,string> = { planning: '规划提纲', drafting: '起草正文', reviewing: '审校修订', custom: '自定义' }
type Option = { value: string; label: string; name: string; publicKey?: string }
const results = ref<Option[]>([]), seen = new Map<string, Option>()
const selectedExecutor = computed(() => executors.value.find(item => item.key === form.value.executor_key))
const lockedExecutor = computed(() => !!props.row?.package_id || (!copying.value && !!(props.row?.is_builtin || props.row?.published_release_id)))
const instructionBytes = computed(() => byteLength(form.value.instructions))
const changes = computed(() => changedFields(form.value, original))
const paths = computed(() => [...Object.keys(texts.value), ...Object.keys(assets.value)])
const preloadChanged = computed(() => !!source.value && source.value.preload_enabled !== preloadEnabled.value)
const dirty = computed(() => !!(changes.value.length || paths.value.length || copying.value || preloadChanged.value))
const fileChanges = computed(() => !!(paths.value.length || preloadChanged.value || (source.value && (copying.value || changes.value.includes('instructions')))))
const busy = computed(() => saving.value || reading.value)
const disabled = computed(() => busy.value || sourceLoading.value || !form.value.name.trim() || !form.value.key.trim())
const image = computed(() => {
  const path = source.value?.avatar_path
  const value = (path && assets.value[path]) || source.value?.avatar
  return form.value.icon === 'file-pen' && value ? 'data:image/png;base64,' + value : ''
})
const status = computed(() => {
  if (copying.value) return '新副本默认隐藏并停用，不继承发布版本。'
  if (props.row?.published_release_id) return '内容发布新版后生效，启用和显示开关立即生效。'
  if (form.value.is_enabled) return '未绑定发布版本，保存后新的调用将使用本次定义。'
  return '当前为停用状态，保存后不会启动任务。'
})
const navGroups: Record<Section, (keyof AgentForm)[]> = {
  basic: ['name', 'key', 'description', 'is_visible', 'is_enabled'], instructions: ['instructions'],
  card: ['icon', 'tags', 'abilities', 'examples', 'category', 'subtitle'], runtime: ['skill_ids', 'executor_key'],
  files: [], version: [],
}
const edited = (section: Section) => section === 'files' ? paths.value.length
  : (section === 'runtime' && preloadChanged.value) || changes.value.some(k => navGroups[section].includes(k))
const lists = [{ key: 'abilities', max: 500, label: '能力说明' }, { key: 'examples', max: 2000, label: '示例问题' }] as const
const controller = new AbortController()
let epoch = 0
let afterSaveVersions = false

function scrollToSection(section: Section) {
  const container = pane.value
  const block = container?.querySelector<HTMLElement>('[data-section="' + section + '"]')
  if (!block || !container) return
  container.scrollTop += block.getBoundingClientRect().top - container.getBoundingClientRect().top - 16
  active.value = section
}
function trackSection() {
  const container = pane.value
  if (!container) return
  const y = container.getBoundingClientRect().top + 60
  const blocks = Array.from(container.querySelectorAll<HTMLElement>('[data-section]'))
  const current = (container.scrollHeight - container.clientHeight - container.scrollTop < 2 ? blocks.at(-1)
    : blocks.filter(el => el.getBoundingClientRect().top <= y).at(-1))?.dataset.section
  if (current) active.value = current as Section
}
watch(active, async () => {
  await nextTick()
  const nav = navigation.value, item = nav?.querySelector<HTMLElement>('[aria-current=true]')
  if (nav && item && nav.scrollWidth > nav.clientWidth)
    nav.scrollLeft += item.getBoundingClientRect().left - nav.getBoundingClientRect().left - 8
})
function jumpToFile(path?: string | null) {
  if (path) fileEditor.value?.select(path)
  scrollToSection('files')
}
function selectExecutor(key: string) {
  form.value.executor_key = key
  form.value.executor_version = selectedExecutor.value?.version || 1
}
async function loadExecutors() {
  try {
    executors.value = (await api<{items: Executor[]}>('/agents/executors', { signal: controller.signal })).items
    executorError.value = ''
  } catch (e) { executorError.value = (e as Error).message }
}
async function loadSource() {
  const row = props.row
  if (!row?.package_id || !props.canManageFiles) return
  sourceLoading.value = true
  sourceError.value = ''
  try {
    const data = await readAgentContent(row.id, controller.signal)
    if (controller.signal.aborted) return
    if (data.revision !== row.version || data.package_id !== row.package_id) throw Error('列表已过期，请关闭编辑器并刷新列表。')
    if ('member_path' in data) {
      if (!data.entry_agent) historicalMember.value = true
      else if (!dirty.value) emit('member', data.entry_agent, data.member_path)
      else throw Error('这是包内成员，请先保留输入并重新打开所属专家入口。')
      return
    }
    source.value = data
    preloadEnabled.value = data.preload_enabled
  } catch (e) { sourceError.value = (e as Error).message }
  finally { sourceLoading.value = false }
  // 文件面板在加载态结束后才会挂载，等待它就绪再指定成员文件和滚动位置。
  if (props.memberPath && source.value) {
    await nextTick()
    jumpToFile(props.memberPath)
  }
}
async function loadRelease() {
  if (!props.row?.published_release_id) return
  try {
    const data = await listExpertReleases(props.row.id, 1)
    currentRelease.value = data.current_release ?? data.items.find(item => item.is_current)
  } catch (e) { releaseError.value = (e as Error).message }
}
async function searchSkills(query = '') {
  const request = ++epoch
  choicesLoading.value = true
  skillError.value = ''
  try {
    const data = await listDefinitions('skills', 1, query, 100)
    if (request !== epoch) return
    results.value = data.items.map(s => ({ value: s.id, name: s.name, publicKey: s.key,
      label: s.name + ' · ' + stageNames[s.stage || 'custom'] + (s.is_enabled ? '' : '（已停用）') }))
    for (const item of results.value) seen.set(item.value, item)
  } catch (e) { if (request === epoch) skillError.value = (e as Error).message }
  finally { if (request === epoch) choicesLoading.value = false }
}
const skillOptions = computed(() => {
  const options = new Map<string,Option>()
  for (const skill of props.row?.skills || []) options.set(skill.id, { value: skill.id, name: skill.name, publicKey: skill.is_private ? undefined : skill.key,
    label: skill.name + (skill.is_private ? ' · 包内' : ' · ' + stageNames[skill.stage]) + (skill.is_enabled ? '' : '（已停用）') })
  for (const skill of source.value?.private_skills || []) options.set(skill.id, { value: skill.id, name: skill.name,
    label: skill.name + ' · 包内' + (skill.is_enabled ? '' : '（已停用）') })
  for (const item of results.value) options.set(item.value, item)
  for (const id of form.value.skill_ids) if (seen.has(id)) options.set(id, seen.get(id)!)
  return [...options.values()]
})
const skillName = (id: string) => skillOptions.value.find(s => s.value === id)?.name || '不可用的技能'
const publicKey = (id: string) => skillOptions.value.find(s => s.value === id)?.publicKey
const privateFile = (id: string) => {
  const name = source.value?.private_skills.find(s => s.id === id)?.source_name
  return name && source.value?.files.find(f => f.skill === name)?.path
}
function toggleCopy() {
  copying.value = !copying.value
  if (!copying.value && (props.row?.is_builtin || props.row?.published_release_id)) selectExecutor(original.executor_key)
  scrollToSection('basic')
}
function close() {
  if (busy.value) return
  if (review.value) { review.value = undefined; error.value = ''; return }
  if (dirty.value) leaving.value = true
  else emit('close')
}
function warn(event: BeforeUnloadEvent) {
  if (dirty.value) { event.preventDefault(); event.returnValue = true }
}
onMounted(() => {
  void nextTick(() => title.value?.focus({ preventScroll: true }))
  void loadExecutors()
  void searchSkills()
  void loadSource()
  void loadRelease()
  window.addEventListener('beforeunload', warn)
})
onBeforeUnmount(() => {
  epoch++
  controller.abort()
  window.removeEventListener('beforeunload', warn)
})

function invalid(section: Section, message: string) {
  error.value = message
  scrollToSection(section)
  return false
}
function validate() {
  const f = form.value
  if (!f.name.trim() || !validKey(copying.value ? copyKey.value : f.key))
    return invalid('basic', '请填写名称。标识须为 2–64 位，以小写字母开头，可含小写字母、数字、短横线或下划线。')
  if (copying.value && copyKey.value.trim() === f.key) return invalid('basic', '请为副本填写不同的唯一标识。')
  if (instructionBytes.value > maxTextBytes) return invalid('instructions', '角色指令不能超过 256 KiB。')
  if (f.executor_key === 'workbuddy' && !f.instructions.trim() && (f.is_enabled || props.row?.package_id))
    return invalid('instructions', '请补充通用专家的角色指令。')
  if (!f.category.trim() || f.tags.some(t => t.length > 120) || f.tags.length > 12)
    return invalid('card', '请填写分类，标签最多 12 个，每个不超过 120 字。')
  if (f.skill_ids.length > 20) return invalid('runtime', '最多关联 20 项技能。')
  if (props.row?.package_id && (copying.value || changes.value.includes('instructions')) && !source.value && !historicalMember.value && props.canManageFiles)
    return invalid('files', '修改源包或另存为需要先加载完整实现包。')
  if (source.value?.copy_reason && !copying.value && (fileChanges.value || changes.value.some(key => !['is_visible', 'is_enabled'].includes(key))))
    return invalid('basic', '原件由目录维护。请选择「另存为」保存独立副本，或从目录同步更新。')
  if (Object.values(texts.value).some(t => byteLength(t) > maxTextBytes)) return invalid('files', '单个文本文件不能超过 256 KiB。')
  return true
}

async function save(openVersions = false) {
  if (busy.value || sourceLoading.value) return
  error.value = ''
  leaving.value = false
  if (!validate()) return
  saving.value = true
  const row = props.row
  try {
    const copy = copying.value ? copyKey.value.trim() : undefined
    let saved: ManagedDefinition
    if (fileChanges.value && source.value && row) {
      const command: ContentEdit = { definition: agentPayload(form.value, row), texts: texts.value,
        assets: assets.value, package_id: source.value.package_id, copy_key: copy, preload_enabled: preloadEnabled.value }
      if (!review.value) {
        afterSaveVersions = openVersions
        review.value = await previewContent(row.id, command)
        return
      }
      openVersions = afterSaveVersions
      saved = await saveContent(row.id, command, review.value.digest)
    } else {
      saved = await saveDefinition('agents', agentPayload(form.value, row, copy), copy ? undefined : row?.id)
    }
    if (!controller.signal.aborted) emit('saved', saved, openVersions && !copying.value, !row || !!copy)
  } catch (e) {
    error.value = (e as Error).message
    if (review.value) review.value = undefined
  } finally { saving.value = false }
}
function versions() {
  if (dirty.value || !props.row) void save(true)
  else emit('versions', props.row)
}
function openRelated(destination: 'folder' | 'sync') {
  if (dirty.value) { toast.info('请先保存本次修改，再打开其他编辑窗口。'); return }
  if (destination === 'folder' && props.row) emit('folder', props.row)
  else emit('sync')
}
</script>

<template>
  <NModal show preset="card" class="definition-editor agent-editor" role="dialog"
    :aria-label="row ? '编辑智能体' : '新增智能体'" :mask-closable="!busy" :close-on-esc="!busy"
    :closable="!busy" :style="{ width: 'min(1100px, calc(100vw - 24px))' }"
    :content-style="{ padding: 0, maxHeight: 'none', overflow: 'hidden' }" :auto-focus="false"
    @update:show="value => { if (!value) close() }">
    <template #header>
      <div ref="title" class="editor-title" tabindex="-1">
        <span>{{ review ? '核对变更' : copying ? '另存智能体' : row ? '编辑智能体' : '新增智能体' }}</span>
        <small v-if="row">定义 v{{ row.version }}</small>
        <span v-if="dirty" class="unsaved">未保存</span>
      </div>
    </template>
    <div v-show="!review" class="edit-layout" :inert="saving || sourceLoading || leaving || !!review">
      <aside>
        <div class="identity">
          <span class="icon-preview">
            <img v-if="image" :src="image" alt="" />
            <component v-else :is="agentIcon(form.icon, source?.kind === 'team')" :size="23" />
          </span>
          <strong>{{ form.name || '新智能体' }}</strong>
          <span>{{ source?.kind === 'team' ? '专家团' : row?.is_builtin ? '内置专家' : row?.package_id ? '导入专家' : '自定义专家' }}</span>
        </div>
        <nav ref="navigation" aria-label="智能体编辑分区">
          <button v-for="section in sections" :key="section.key" type="button" :aria-current="section.key === active" :aria-label="section.label"
            @click="scrollToSection(section.key)">
            <component :is="section.icon" :size="16" />{{ section.label }}
            <small v-if="section.key === 'files' && source">{{ source.files.length }}</small>
            <i v-if="edited(section.key)" aria-hidden="true" />
          </button>
        </nav>
        <div v-if="row" class="source-status">
          <span>{{ row.published_release_id ? '已有发布版本' : '未绑定发布版本' }}</span>
          <span v-if="source" :title="source.name">{{ source.name }} · {{ source.version }}</span>
        </div>
      </aside>
      <div ref="pane" class="edit-pane" @scroll="trackSection">
        <section data-section="basic">
          <div class="line">
            <h3>基本信息</h3>
            <NButton v-if="row && (!row.package_id || source)" text type="primary" size="small" @click="toggleCopy">
              <template #icon><Copy :size="14" /></template>{{ copying ? '返回编辑原件' : '另存为' }}
            </NButton>
          </div>
          <p v-if="source?.copy_reason && !copying" class="notice">{{ source.copy_reason }} 可将修改另存为独立副本。</p>
          <p v-if="historicalMember" class="notice">这是历史包内角色，修改此定义不会更新当前专家团。请从现用专家团入口修订成员。</p>
          <p v-if="sourceError" class="notice" role="alert">{{ sourceError }} <NButton size="small" text @click="loadSource">重试</NButton></p>
          <p v-if="copying" class="notice">原智能体及已发布的会话将保留。请为新副本指定不同的标识。</p>
          <div class="pair">
            <div class="field"><label for="agent-edit-name">名称 <em>*</em></label>
              <NInput v-model:value="form.name" :maxlength="64" placeholder="输入智能体名称"
                :input-props="{ id: 'agent-edit-name', 'aria-label': '定义名称' }" />
            </div>
            <div class="field"><label for="agent-edit-key">{{ copying ? '副本标识' : '唯一标识' }} <em>*</em></label>
              <NInput v-if="copying" v-model:value="copyKey" :maxlength="64" placeholder="例如 idea-miner-v2"
                :input-props="{ id: 'agent-edit-key', 'aria-label': '副本标识' }" />
              <NInput v-else v-model:value="form.key" :disabled="!!row" :maxlength="64" placeholder="例如 idea-miner"
                :input-props="{ id: 'agent-edit-key', 'aria-label': '定义标识', title: row ? '历史会话使用此标识，如需更改可另存为副本' : '' }" />
            </div>
          </div>
          <div class="field"><label for="agent-edit-description">说明</label>
            <NInput v-model:value="form.description" type="textarea" :maxlength="2000" :autosize="{ minRows: 2, maxRows: 6 }"
              placeholder="向使用者说明适用任务和交付内容" :input-props="{ id: 'agent-edit-description', 'aria-label': '定义说明' }" />
          </div>
          <div v-if="!copying" class="switches">
            <label><NSwitch v-model:value="form.is_enabled" aria-label="编辑启用状态" />启用</label>
            <label><NSwitch v-model:value="form.is_visible" aria-label="编辑显示状态" />在能力中心显示</label>
          </div>
        </section>
        <section data-section="instructions">
          <div class="line">
            <h3><label for="agent-edit-text">角色指令</label></h3>
            <span :class="{ danger: instructionBytes > maxTextBytes }">{{ form.instructions.length.toLocaleString() }} 字符 · {{ formatBytes(instructionBytes) }} / 256 KiB</span>
          </div>
          <textarea id="agent-edit-text" v-model="form.instructions" class="role-text" aria-label="定义指令" spellcheck="false"
            placeholder="描述角色、工作步骤、交付格式与边界。支持 Markdown。" />
          <div v-if="source" class="line">
            <span>正文与入口文件一起保存。文件头可配置预载技能等属性。</span>
            <NButton text size="small" type="primary" @click="jumpToFile(source.entry_path)">编辑角色配置</NButton>
          </div>
        </section>
        <section data-section="card">
          <h3>卡片与详情</h3>
          <div class="pair">
            <div class="field"><label for="agent-edit-intro">简短介绍</label>
              <NInput v-model:value="form.subtitle" :maxlength="200" :input-props="{ id: 'agent-edit-intro', 'aria-label': '简短介绍' }" />
            </div>
            <div class="field"><label for="agent-edit-category">分类 <em>*</em></label>
              <NInput v-model:value="form.category" :maxlength="64" :input-props="{ id: 'agent-edit-category', 'aria-label': '分类' }" />
            </div>
          </div>
          <div class="field">
            <span>卡片图标</span>
            <div class="icons">
              <button v-for="option in agentIcons" :key="option.key" :aria-label="'图标 ' + option.name"
                :title="option.name" :aria-pressed="form.icon === option.key" @click="form.icon = option.key">
                <img v-if="source?.avatar && option.key === 'file-pen'" :src="'data:image/png;base64,' + source.avatar" alt="" />
                <component v-else :is="option.icon" :size="19" />
              </button>
              <NButton v-if="source?.avatar_path" text type="primary" size="small" @click="jumpToFile(source.avatar_path)">替换包内头像</NButton>
            </div>
          </div>
          <div class="field">
            <div class="line"><span>标签</span><small>{{ form.tags.length }} / 12</small></div>
            <NDynamicTags v-model:value="form.tags" :max="12" :input-props="{ maxlength: 120, placeholder: '输入后回车' }">
              <template #trigger="{ activate, disabled: full }"><NButton size="small" dashed :disabled="full" @click="activate"><Plus :size="14" />添加标签</NButton></template>
            </NDynamicTags>
          </div>
          <div v-for="group in lists" :key="group.key" class="field">
            <div class="line"><span>{{ group.label }}</span>
              <NButton text type="primary" size="small" :disabled="form[group.key].length >= 12" @click="form[group.key].push('')">
                <Plus :size="14" />添加{{ group.label }}
              </NButton>
            </div>
            <span v-if="!form[group.key].length" class="muted">尚未填写，可添加最多 12 项。</span>
            <div v-for="(_, index) in form[group.key]" :key="index" class="ordered">
              <NInput v-model:value="form[group.key][index]" type="textarea" :autosize="{ minRows: 1, maxRows: 6 }"
                :maxlength="group.max" :input-props="{ 'aria-label': group.label + ' ' + (index + 1) }" />
              <button :disabled="!index" :aria-label="'上移' + group.label + (index + 1)" @click="shift(form[group.key], index, -1)"><ArrowUp :size="15" /></button>
              <button :disabled="index === form[group.key].length - 1" :aria-label="'下移' + group.label + (index + 1)" @click="shift(form[group.key], index, 1)"><ArrowDown :size="15" /></button>
              <button :aria-label="'移除' + group.label + (index + 1)" @click="form[group.key].splice(index, 1)"><X :size="15" /></button>
            </div>
          </div>
        </section>
        <section data-section="runtime">
          <h3>流程与技能</h3>
          <div class="field">
            <div class="line"><span>执行流程</span><small>流程版本 v{{ form.executor_version }}</small></div>
            <NSelect :value="form.executor_key" :disabled="lockedExecutor" :input-props="{ 'aria-label': '专家执行流程' }"
              :options="executors.map(item => ({ label: item.name, value: item.key }))" @update:value="selectExecutor" />
            <span class="muted" v-if="lockedExecutor">{{ row?.package_id ? '实现包使用通用专家流程。' : '已发布或内置智能体的执行流程固定，可另存为副本调整。' }}</span>
            <p v-if="executorError" role="alert" class="danger">{{ executorError }} <NButton text @click="loadExecutors">重试</NButton></p>
          </div>
          <div class="field">
            <div class="line"><span>关联 Skill</span><small>{{ form.skill_ids.length }} / 20</small></div>
            <NSelect v-model:value="form.skill_ids" v-model:show="skillMenuOpen" role="combobox" aria-label="关联 Skill"
              aria-haspopup="listbox" :aria-expanded="skillMenuOpen" tabindex="0" @keydown.enter.self.prevent="skillMenuOpen = true"
              :options="skillOptions" multiple filterable remote :loading="choicesLoading" :max-tag-count="3"
              :input-props="{ role: 'combobox', 'aria-label': '搜索关联 Skill' }" placeholder="按名称或标识搜索技能" @search="searchSkills" />
            <p v-if="skillError" role="alert" class="danger">{{ skillError }} <NButton text @click="searchSkills()">重试</NButton></p>
            <span v-if="selectedExecutor?.required_skills.length" class="muted">启用前需关联{{ selectedExecutor.required_skills.join('、') }}。</span>
            <span v-else class="muted">按下方顺序关联技能。公共技能由 Skill 管理页统一维护。</span>
            <div v-for="(id, index) in form.skill_ids" :key="id" class="ordered skill">
              <span>{{ skillName(id) }}</span>
              <NButton v-if="privateFile(id)" size="small" text type="primary" @click="jumpToFile(privateFile(id))">编辑包内技能</NButton>
              <RouterLink v-else-if="canManageFiles && publicKey(id)" class="manage-skill" target="_blank" rel="noopener"
                :to="{ path: '/admin/agents-skills', query: { tab: 'skills', q: publicKey(id) } }"
                title="新窗口打开，修改会影响其他引用此技能的智能体">管理共享技能</RouterLink>
              <button :disabled="!index" :aria-label="'上移技能 ' + skillName(id)" @click="shift(form.skill_ids, index, -1)"><ArrowUp :size="15" /></button>
              <button :disabled="index === form.skill_ids.length - 1" :aria-label="'下移技能 ' + skillName(id)" @click="shift(form.skill_ids, index, 1)"><ArrowDown :size="15" /></button>
              <button :aria-label="'解除关联 ' + skillName(id)" @click="form.skill_ids.splice(index, 1)"><X :size="15" /></button>
            </div>
          </div>
          <div v-if="source?.private_skills.length" class="field">
            <div class="switches"><label><NSwitch v-model:value="preloadEnabled" aria-label="按角色预载技能" />按角色预载技能</label>
              <NButton text size="small" type="primary" @click="jumpToFile(source.entry_path)">查看角色声明</NButton>
            </div>
            <span class="muted">开启后，每个角色只预载文件头 skills 中已关联的包内规程，合计最多 24,000 字。工具范围由发布版本决定。</span>
          </div>
        </section>
        <section v-if="row?.package_id" data-section="files">
          <div class="line"><h3>实现包文件</h3>
            <NButton v-if="row.zip_editor && canManageFiles" text type="primary" size="small" @click="openRelated('folder')">本地文件</NButton>
          </div>
          <p v-if="!canManageFiles" class="muted">查看完整实现包需要智能体和技能管理权限。</p>
          <p v-else-if="historicalMember" class="muted">该归档已没有对应的现用入口，原始文件保留在历史包中。</p>
          <p v-else-if="sourceLoading" role="status">正在读取实现包…</p>
          <p v-else-if="sourceError" role="alert" class="danger">{{ sourceError }} <NButton text @click="loadSource">重试</NButton></p>
          <template v-else-if="source">
            <p v-if="memberPath" class="notice">已定位「{{ row.name }}」的成员文件 {{ memberPath }}。保存后将一并修订所属智能体。</p>
            <p class="muted">{{ source.name }} · {{ source.version }} · {{ source.files.length }} 个文件。保存会生成独立修订，保留原包和本机文件。脚本只作为资料保存。</p>
            <AgentSourceFiles ref="fileEditor" v-model:texts="texts" v-model:assets="assets" :source="source" :locked="saving"
              @reading="value => reading = value" @instructions="scrollToSection('instructions')" />
          </template>
        </section>
        <section v-if="form.executor_key === 'workbuddy'" data-section="version">
          <h3>版本与工具</h3>
          <p v-if="releaseError" class="danger" role="alert">{{ releaseError }}</p>
          <div v-if="currentRelease && !copying" class="release">
            <strong>默认版本 v{{ currentRelease.release_no }} · 定义 v{{ currentRelease.definition_revision }}{{ currentRelease.revoked ? '（已撤回）' : '' }}</strong>
            <div v-if="currentRelease.expert_type === 'team'">协作方式 · {{ currentRelease.team_execution === 'parallel' ? '受控并行' : '同步委派' }}</div>
            <div>已配置工具 · {{ currentRelease.tool_keys.join('、') || '无' }}</div>
          </div>
          <p class="muted">发布前可调整工具范围、团队成员与执行方式。包内成员在插件清单中配置。历史会话保留已绑定的版本。</p>
          <NButton v-if="source?.copy_reason && !copying" @click="openRelated('sync')">打开目录同步</NButton>
          <p v-else-if="copying" class="notice">保存后可在副本的版本页单独配置。</p>
          <NButton v-else :disabled="disabled" @click="versions">{{ dirty || !row ? '保存并打开版本管理' : '管理版本与工具' }}</NButton>
        </section>
      </div>
    </div>
    <div v-if="review" class="review edit-layout">
      <section>
        <h3>{{ review.name }} · {{ review.version }}</h3>
        <p class="muted">{{ copying ? '将创建独立副本，标识为 ' + copyKey : '本次只保存定义和实现包，不会自动发布版本。' }}</p>
        <dl>
          <dt>定义变更</dt><dd>{{ [...changes.map(key => labels[key]), ...(preloadChanged ? ['预载设置'] : [])].join('、') || '保留当前表单' }}</dd>
          <dt>文件变更</dt><dd>
            <div v-for="path in paths" :key="path">{{ path }}</div>
            <div v-if="changes.includes('instructions') && source && !paths.includes(source.entry_path)">{{ source.entry_path }}</div>
            <template v-if="!paths.length && !changes.includes('instructions')">保留原包内容</template>
          </dd>
          <dt>包内技能</dt><dd>{{ review.skills.join('、') || '无' }}</dd>
          <dt>预载规程</dt><dd>
            <div v-for="(methods, role) in review.preloads" :key="role">{{ role }} · {{ methods.join('、') }}</div>
            <template v-if="!Object.keys(review.preloads).length">无</template>
          </dd>
          <template v-if="review.members.length"><dt>成员</dt><dd>{{ review.members.join('、') }}</dd></template>
          <dt>分类</dt><dd>{{ review.card.category }}</dd>
          <dt>简短介绍</dt><dd>{{ review.card.subtitle || '未填写' }}</dd>
          <dt>说明</dt><dd>{{ review.card.description || '未填写' }}</dd>
          <dt>标签</dt><dd>{{ review.card.tags?.join('、') || '无' }}</dd>
          <dt>能力说明</dt><dd>{{ review.card.abilities?.join('\n') || '无' }}</dd>
          <dt>示例问题</dt><dd>{{ review.card.examples?.join('\n') || '无' }}</dd>
        </dl>
        <p v-for="notice in review.warnings" :key="notice" class="notice">{{ notice }}</p>
      </section>
    </div>
    <template #footer>
      <div v-if="leaving" class="footer" role="alert">
        <strong>还有未保存的修改，确定离开吗？</strong>
        <NButton @click="leaving = false">继续编辑</NButton>
        <NButton type="error" secondary @click="emit('close')">放弃修改</NButton>
      </div>
      <div v-else class="footer">
        <span v-if="error" role="alert" class="danger">{{ error }}</span>
        <span v-else class="muted" role="status">{{ sourceLoading ? '正在读取实现包…' : status }}</span>
        <NButton :disabled="busy" @click="close">{{ review ? '返回编辑' : '取消' }}</NButton>
        <NButton type="primary" :loading="saving" :disabled="disabled" @click="save()">
          <template #icon><Check :size="16" /></template>
          {{ review ? (copying ? '确认另存为' : '确认保存定义') : fileChanges ? '核对变更' : copying ? '保存副本' : '保存定义' }}
        </NButton>
      </div>
    </template>
  </NModal>
</template>

<style scoped>
:global(.n-card.agent-editor) { overflow:hidden; border-radius:14px }
:global(.agent-editor.n-card > .n-card-header) { padding:16px 22px; border-bottom:1px solid var(--border-soft) }
:global(.agent-editor.n-card > .n-card__footer) { padding:14px 22px; border-top:1px solid var(--border-soft) }
.editor-title,.line,.footer,.switches,.switches label,.icons,.ordered { display:flex; align-items:center; gap:10px }
.editor-title { font-size:18px; line-height:26px; color:var(--text-primary); font-weight:600; outline:none }
.editor-title small,.unsaved { font-size:12px; font-weight:400; color:var(--text-muted) }
.unsaved { color:var(--warning); padding:1px 7px; background:var(--warning-soft); border-radius:5px; line-height:20px }
.edit-layout { display:grid; grid-template-columns:200px minmax(0,1fr); grid-template-rows:minmax(0,1fr); height:min(710px, calc(100dvh - 186px)); color:var(--text-primary); font-size:14px }
aside { display:flex; flex-direction:column; background:var(--surface-sunken); border-right:1px solid var(--border-soft); padding:22px 12px; overflow-y:auto; min-width:0 }
.identity { padding:0 6px 18px; display:grid; grid-template-columns:39px 1fr; column-gap:10px; align-items:center; font-size:12px; color:var(--text-muted); border-bottom:1px solid var(--border-soft) }
.identity strong { font-size:14px; color:var(--text-primary); font-weight:600; overflow:hidden; overflow-wrap:anywhere; line-height:1.55; display:-webkit-box; -webkit-line-clamp:3; -webkit-box-orient:vertical }
.icon-preview { display:grid; place-items:center; grid-row:span 2; background:var(--accent-soft); color:var(--accent); border-radius:10px; height:39px; overflow:hidden }
.icon-preview img, .icons button img { width:100%; height:100%; object-fit:cover }
nav { display:grid; gap:5px; margin-top:16px }
nav button,.ordered button:not(.n-button),.icons button:not(.n-button) { display:flex; align-items:center; color:var(--text-secondary); background:transparent; border:0; border-radius:7px }
nav button { gap:10px; padding:11px 13px; white-space:nowrap; line-height:20px }
nav button[aria-current=true],nav button:hover,.ordered button:not(.n-button):enabled:hover,.icons button:not(.n-button):hover { background:var(--accent-soft); color:var(--accent) }
nav button[aria-current=true] { font-weight:600 }
nav i { display:block; margin-left:auto; width:6px; height:6px; border-radius:50%; background:var(--accent) }
nav small { font-size:12px }
.source-status { margin-top:auto; border-top:1px solid var(--border-soft); padding:13px 6px 0; display:grid; font-size:12px; gap:4px; color:var(--text-muted) }
.source-status span { overflow:hidden; text-overflow:ellipsis; white-space:nowrap }
.edit-pane { overflow-y:auto; padding:0 30px 26px; overscroll-behavior:contain; scrollbar-gutter:stable }
section { display:grid; grid-template-columns:minmax(0,1fr); gap:16px; padding:23px 0 26px }
section + section { border-top:1px solid var(--border-soft) }
.line { justify-content:space-between; flex-wrap:wrap; gap:5px }
h3 { font-size:16px; margin:0; line-height:24px; font-weight:600 }
p { margin:0 }
.pair { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:18px }
.field { min-width:0; display:grid; grid-template-columns:minmax(0,1fr); gap:7px; font-size:13px; line-height:20px }
.field em,.danger { color:var(--danger); font-style:normal }
.switches { flex-wrap:wrap; gap:10px 26px; font-size:13px }
.muted,.line small,section > .line > span,.danger { color:var(--text-muted); font-size:12px; line-height:1.7 }
.danger,section > .line > .danger { color:var(--danger) }
.notice { font-size:13px; padding:10px 14px; background:var(--warning-soft); color:var(--warning); border-radius:7px }
.role-text { resize:vertical; width:100%; height:clamp(220px,34dvh,400px); min-height:140px; max-height:65dvh; border-radius:8px; border:1px solid var(--border); background:var(--surface); padding:13px 16px; font-size:14px; color:var(--text-primary); line-height:1.85; tab-size:2; outline-offset:0 }
.role-text:focus { border-color:var(--accent); outline:2px solid var(--accent-soft) }
.icons { flex-wrap:wrap }
.icons button:not(.n-button) { width:38px; height:38px; border:1px solid var(--border); padding:0; overflow:hidden; justify-content:center }
.icons button[aria-pressed=true]:not(.n-button) { border-color:var(--accent); color:var(--accent); background:var(--accent-soft) }
.ordered { gap:4px }
.ordered > :first-child { flex:1; min-width:0; overflow-wrap:anywhere }
.ordered button:not(.n-button) { padding:7px }
.skill { border-bottom:1px solid var(--border-soft); padding:4px 0 }
.manage-skill { color:var(--accent); margin:0 6px }
.manage-skill:hover { text-decoration:underline }
.release { display:grid; gap:6px; font-size:13px; overflow-wrap:anywhere; line-height:1.7 }
.footer { justify-content:flex-end }
.footer > :first-child { margin-right:auto; max-height:64px; overflow:auto; overflow-wrap:anywhere }
.review { display:block; overflow:auto; padding:0 28px; overflow-wrap:anywhere }
.review dl { display:grid; grid-template-columns:100px minmax(0,1fr); margin:0; align-content:start }
.review dt,.review dd { margin:0; padding:12px 0; border-top:1px solid var(--border-soft); white-space:pre-wrap }
.review dt { color:var(--text-muted) }
@media(max-width:800px) {
  :global(.agent-editor.n-card > .n-card-header) { padding:12px 15px }
  :global(.agent-editor.n-card > .n-card__footer) { padding:10px 15px }
  .edit-layout { grid-template-columns:minmax(0,1fr); grid-template-rows:auto minmax(0,1fr); height:calc(100dvh - 180px) }
  .edit-pane,.review { padding:0 16px 14px; scrollbar-gutter:auto }
  aside { padding:7px 10px; border-right:0; border-bottom:1px solid var(--border-soft); overflow:hidden }
  .identity,.source-status { display:none }
  nav { display:flex; margin:0; overflow-x:auto; scrollbar-width:thin }
  nav button { padding:8px 10px; font-size:13px; gap:6px }
  nav button:focus-visible { outline-offset:-2px }
  section { padding:18px 0; gap:14px }
  .footer { gap:7px }
}
@media(max-width:570px) {
  .footer { flex-wrap:wrap }
  .footer > :first-child { flex-basis:100%; max-height:42px }
  .pair { grid-template-columns:minmax(0,1fr); gap:12px }
  .editor-title { font-size:16px; gap:7px }
  .review dl { grid-template-columns:80px minmax(0,1fr); font-size:13px }
  .skill { flex-wrap:wrap }
  .skill > :first-child { flex-basis:100% }
}
@media(max-height:500px) {
  .edit-layout { height:calc(100dvh - 145px) }
  .footer > .muted,.identity,.source-status { display:none }
  .footer > :first-child { flex-basis:auto; max-width:45%; max-height:40px }
  aside { padding:5px 8px }
  nav { margin:0 }
}
</style>

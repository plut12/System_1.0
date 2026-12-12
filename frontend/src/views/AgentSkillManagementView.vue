<!-- 为管理员提供专家与技能定义编辑、执行器和技能关联配置以及能力包导入入口。 -->
<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { useAuth } from '../stores/auth'
import { NButton, NForm, NFormItem, NInput, NModal, NPagination, NSelect, NSpin, NSwitch, NTag, useMessage } from 'naive-ui'
import { Bot, Plus, RefreshCw, Search, Upload, Wrench } from 'lucide-vue-next'
import WorkBuddyImportModal from '../components/WorkBuddyImportModal.vue'
import ExpertReleaseModal from '../components/ExpertReleaseModal.vue'
import SkillReleaseModal from '../components/SkillReleaseModal.vue'
import { configureControlledSearch, listDefinitions, saveDefinition, type DefinitionKind, type ManagedDefinition } from '../api/definitionCatalog'
import { api, formatTime } from '../api/client'

const route = useRoute(), auth = useAuth()
const routeSearch = () => route.query.tab === 'skills' && typeof route.query.q === 'string' ? route.query.q.slice(0, 100) : ''
const toast = useMessage(), kind = ref<DefinitionKind>(route.query.tab === 'skills' ? 'skills' : 'agents'), query = ref(routeSearch()), page = ref(1), total = ref(0)
const rows = ref<ManagedDefinition[]>([]), loading = ref(false), error = ref(''), rowBusy = ref(''), editorOpen = ref(false), saving = ref(false)
const editing = ref<ManagedDefinition | null>(null), choices = ref<ManagedDefinition[]>([]), choicesLoading = ref(false)
type PolicyFlag = 'allow_skill_discovery' | 'allow_sandbox_compute'
interface ExecutionPolicy { revision: number; policy: Record<string, unknown> & Record<PolicyFlag, boolean> }
const executionPolicy = ref<ExecutionPolicy>(), policyBusy = ref(false)
const readPolicy = () => api<ExecutionPolicy>('/conversations/execution-policy')
async function togglePolicy(key: PolicyFlag, value: boolean) {
  if (!executionPolicy.value || policyBusy.value) return
  policyBusy.value = true
  try {
    const current = executionPolicy.value
    executionPolicy.value = await api<ExecutionPolicy>('/conversations/execution-policy', { method: 'PATCH',
      body: JSON.stringify({ expected_revision: current.revision, policy: { ...current.policy, [key]: value } }) })
  } catch (error) {
    toast.error((error as Error).message)
    executionPolicy.value = await readPolicy().catch(() => undefined)
  } finally { policyBusy.value = false }
}
onMounted(() => {
  if (auth.can('roles:manage')) void readPolicy().then(value => { executionPolicy.value = value }).catch(() => {})
})
// 指令超过编辑阈值时切换到长文本提示。
const longInstructions = computed(() => (editing.value?.instructions.length || 0) > 12000)
const form = ref({ key: '', name: '', description: '', instructions: '', is_visible: true, is_enabled: false,
  executor_key: 'manuscript', subtitle: '', category: '内容创作', tags: '', abilities: '', examples: '', skill_ids: [] as string[], stage: 'custom', input_schema: '{}', output_schema: '{}', tool_names: '', required_permissions: '', runtime_config: '', discovery_config: '' })
const executors = ref<{ key: string; name: string; required_skills: string[] }[]>([])
const importOpen = ref(false)
const canImportUpdates = computed(() => auth.can('agents:manage') && auth.can('skills:manage'))
const packageTarget = ref<ManagedDefinition>()
const releaseAgent = ref<ManagedDefinition>()
const releaseSkill = ref<ManagedDefinition>()
const addingPreset = ref(false)
async function adaptSearch(row: ManagedDefinition) {
  if (rowBusy.value) return
  rowBusy.value = row.id
  try {
    releaseSkill.value = await configureControlledSearch(row.id, row.version)
    await load()
    toast.success('受控搜索草稿已配置，可预览发布')
  } catch (e) { toast.error((e as Error).message) }
  finally { rowBusy.value = '' }
}
async function addEvidenceReview() {
  if (addingPreset.value) return
  addingPreset.value = true
  try {
    const preset = await api<ManagedDefinition>('/admin/skills/presets/technical-report-evidence-review', { method: 'POST' })
    if (kind.value === 'skills') { releaseSkill.value = preset; void load() }
  } catch (e) { toast.error((e as Error).message) }
  finally { addingPreset.value = false }
}
const importTarget = computed(() => packageTarget.value ? { id: packageTarget.value.id, expected_version: packageTarget.value.version, kind: packageTarget.value.executor_key ? 'agent' as const : 'skill' as const } : undefined)
// 查找当前执行器并显示它所要求的技能。
const executorHint = computed(() => {
  // 按执行器键定位配置。
  const selected = executors.value.find(item => item.key === form.value.executor_key)
  return selected ? selected.required_skills.length ? `启用前需关联：${selected.required_skills.join('、')}。` : '无需固定阶段 Skill，可按任务选用关联能力。' : '请选择已注册的执行流程。'
})
const editorError = ref(''), executorError = ref('')
const skillMenuOpen = ref(false)
const stageLabels: Record<string, string> = { planning: '规划提纲', drafting: '起草正文', reviewing: '审校修订', custom: '自定义' }
/** title: 按当前管理标签显示专家或技能名称。 */
const title = computed(() => kind.value === 'agents' ? '智能体' : 'Skill')
/** skillOptions: 合并已有绑定和搜索结果并按 ID 去重，隐藏或停用的既有引用仍能辨认。 */
const skillOptions = computed(() => [...new Map([...(editing.value?.skills || []).map(/** 把管理员定义编辑记录适配为所需列表或选项，保留稳定标识及真实状态。 */ s => ({ ...s, version: 0, key: '', description: '', instructions: '', is_builtin: false, created_at: '', updated_at: '' })), ...choices.value].map(/** 按稳定 ID 建立去重键值对，合并记录时采用同 ID 的最新数据。 */ s => [s.id, s])).values()].map(/** 把管理员定义编辑记录适配为所需列表或选项，保留稳定标识及真实状态。 */ s => ({ value: s.id, label: `${s.name} · ${stageLabels[s.stage || 'custom']}${s.is_enabled ? '' : '（已停用）'}` })))
let loadEpoch = 0, choiceEpoch = 0, categoryEpoch = 0, editorEpoch = 0
/** 按管理员筛选、页码和当前标签读取定义，丢弃切换后的过期响应。 */
async function load() {
  const epoch = ++loadEpoch
  rows.value = []; total.value = 0; loading.value = true; error.value = ''
  try { const data = await listDefinitions(kind.value, page.value, query.value); if (epoch === loadEpoch) { rows.value = data.items; total.value = data.total } }
  catch (e) { if (epoch === loadEpoch) error.value = (e as Error).message }
  finally { if (epoch === loadEpoch) loading.value = false }
}
/** 搜索可关联技能选项，保留组织与阶段限制，供专家编辑使用。 */
async function searchSkills(value = '') {
  const epoch = ++choiceEpoch; choicesLoading.value = true
  try { const data = await listDefinitions('skills', 1, value, 100); if (epoch === choiceEpoch) choices.value = data.items }
  catch (e) { if (epoch === choiceEpoch) editorError.value = (e as Error).message }
  finally { if (epoch === choiceEpoch) choicesLoading.value = false }
}
/** 从指定定义建立编辑副本，新增时重置表单，避免直接修改列表对象。 */
function edit(row?: ManagedDefinition) {
  if (row && !rows.value.includes(row)) return
  editorEpoch++; choiceEpoch++
  choices.value = []; choicesLoading.value = false; saving.value = false
  skillMenuOpen.value = false
  editing.value = row || null; editorError.value = ''
  form.value = { key: row?.key || '', name: row?.name || '', description: row?.description || '', instructions: row?.instructions || '',
    is_visible: row?.is_visible ?? true, is_enabled: row?.is_enabled ?? false, executor_key: row?.executor_key || 'manuscript', subtitle: row?.subtitle || '', category: row?.category || '内容创作',
    tags: row?.tags?.join('，') || '', abilities: row?.abilities?.join('\n') || '', examples: row?.examples?.join('\n') || '',
    skill_ids: [...row?.skill_ids || []], stage: row?.stage || 'custom', input_schema: JSON.stringify(row?.input_schema || {}, null, 2), output_schema: JSON.stringify(row?.output_schema || {}, null, 2),
    tool_names: row?.tool_names?.join('，') || '', required_permissions: row?.required_permissions?.join('，') || '', runtime_config: row?.runtime_config ? JSON.stringify(row.runtime_config, null, 2) : '',
    discovery_config: row?.discovery_config ? JSON.stringify(row.discovery_config, null, 2) : '' }
  editorOpen.value = true
  if (kind.value === 'agents') void searchSkills()
}
/** split: 把多行或逗号分隔输入转换为去空白列表，用于标签及权限等编辑字段。 */
const split = (value: string) => value.split(/[\n,，]/).map(/** 规范化每项文本的首尾空白，后续再剔除空项。 */ s => s.trim()).filter(Boolean)
/** 解析编辑器中的 JSON 对象并拒绝数组或无效文本，保存前明确提示结构错误。 */
function object(value: string): Record<string, unknown> {
  const parsed = JSON.parse(value)
  if (!parsed || Array.isArray(parsed) || typeof parsed !== 'object') throw new Error('输入和输出结构说明必须是 JSON 对象')
  return parsed
}
/** 整理定义表单并携带预期版本保存，关联和启用规则由后端再次验证。 */
async function save() {
  if (!editorOpen.value || saving.value) return
  const epoch = editorEpoch
  saving.value = true; editorError.value = ''
  try {
    const f = form.value
    const body: Record<string, unknown> = { key: f.key, name: f.name, description: f.description, instructions: f.instructions, is_visible: f.is_visible, is_enabled: f.is_enabled }
    if (kind.value === 'agents') Object.assign(body, { executor_key: f.executor_key, executor_version: 1, icon: 'file-pen', subtitle: f.subtitle, category: f.category, tags: split(f.tags), abilities: f.abilities.split('\n').filter(/** 剔除仅含空白的列表项，避免保存没有业务内容的能力或示例。 */ s => s.trim()), examples: f.examples.split('\n').filter(/** 剔除仅含空白的列表项，避免保存没有业务内容的能力或示例。 */ s => s.trim()), skill_ids: f.skill_ids })
    else Object.assign(body, { stage: f.stage, input_schema: object(f.input_schema), output_schema: object(f.output_schema), tool_names: split(f.tool_names), required_permissions: split(f.required_permissions), runtime_config: f.runtime_config.trim() ? object(f.runtime_config) : null,
      discovery_config: f.discovery_config.trim() ? object(f.discovery_config) : null })
    if (!editing.value && kind.value === 'skills') body.uses_releases = true
    if (editing.value) {
      body.expected_version = editing.value.version
      // 原包可包含长规程；修改元数据时保留服务端原文，不重复经过编辑器长度限制。
      if (f.instructions === editing.value.instructions) delete body.instructions
    }
    await saveDefinition(kind.value, body, editing.value?.id)
    if (epoch !== editorEpoch) return
    editorOpen.value = false; toast.success('定义已保存'); await load()
  } catch (e) { if (epoch === editorEpoch) editorError.value = e instanceof SyntaxError ? 'JSON 格式不正确，请检查输入和输出结构说明' : (e as Error).message }
  finally { if (epoch === editorEpoch) saving.value = false }
}
/** 单独切换显示或启用状态，使用当前版本防止覆盖其他管理员修改。 */
async function toggle(row: ManagedDefinition, field: 'is_visible' | 'is_enabled', value: boolean) {
  if (rowBusy.value || !rows.value.includes(row)) return
  const epoch = categoryEpoch
  rowBusy.value = row.id
  try {
    const saved = await saveDefinition(kind.value, { expected_version: row.version, [field]: value }, row.id)
    if (epoch !== categoryEpoch) return
    rows.value = rows.value.map(/** 把管理员定义编辑记录适配为所需列表或选项，保留稳定标识及真实状态。 */ r => r.id === saved.id ? saved : r)
    toast.success(field === 'is_visible' ? value ? '已显示' : '已隐藏' : value ? '已启用' : '已停用')
  } catch (e) { if (epoch === categoryEpoch) { toast.error((e as Error).message); await load() } }
  finally { if (epoch === categoryEpoch) rowBusy.value = '' }
}
/** 搜索条件变化时回到第一页，避免旧页码导致误报无记录。 */
function search() { page.value = 1; void load() }
watch(kind, () => {
  categoryEpoch++; editorEpoch++; choiceEpoch++
  editorOpen.value = false; editing.value = null; editorError.value = ''
  releaseAgent.value = undefined
  releaseSkill.value = undefined
  choices.value = []; choicesLoading.value = false; skillMenuOpen.value = false
  saving.value = false; rowBusy.value = ''; page.value = 1; query.value = kind.value === 'skills' ? routeSearch() : ''
  void load()
}, { flush: 'sync' })
watch(/** 明确声明本监听器的响应式来源，只跟踪相关字段而非整个表单或路由对象。 */ () => route.query.tab, /** 将路由技能标签映射到实际管理分类，非法值回退到专家。 */ value => { kind.value = value === 'skills' ? 'skills' : 'agents' })
watch(routeSearch, value => { if (kind.value === 'skills' && query.value !== value) { query.value = value; search() } })
// 进入管理页时加载定义列表及可选执行器。
onMounted(() => { void load(); /* 保存服务端返回的执行器清单。 */ void api<{ items: { key: string; name: string; required_skills: string[] }[] }>('/agents/executors').then(data => { executors.value = data.items }).catch(e => { executorError.value = (e as Error).message }) })
</script>

<template>
  <section class="content-page definition-management">
    <div class="page-heading"><div><h2>智能体与 Skill 管理</h2><p>维护组织内的智能体、写作能力和显示范围。</p></div><div class="definition-heading-actions"><NButton v-if="kind === 'skills'" :loading="addingPreset" @click="addEvidenceReview">添加证据核对示例</NButton><NButton @click="packageTarget = undefined; importOpen = true"><Upload :size="16" />导入实现包</NButton><NButton type="primary" @click="edit()"><Plus :size="16" />新增{{ title }}</NButton></div></div>
    <nav class="definition-tabs" aria-label="定义管理分类"><button :class="{ active: kind === 'agents' }" @click="kind = 'agents'"><Bot :size="17" />智能体</button><button :class="{ active: kind === 'skills' }" @click="kind = 'skills'"><Wrench :size="17" />Skill</button></nav>
    <div v-if="kind === 'skills' && executionPolicy" class="definition-toolbar" aria-label="组织技能执行策略">
      <label>允许规划任务自动发现技能 <NSwitch :value="executionPolicy.policy.allow_skill_discovery" :disabled="policyBusy"
        aria-label="允许规划任务自动发现技能" @update:value="value => togglePolicy('allow_skill_discovery', value)" /></label>
      <label>启用隔离 CSV 计算 <NSwitch :value="executionPolicy.policy.allow_sandbox_compute" :disabled="policyBusy"
        aria-label="启用隔离 CSV 计算" @update:value="value => togglePolicy('allow_sandbox_compute', value)" /></label>
    </div>
    <div class="definition-toolbar"><NInput v-model:value="query" clearable placeholder="搜索名称或标识" :input-props="{ 'aria-label': '搜索定义' }" @keyup.enter="search"><template #prefix><Search :size="15" /></template></NInput><NButton @click="search">搜索</NButton><NButton aria-label="刷新定义列表" @click="load"><RefreshCw :size="15" /></NButton><span>隐藏保留记录与历史；停用会阻止后续运行。</span></div>
    <p v-if="error" class="inline-error" role="alert">{{ error }} <NButton text @click="load">重试</NButton></p>
    <NSpin :show="loading"><div class="definition-table-wrap"><table class="definition-table"><thead><tr><th>名称与标识</th><th>{{ kind === 'agents' ? '关联 Skill' : '阶段' }}</th><th>版本</th><th>启用状态</th><th>显示开关</th><th>更新时间</th><th>操作</th></tr></thead><tbody><tr v-for="row in rows" :key="row.id"><td><strong>{{ row.name }} <NTag v-if="row.is_builtin" size="small" :bordered="false">内置</NTag></strong><small>{{ row.key }}</small><p>{{ row.description }}</p></td><td><template v-if="kind === 'agents'"><span v-for="skill in row.skills" :key="skill.id" class="definition-skill-label">{{ skill.name }}</span><small v-if="!row.skills?.length">尚未关联</small><small v-if="row.is_enabled && !row.runnable" class="definition-warning">关联配置不可用</small></template><span v-else>{{ stageLabels[row.stage || 'custom'] }}</span></td><td><template v-if="kind === 'skills' && row.uses_releases">定义 v{{ row.version }}<small :class="{ 'definition-warning': !row.active_release_id }">{{ row.active_release_id ? '已有发布版本' : '待发布' }}</small></template><template v-else>v{{ row.version }}</template></td><td><NSwitch :value="row.is_enabled" :loading="rowBusy === row.id" :disabled="!!rowBusy" :aria-label="`启用${kind === 'agents' ? '智能体' : 'Skill'} ${row.name}`" @update:value="/** 持久切换目标定义的启用状态，后端继续检查管理员身份与预期版本。 */ value => toggle(row, 'is_enabled', value)"><template #checked>启用</template><template #unchecked>停用</template></NSwitch></td><td><NSwitch :value="row.is_visible" :loading="rowBusy === row.id" :disabled="!!rowBusy" :aria-label="`显示${kind === 'agents' ? '智能体' : 'Skill'} ${row.name}`" @update:value="/** 持久切换软显示状态，隐藏不等于停用或删除定义。 */ value => toggle(row, 'is_visible', value)"><template #checked>显示</template><template #unchecked>隐藏</template></NSwitch></td><td><time>{{ formatTime(row.updated_at) }}</time></td><td><NButton size="small" :aria-label="`编辑 ${row.name}`" @click="edit(row)">编辑</NButton><NButton v-if="kind === 'agents' && row.executor_key === 'workbuddy'" size="small" :aria-label="`版本 ${row.name}`" @click="releaseAgent = row">版本</NButton><NButton v-if="kind === 'skills' && row.controlled_search_available && !row.runtime_config" size="small" :disabled="!!rowBusy" @click="adaptSearch(row)">接入受控搜索</NButton><NButton v-if="kind === 'skills'" size="small" :aria-label="`版本 ${row.name}`" @click="releaseSkill = row">版本</NButton><NButton v-if="row.package_id && ((kind === 'agents' && row.published_release_id && canImportUpdates) || (kind === 'skills' && row.uses_releases && auth.can('skills:manage')))" size="small" @click="packageTarget = row; importOpen = true">导入修订</NButton><RouterLink v-if="kind === 'agents' && row.executor_key === 'workbuddy' && auth.can('evaluations:read') && auth.can('evaluations:run')" :to="{ path: '/admin/evaluations', query: { agent: row.id } }" style="margin-left:8px"><NButton size="small" :aria-label="`试测 ${row.name}`">试测</NButton></RouterLink></td></tr></tbody></table><div v-if="!loading && !error && !rows.length" class="definition-empty">{{ query ? '没有找到匹配的定义。' : `暂无${title}，可点击右上角新增。` }}</div></div></NSpin>
    <div v-if="!loading && !error" class="definition-pagination"><span>共 {{ total }} 条</span><NPagination v-if="total > 20" v-model:page="page" :item-count="total" :page-size="20" @update:page="load" /></div>
    <SkillReleaseModal v-if="releaseSkill" :key="releaseSkill.id" :skill="releaseSkill" @close="releaseSkill = undefined" @changed="load" />
    <ExpertReleaseModal v-if="releaseAgent" :key="releaseAgent.id" :agent="releaseAgent" @close="releaseAgent = undefined" @changed="load" />
    <WorkBuddyImportModal v-model:show="importOpen" :target="importTarget" @imported="/* 导入成功后区分已有包复用与新增定义，并刷新第一页。 */ value => { toast.success(value.reused ? '此包已存在，已返回已有定义' : value.target_agent_id ? '已保存专家草稿，请从版本页发布' : value.package.kind === 'skill' ? '已保存技能草稿，请从版本页发布' : '实现包已导入，定义已保存'); page = 1; load() }" />
    <NModal v-model:show="editorOpen" preset="card" :title="`${editing ? '编辑' : '新增'}${title}`" class="definition-editor" :style="{ width: '760px', maxWidth: 'calc(100vw - 28px)' }" :mask-closable="!saving" :close-on-esc="!saving" :closable="!saving">
      <p v-if="editorError" role="alert" class="inline-error">{{ editorError }}</p>
      <p v-if="kind === 'agents' && executorError" role="alert" class="inline-error">{{ executorError }}</p>
      <NForm label-placement="top" @submit.prevent="save"><div class="definition-field-pair"><NFormItem label="名称" required><NInput v-model:value="form.name" :maxlength="64" :input-props="{ 'aria-label': '定义名称' }" /></NFormItem><NFormItem label="唯一标识" required><NInput v-model:value="form.key" :disabled="!!editing" placeholder="例如 project-summary" :maxlength="64" :input-props="{ 'aria-label': '定义标识' }" /></NFormItem></div><NFormItem label="说明"><NInput v-model:value="form.description" type="textarea" :maxlength="2000" :autosize="{ minRows: 2, maxRows: 4 }" :input-props="{ 'aria-label': '定义说明' }" /></NFormItem><NFormItem label="指令"><NInput v-model:value="form.instructions" type="textarea" :readonly="longInstructions" :maxlength="longInstructions ? undefined : 12000" :autosize="{ minRows: 4, maxRows: 9 }" :input-props="{ 'aria-label': '定义指令' }" /></NFormItem><p v-if="longInstructions" class="definition-editor-hint">已保留完整原文（{{ form.instructions.length }} 字符）。超过 12000 字符的源规程在此只读；可修改名称等信息。需修订正文时，请使用新命名空间重新导入修订包。</p>
      <template v-if="kind === 'agents'"><NFormItem label="执行流程"><NSelect v-model:value="form.executor_key" :disabled="editing?.is_builtin" :options="executors.map(/* 将执行器名称和键转换为下拉选项。 */ item => ({ value: item.key, label: item.name }))" :input-props="{ 'aria-label': '专家执行流程' }" /></NFormItem><NFormItem label="关联 Skill"><NSelect v-model:value="form.skill_ids" v-model:show="skillMenuOpen" role="combobox" aria-label="关联 Skill" aria-haspopup="listbox" :aria-expanded="skillMenuOpen" tabindex="0" @keydown.enter.self.prevent="skillMenuOpen = true" :options="skillOptions" multiple filterable remote :loading="choicesLoading" :input-props="{ role: 'combobox', 'aria-label': '搜索关联 Skill' }" placeholder="选择该流程需要的 Skill" @search="searchSkills" /></NFormItem><p class="definition-editor-hint">{{ executorHint }}内置专家保留固定流程，自定义专家可选择已注册流程。</p><details class="definition-extra"><summary>卡片和详情展示</summary><NFormItem label="简短介绍"><NInput v-model:value="form.subtitle" :maxlength="200" /></NFormItem><div class="definition-field-pair"><NFormItem label="分类"><NInput v-model:value="form.category" :maxlength="64" /></NFormItem><NFormItem label="标签（逗号分隔）"><NInput v-model:value="form.tags" /></NFormItem></div><NFormItem label="能力说明（每行一项）"><NInput v-model:value="form.abilities" type="textarea" /></NFormItem><NFormItem label="示例问题（每行一项）"><NInput v-model:value="form.examples" type="textarea" /></NFormItem></details></template>
      <template v-else><NFormItem label="使用阶段"><NSelect v-model:value="form.stage" :disabled="editing?.is_builtin" :options="Object.entries(stageLabels).map(/** 把稳定阶段值和展示名称转换为选择项，保存时仍提交稳定值。 */ ([value, label]) => ({ value, label }))" :input-props="{ role: 'combobox', 'aria-label': 'Skill阶段' }" /></NFormItem><details class="definition-extra"><summary>输入输出与能力声明</summary><NFormItem label="自动发现与依赖（JSON 对象）"><NInput v-model:value="form.discovery_config" type="textarea" :autosize="{ minRows: 2, maxRows: 8 }" placeholder='{"mode":"suggested","terms":["载荷核对"],"dependencies":[]}' /></NFormItem><NFormItem label="发布运行配置（JSON 对象）"><NInput v-model:value="form.runtime_config" type="textarea" :autosize="{ minRows: 3, maxRows: 9 }" :input-props="{ 'aria-label': '发布运行配置' }" /></NFormItem><NFormItem label="输入结构说明（JSON 对象）"><NInput v-model:value="form.input_schema" type="textarea" :autosize="{ minRows: 3, maxRows: 9 }" :input-props="{ 'aria-label': '输入结构JSON' }" /></NFormItem><NFormItem label="输出结构说明（JSON 对象）"><NInput v-model:value="form.output_schema" type="textarea" :autosize="{ minRows: 3, maxRows: 9 }" /></NFormItem><NFormItem label="所需权限（逗号分隔）"><NInput v-model:value="form.required_permissions" /></NFormItem><NFormItem label="工具声明（逗号分隔）"><NInput v-model:value="form.tool_names" :disabled="editing?.is_builtin" /></NFormItem><p class="definition-editor-hint">留空时发布文本技能。工具型技能在此声明工具和交付契约，发布时校验。</p></details></template>
      <div class="definition-editor-switches"><label>启用 <NSwitch v-model:value="form.is_enabled" aria-label="编辑启用状态" /></label><label>显示 <NSwitch v-model:value="form.is_visible" aria-label="编辑显示状态" /></label></div><div class="modal-actions"><NButton :disabled="saving" @click="editorOpen = false">取消</NButton><NButton type="primary" :loading="saving" :disabled="!form.name.trim() || !form.key.trim()" @click="save">保存定义</NButton></div></NForm>
    </NModal>
  </section>
</template>

<style scoped>
.definition-heading-actions{display:flex;flex-wrap:wrap;gap:10px;justify-content:flex-end}
@media(max-width:600px){.definition-heading-actions{justify-content:flex-start}.definition-management .page-heading{align-items:flex-start;flex-direction:column}}
</style>

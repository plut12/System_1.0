<!-- 管理个人记忆、提取偏好和模型设置，支持编辑、遗忘及重建索引。 -->
<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { Brain, Plus, Pencil, Trash2, RefreshCw, ExternalLink, Check, Database } from 'lucide-vue-next'
import { NButton, NCheckbox, NDatePicker, NForm, NFormItem, NInput, NModal, NPagination, NSelect, NSwitch, NSpin, useDialog, useMessage } from 'naive-ui'
import { api, formatTime, type Page } from '../api/client'
import { useAuth } from '../stores/auth'
import { useMemoryDraft } from '../stores/memory'

interface Item { id: string; content: string; category: string; memory_key: string | null; entity_key: string | null; status: string; content_version: number; expires_at: string | null; source_kind: string; updated_at: string; sources: { conversation_id: string; message_id: string; title: string }[] }
interface Prefs { read_enabled: boolean; collect_enabled: boolean; summary_configured: boolean; embedding_configured: boolean; worker_online?: boolean }
interface Settings { summary_model_id: string | null; embedding_model_id: string | null; allow_shared: boolean; models: { id: string; name: string; model_type: string }[] }
const auth = useAuth(), toast = useMessage(), dialog = useDialog(), drafts = useMemoryDraft()
const loading = ref(false), saving = ref(false), error = ref(''), items = ref<Item[]>([]), total = ref(0), page = ref(1), status = ref('active')
const prefs = ref<Prefs>({ read_enabled: false, collect_enabled: false, summary_configured: false, embedding_configured: false })
const settings = ref<Settings | null>(null), settingsOpen = ref(false), editOpen = ref(false), editing = ref<Item | null>(null), expires = ref<number | null>(null)
/** empty: 建立独立记忆编辑草稿，不共享上一次表单对象或消息来源。 */
const empty = () => ({ content: '', category: 'fact', memory_key: null as string | null, entity_key: null as string | null, message_id: null as string | null })
const form = ref(empty())
const contentInput = ref<InstanceType<typeof NInput> | null>(null)
const contentChecked = ref(false)
const contentError = computed(() => contentChecked.value && !form.value.content.trim())
const categories = [{ label: '个人偏好', value: 'preference' }, { label: '明确事实', value: 'fact' }, { label: '约束', value: 'constraint' }, { label: '确认决定', value: 'decision' }]
const labels = Object.fromEntries(categories.map(/** 建立类别稳定值与名称的映射，显示文案不改变持久化类别。 */ item => [item.value, item.label]))
/** options: 按用途过滤记忆处理模型，只有匹配用途的配置才可用于摘要或嵌入。 */
const options = (type: string) => settings.value?.models.filter(/** 只保留指定用途的模型，不能将嵌入或重排配置当作普通对话模型。 */ m => m.model_type === type).map(/** 把个人记忆管理记录适配为所需列表或选项，保留稳定标识及真实状态。 */ m => ({ label: m.name, value: m.id })) || []
/** summaryOptions: 只列出可用于摘要和候选提取的对话模型。 */
/** embeddingOptions: 只列出可用于个人记忆索引的嵌入模型。 */
const summaryOptions = computed(() => options('chat')), embeddingOptions = computed(() => options('embedding'))
/** 读取个人偏好、条目和处理状态，保持待确认与有效记忆的区分。 */
async function load() {
  loading.value = true; error.value = ''
  try {
    const [data, pref] = await Promise.all([api<Page<Item>>(`/memories?status=${status.value}&page=${page.value}`), api<Prefs>('/memory/preferences')])
    items.value = data.items; total.value = data.total; prefs.value = pref
  } catch (e) { error.value = (e as Error).message }
  finally { loading.value = false }
}
/** 持久保存读取或候选收集开关，采用接口返回值而非仅更改本地开关。 */
async function setPreference(key: 'read_enabled' | 'collect_enabled', value: boolean) {
  saving.value = true
  try { await api('/memory/preferences', { method: 'PATCH', body: JSON.stringify({ ...prefs.value, [key]: value }) }); prefs.value[key] = value }
  catch (e) { toast.error((e as Error).message) }
  finally { saving.value = false }
}
/** 打开新增或编辑记忆表单，并保留服务端内容版本供保存冲突检测。 */
function edit(item: Item | null) {
  contentChecked.value = false
  editing.value = item; form.value = item ? { content: item.content, category: item.category, memory_key: item.memory_key, entity_key: item.entity_key, message_id: null } : empty()
  expires.value = item?.expires_at ? Date.parse(item.expires_at) : null
  editOpen.value = true
}
/** 提交记忆内容、类别和来源，编辑时校验版本，成功后刷新实际条目。 */
async function save() {
  if (saving.value) return
  contentChecked.value = true
  if (contentError.value) {
    contentInput.value?.focus()
    return
  }
  saving.value = true
  try {
    await api(`/memories${editing.value ? '/' + editing.value.id : ''}`, { method: editing.value ? 'PATCH' : 'POST', body: JSON.stringify({ ...form.value,
      memory_key: form.value.memory_key?.trim() || null, entity_key: form.value.entity_key?.trim() || null, confirmed: true,
      expires_at: expires.value ? new Date(expires.value).toISOString() : null, ...(editing.value ? { expected_version: editing.value.content_version } : {}) }) })
    editOpen.value = false; toast.success(prefs.value.read_enabled ? '记忆已确认保存' : '记忆已保存，开启长期记忆后用于后续对话'); await load()
  } catch (e) { toast.error((e as Error).message) }
  finally { saving.value = false }
}
/** 打开单条忘记确认，实际正文擦除和向量清理由后端处理。 */
function forget(item: Item) {
  dialog.warning({ title: '忘记这条记忆？', content: '后续请求将不再使用这条记忆。原始聊天记录仍保留。', positiveText: '忘记', negativeText: '取消', onPositiveClick: /** 确认后忘记该条记忆并刷新列表，不能只在前端隐藏条目。 */ async () => {
    try { await api(`/memories/${item.id}?version=${item.content_version}`, { method: 'DELETE' }); await load() }
    catch (e) { toast.error((e as Error).message); return false }
  } })
}
/** 请求用户确认清空个人记忆，清空代次和后台任务隔离由服务端负责。 */
function clearAll() {
  dialog.warning({ title: '清空个人长期记忆？', content: '清空已保存条目和待确认候选，旧后台任务不会恢复这些内容。原始聊天记录仍保留。', positiveText: '清空记忆', negativeText: '取消', onPositiveClick: /** 确认后清空本人记忆并重载偏好和任务状态，不删除其他成员数据。 */ async () => {
    try { await api('/memories/clear', { method: 'POST' }); page.value = 1; await load() }
    catch (e) { toast.error((e as Error).message); return false }
  } })
}
/** 按当前嵌入路由请求后台重建，界面不把任务已排队当成全部完成。 */
async function reindex() {
  saving.value = true
  try { const data = await api('/memories/reindex', { method: 'POST' }); toast.success(`已提交 ${data.count} 条记忆的索引任务`) }
  catch (e) { toast.error((e as Error).message) }
  finally { saving.value = false }
}
/** 打开组织记忆处理设置并读取可管理的模型路由，权限不足不开放编辑。 */
async function openSettings() {
  try { settings.value = await api<Settings>('/memory/settings'); settingsOpen.value = true }
  catch (e) { toast.error((e as Error).message) }
}
/** 保存摘要与嵌入模型及共享限制，后台会再次校验用途和权限。 */
async function saveSettings() {
  saving.value = true
  try { await api('/memory/settings', { method: 'PATCH', body: JSON.stringify(settings.value) }); settingsOpen.value = false; await load(); toast.success('记忆处理模型已保存，已有条目可点击重建索引') }
  catch (e) { toast.error((e as Error).message) }
  finally { saving.value = false }
}
onMounted(/** 加载个人记忆后恢复来自消息的待确认草稿，保存仍需用户明确提交。 */ async () => {
  await load()
  if (drafts.draft) { edit(null); form.value.content = drafts.draft.content.slice(0, 2000); form.value.message_id = drafts.draft.message_id; drafts.clear() }
})
</script>
<template>
  <section class="content-page memory-page">
    <div class="page-heading"><div><h1>个人记忆</h1><p>保留你确认的信息，让下一次对话更了解你的工作。</p></div><NButton type="primary" @click="edit(null)"><template #icon><Plus :size="17" /></template>添加记忆</NButton></div>
    <section class="memory-preferences" aria-label="记忆开关"><div><Brain :size="23" /><span><strong>跨会话长期记忆</strong><small>仅用于当前组织内你自己的对话，可以随时关闭或删除。</small></span><NSwitch :value="prefs.read_enabled" :disabled="saving || loading" aria-label="使用长期记忆" @update:value="/** 保存个人长期读取开关，后端以实际偏好控制后续召回。 */ value => setPreference('read_enabled', value)" /></div><div><span><strong>自动提出记忆候选</strong><small>后台提取用户明确表述，待你确认后才生效。需要配置摘要模型。</small></span><NSwitch :value="prefs.collect_enabled" :disabled="saving || loading" aria-label="自动提出记忆候选" @update:value="/** 保存候选收集开关，不把浏览器开关直接当作后台提取授权。 */ value => setPreference('collect_enabled', value)" /></div></section>
    
    <div class="memory-toolbar"><div class="segmented-tabs" role="group" aria-label="记忆状态"><button :class="{ selected: status === 'active' }" @click="status = 'active'; page = 1; load()">已确认</button><button :class="{ selected: status === 'pending' }" @click="status = 'pending'; page = 1; load()">待确认</button></div><div class="row-actions"><NButton size="small" @click="load"><template #icon><RefreshCw :size="14" /></template>刷新</NButton><NButton size="small" type="error" secondary @click="clearAll">清空</NButton></div></div>
    <details class="memory-advanced"><summary>高级设置与维护</summary><p class="memory-capabilities">{{ prefs.summary_configured ? '会话摘要模型已配置' : '会话摘要模型尚未配置，当前保留近期原文' }} · {{ prefs.embedding_configured ? '语义检索模型已配置' : '语义模型尚未配置，当前使用偏好与实体标签匹配' }} · {{ prefs.worker_online ? '后台处理服务在线' : '后台处理服务未运行' }}</p><div class="row-actions"><NButton v-if="auth.can('models:manage')" size="small" @click="openSettings">处理模型</NButton><NButton size="small" :disabled="saving" @click="reindex"><template #icon><Database :size="14" /></template>重建索引</NButton></div><p>处理模型和索引影响记忆检索；正常添加、编辑记忆无需调整。</p></details>
    <p v-if="error" class="inline-error">{{ error }} <NButton text @click="load">重试</NButton></p>
    <NSpin :show="loading"><div v-if="items.length" class="memory-grid"><article v-for="item in items" :key="item.id" class="memory-card"><div class="memory-card-heading"><span>{{ labels[item.category] }}</span><small>{{ item.status === 'pending' ? '待你确认' : item.expires_at && Date.parse(item.expires_at) <= Date.now() ? '已过期' : '已确认' }}</small></div><p>{{ item.content }}</p><div v-if="item.entity_key" class="memory-entity">关联：{{ item.entity_key }}</div><div class="memory-sources"><RouterLink v-for="source in item.sources" :key="source.message_id" :to="`/chat/${source.conversation_id}`"><ExternalLink :size="12" />{{ source.title }}</RouterLink><span v-if="!item.sources.length">手动添加</span></div><footer><time>{{ formatTime(item.updated_at) }}</time><button type="button" :aria-label="`${item.status === 'pending' ? '确认' : '编辑'}记忆 ${item.content.slice(0, 20)}`" @click="edit(item)"><Check v-if="item.status === 'pending'" :size="14" /><Pencil v-else :size="14" />{{ item.status === 'pending' ? '确认' : '编辑' }}</button><button type="button" class="memory-forget" :aria-label="`忘记记忆 ${item.content.slice(0, 20)}`" @click="forget(item)"><Trash2 :size="14" />{{ item.status === 'pending' ? '忽略' : '忘记' }}</button></footer></article></div><div v-else class="empty-state"><Brain :size="35" /><h3>{{ status === 'pending' ? '暂时没有待确认的记忆' : '从一条明确的信息开始' }}</h3><p>{{ status === 'pending' ? '开启候选提取后，新的完整对话可在后台产生候选。' : '添加偏好、事实或约束；也可以在自己的消息旁点击“记住”。' }}</p></div></NSpin>
    <div v-if="total > 20" class="memory-pagination"><NPagination v-model:page="page" :item-count="total" :page-size="20" @update:page="load" /></div>
    <NModal v-model:show="editOpen" preset="card" class="form-modal memory-editor" :style="{ width: '600px' }" :title="editing?.status === 'pending' ? '确认候选记忆' : editing ? '编辑记忆' : '添加记忆'" :mask-closable="!saving"><NForm @submit.prevent="save">
      <NFormItem label="记忆内容" :label-props="{ for: 'memory-content' }" required :validation-status="contentError ? 'error' : undefined">
        <NInput ref="contentInput" v-model:value="form.content" type="textarea" :rows="4" :maxlength="2000" show-count
          :input-props="{ id: 'memory-content', 'aria-label': '记忆内容', 'aria-required': true, 'aria-invalid': contentError, 'aria-describedby': contentError ? 'memory-content-error' : undefined }" />
        <template v-if="contentError" #feedback><span id="memory-content-error" role="alert">请输入记忆内容，不能仅为空格</span></template>
      </NFormItem>
      <NFormItem label="类型"><NSelect v-model:value="form.category" :options="categories" filterable :input-props="{ role: 'combobox', 'aria-label': '记忆类型' }" /></NFormItem><details class="memory-advanced"><summary>高级关联（可选）</summary><p>仅在需要替换同类偏好或限定项目范围时填写。</p><NFormItem label="偏好标识（可选）"><NInput v-model:value="form.memory_key" :maxlength="64" placeholder="例如：回答语言；相同标识只保留一个生效值" :input-props="{ 'aria-label': '偏好标识' }" /></NFormItem><NFormItem label="实体标签（可选）"><NInput v-model:value="form.entity_key" :maxlength="128" placeholder="如 海工甲项目；限制事实使用范围" :input-props="{ 'aria-label': '实体标签' }" /></NFormItem></details><NFormItem label="有效期（留空长期保留）"><NDatePicker v-model:value="expires" type="datetime" clearable aria-label="记忆有效期" /></NFormItem><p class="memory-form-note">确认后才会作为个人记忆使用。请勿保存密码或密钥。</p><div class="modal-actions"><NButton :disabled="saving" @click="editOpen = false">取消</NButton><NButton type="primary" attr-type="submit" :loading="saving">确认保存</NButton></div></NForm></NModal>
    <NModal v-model:show="settingsOpen" preset="card" title="记忆处理模型" class="form-modal memory-editor" :style="{ width: '580px' }"><NForm v-if="settings" @submit.prevent="saveSettings"><NFormItem label="摘要与候选提取模型"><NSelect v-model:value="settings.summary_model_id" :options="summaryOptions" clearable filterable :input-props="{ role: 'combobox', 'aria-label': '摘要模型' }" placeholder="选择独立的轻量对话模型" /></NFormItem><NFormItem label="语义检索嵌入模型"><NSelect v-model:value="settings.embedding_model_id" :options="embeddingOptions" clearable filterable :input-props="{ role: 'combobox', 'aria-label': '记忆嵌入模型' }" /></NFormItem><NCheckbox v-model:checked="settings.allow_shared">允许摘要与默认问答共用模型服务</NCheckbox><p class="memory-form-note">共享服务的后台摘要仍会占用推理资源。优先选择独立服务；未配置时不自动调用模型。修改配置后，可为已有个人条目重建索引。</p><div class="modal-actions"><NButton @click="settingsOpen = false">取消</NButton><NButton type="primary" attr-type="submit" :loading="saving">保存处理模型</NButton></div></NForm></NModal>
  </section>
</template>

<style scoped>
.memory-advanced{border:1px solid var(--border-soft);border-radius:10px;padding:12px 16px;margin:16px 0}.memory-advanced summary{cursor:pointer;font-size:14px;color:var(--text-secondary);line-height:1.8}.memory-advanced p{font-size:12px;color:var(--text-muted);line-height:1.8;margin:12px 0}.memory-advanced[open] summary{margin-bottom:12px}
</style>

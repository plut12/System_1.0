<!-- 管理角色及其权限集合，预览授权差异并根据当前修订版本提交变更。 -->
<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { NButton, NCheckbox, NForm, NFormItem, NInput, NModal, NSpin, NTag, NSwitch, useDialog, useMessage } from 'naive-ui'
import { Plus, ShieldCheck, LockKeyhole, Pencil, Trash2 } from 'lucide-vue-next'
import { api, authorizedFetch, ApiError } from '../api/client'
import { readRoles, type ManagedRole, type PermissionInfo, type AuthorizationPreview as Preview } from '../api/authorization'
import AuthorizationPreview from '../components/AuthorizationPreview.vue'
import { useAuth } from '../stores/auth'

const auth = useAuth(), toast = useMessage(), dialog = useDialog()
const roles = ref<ManagedRole[]>([]), permissions = ref<PermissionInfo[]>([])
const loading = ref(false), open = ref(false), error = ref(''), formError = ref(''), conflict = ref(false)
const pending = ref<'preview' | 'save' | null>(null)
const saving = computed(() => pending.value === 'save')
const selected = ref<ManagedRole | null>(null), preview = ref<Preview | null>(null)
const codeInput = ref<InstanceType<typeof NInput>>(), duplicateCode = ref(false)
const form = ref({ code: '', name: '', permissions: [] as string[] }), keyword = ref(''), onlySelected = ref(false)
// 当前角色不可编辑时将表单切为只读。
const readonly = computed(() => !!selected.value && !selected.value.can_edit)
// 结合已选过滤开关和关键词筛选权限。
const visible = computed(() => permissions.value.filter(p => (!onlySelected.value || form.value.permissions.includes(p.code))
  && (!keyword.value || (p.code + p.name + p.module).toLowerCase().includes(keyword.value.toLowerCase()))))
// 从可见权限中提取去重后的模块列表。
const groups = computed(() => [...new Set(visible.value.map(p => p.module))])
let alive = true, sequence = 0, detailSequence = 0
// 离开角色页后废弃列表与详情请求。
onUnmounted(() => { alive = false; sequence++; detailSequence++ })
// 表单变化后清除旧的变更预览。
watch(form, () => { preview.value = null }, { deep: true })
watch(() => form.value.code, () => { duplicateCode.value = false })
// 加载角色和权限字典，并根据当前用户的授权范围构建可编辑项。
async function load() {
  const epoch = ++sequence
  loading.value = true; error.value = ''
  try {
    const [r, p] = await Promise.all([readRoles(), api<{ items: PermissionInfo[] }>('/admin/permissions')])
    if (alive && epoch === sequence) { roles.value = r.items; permissions.value = p.items }
  } catch (e) { if (alive && epoch === sequence) error.value = (e as Error).message }
  finally { if (alive && epoch === sequence) loading.value = false }
}
// 打开角色编辑器，复制权限集合为本地草稿，保留服务端修订号供保存时检查。
function show(role?: ManagedRole) {
  if (saving.value) return
  duplicateCode.value = false
  detailSequence++; pending.value = null; selected.value = role || null
  form.value = role ? { code: role.code, name: role.name, permissions: [...role.permissions] } : { code: '', name: '', permissions: [] }
  keyword.value = ''; onlySelected.value = !!role?.is_builtin; preview.value = null; formError.value = ''; conflict.value = false; open.value = true
}
function currentEditor(epoch: number) { return alive && open.value && epoch === detailSequence }
// 从表单构造创建或更新请求，编辑已有角色时附带预期版本。
function body() { return { ...form.value, ...(selected.value ? { expected_revision: selected.value.revision } : {}) } }
// 将接口错误转换为表单提示，对版本冲突保留可重新加载的编辑状态。
function failure(e: unknown) {
  const code = e instanceof ApiError ? e.code : ''
  conflict.value = !!selected.value && code === 'ROLE_VERSION_CONFLICT'
  duplicateCode.value = !selected.value && code === 'ROLE_EXISTS'
  if (duplicateCode.value || conflict.value) preview.value = null
  formError.value = duplicateCode.value ? '' : (e as Error).message
  if (duplicateCode.value) void nextTick(() => codeInput.value?.focus())
}
// 提交前校验角色名称、编码和权限选择，避免发送明显无效的配置。
function validate() {
  if (!form.value.name.trim() || !/^[a-z][a-z0-9_-]{2,63}$/.test(form.value.code)) throw new Error('请填写名称及至少 3 位的小写角色编码')
}
// 先校验草稿并请求授权差异预览，交给管理员确认变更影响。
async function prepare() {
  if (!open.value || readonly.value || pending.value || duplicateCode.value || conflict.value) return
  const epoch = detailSequence
  pending.value = 'preview'; formError.value = ''
  try {
    validate()
    const stamp = JSON.stringify(body())
    const result = selected.value
      ? await api<Preview>(`/admin/roles/${selected.value.id}/preview`, { method: 'POST', body: stamp })
      : { added_permissions: [...form.value.permissions].sort(), removed_permissions: [] }
    if (currentEditor(epoch) && stamp === JSON.stringify(body())) preview.value = result
  } catch (e) { if (currentEditor(epoch)) failure(e) } finally { if (currentEditor(epoch)) pending.value = null }
}
// 按已确认的表单提交创建或更新，成功后刷新角色列表与当前身份。
async function commit() {
  if (!open.value || !preview.value || readonly.value || pending.value) return
  const epoch = detailSequence
  pending.value = 'save'; formError.value = ''; conflict.value = false
  try {
    validate()
    await api(`/admin/roles${selected.value ? '/' + selected.value.id : ''}`, { method: selected.value ? 'PATCH' : 'POST', body: JSON.stringify(body()) })
  } catch (e) {
    if (currentEditor(epoch)) failure(e)
    return
  } finally { if (currentEditor(epoch)) pending.value = null }
  if (currentEditor(epoch)) { open.value = false; toast.success('角色权限已保存') }
  auth.notifyAuthorizationChange()
  try { await auth.refreshUser() }
  catch (e) { if (alive) toast.warning('角色已保存，当前权限刷新失败：' + (e as Error).message) }
  if (alive && auth.can('roles:manage')) await load()
}
// 重新获取服务端角色版本并恢复编辑表单，供处理并发修改。
async function reloadDraft() {
  const id = selected.value?.id, epoch = detailSequence
  await load()
  // 按标识查找服务器最新返回的角色。
  const latest = roles.value.find(r => r.id === id)
  if (currentEditor(epoch) && !error.value && latest) show(latest)
}
// 在可授予范围内切换单个权限，维护本地权限集合。
function toggle(code: string, checked: boolean) {
  // 在角色草稿中移除取消的权限。
  form.value.permissions = checked ? [...new Set([...form.value.permissions, code])] : form.value.permissions.filter(p => p !== code)
}
// 筛选指定权限组中当前管理员可授予的编码。
function grantable(group: string) { /* 仅选中当前模块内管理员有权授予的条目。 */ return visible.value.filter(p => p.module === group && p.can_grant).map(p => p.code) }
// 统计指定分组内已选权限，用于全选及部分选中状态。
function groupCount(group: string) { /* 找出草稿中已经勾选的权限。 */ return grantable(group).filter(code => form.value.permissions.includes(code)).length }
// 按当前可授予范围整组添加或移除权限，避免勾选越权项。
function toggleGroup(group: string) {
  const codes = grantable(group)
  // 判断该组可授权限是否已全部勾选。
  const all = codes.length > 0 && codes.every(code => form.value.permissions.includes(code))
  // 保留本次取消组以外的权限。
  form.value.permissions = all ? form.value.permissions.filter(code => !codes.includes(code)) : [...new Set([...form.value.permissions, ...codes])]
}
// 应用文档或模型管理权限模板前，先检查模板中的权限均可授予。
function template(kind: 'documents' | 'models') {
  const codes = kind === 'documents' ? ['chat:use', 'files:read', 'files:write', 'rag:read', 'rag:write'] : ['models:manage']
  // 检查相关权限均可由当前管理员授予。
  if (!codes.every(code => permissions.value.some(p => p.code === code && p.can_grant))) { toast.warning('模板包含超出您的可授予范围的权限'); return }
  form.value = { code: kind === 'documents' ? 'document_manager' : 'model_manager', name: kind === 'documents' ? '项目资料员' : '模型配置员', permissions: codes }
}
// 明确提示删除影响，经用户确认后携带修订号删除未分配角色。
function remove(role: ManagedRole) {
  const confirmation = dialog.warning({
    title: '删除未分配角色', content: '将删除“' + role.name + '”（' + role.code + '）。此角色当前未分配给成员。保存时会再次检查版本与分配情况。',
    positiveText: '删除角色', negativeText: '取消',
    // 确认删除时带上角色修订号，避免旧页面删除已被修改的角色。
    onPositiveClick: async () => {
      confirmation.loading = true
      try {
        await authorizedFetch(`/admin/roles/${role.id}?expected_revision=${role.revision}`, { method: 'DELETE' })
        if (alive) await load()
        toast.success('角色已删除')
      } catch (e) { toast.error((e as Error).message); return false } finally { confirmation.loading = false }
    },
  })
}
onMounted(load)
</script>
<template>
  <section class="content-page">
    <div class="page-heading"><div><h2>角色权限</h2><p>按职责组合权限，清楚看到分配范围与变更影响。</p></div><NButton type="primary" @click="show()"><template #icon><Plus :size="17" /></template>新建角色</NButton></div>
    <div class="notice-strip"><ShieldCheck :size="17" /><span>只能授予自己拥有的权限。角色不扩大私人会话、记忆或文件的归属范围。</span></div>
    <p v-if="error" class="inline-error" role="alert">{{ error }} <NButton text @click="load">重试</NButton></p>
    <NSpin :show="loading"><div class="role-grid">
      <article v-for="role in roles" :key="role.id" class="role-card">
        <div class="role-card-heading"><span class="role-icon"><ShieldCheck :size="23" /></span><NTag v-if="role.is_builtin" size="small" :bordered="false">内置角色</NTag><NButton text @click="show(role)"><template #icon><Pencil :size="15" /></template>{{ role.can_edit ? '编辑' : '查看' }}</NButton></div>
        <h2>{{ role.name }}</h2><span class="role-code">{{ role.code }}</span><p class="role-permission-count">{{ role.permissions.length }} 项权限 · {{ role.member_count }} 位成员 · v{{ role.revision }}</p>
        <ul class="permission-list"><li v-for="p in permissions.filter(/* 按角色权限清单标记已含的操作。 */ p => role.permissions.includes(p.code)).slice(0, 6)" :key="p.code"><span class="permission-check">✓</span>{{ p.name }}</li><li v-if="role.permissions.length > 6" class="muted">另有 {{ role.permissions.length - 6 }} 项，查看详情</li><li v-if="!role.permissions.length">尚未分配权限</li></ul>
        <span v-if="role.is_builtin" class="role-protected"><LockKeyhole :size="13" /> 内置权限受保护</span>
        <div v-else class="authorization-role-footer"><span class="muted">{{ role.reasons.edit }}</span><NButton text type="error" :disabled="!role.can_delete" :title="role.reasons.delete" @click="remove(role)"><template #icon><Trash2 :size="14" /></template>删除</NButton></div>
      </article>
    </div></NSpin>
    <NModal v-model:show="open" preset="card" :closable="!saving" :close-on-esc="!saving" :mask-closable="!saving" :title="selected ? (readonly ? '角色详情' : '编辑角色') : '新建角色'" class="authorization-modal" :style="{ width: 'min(760px, calc(100vw - 24px))' }">
      <p v-if="readonly" class="authorization-warning">{{ selected?.reasons.edit }}</p>
      <div v-if="!selected" class="authorization-templates"><span class="muted">从职责模板填写</span><NButton size="small" :disabled="!!pending" @click="template('documents')">项目资料员</NButton><NButton size="small" :disabled="!!pending" @click="template('models')">模型配置员</NButton></div>
      <NForm :disabled="readonly || !!pending" @submit.prevent="prepare"><NFormItem label="角色名称"><NInput v-model:value="form.name" :maxlength="64" placeholder="例如：项目资料员" /></NFormItem>
        <NFormItem label="角色编码" :validation-status="duplicateCode ? 'error' : undefined">
          <NInput ref="codeInput" v-model:value="form.code" :disabled="!!selected || !!pending" :maxlength="64" placeholder="document_manager，创建后不可修改" :input-props="{ 'aria-invalid': duplicateCode, 'aria-describedby': duplicateCode ? 'role-code-error' : undefined }" />
          <template v-if="duplicateCode" #feedback><span id="role-code-error" role="alert">角色编码已存在，请更换</span></template>
        </NFormItem>
      </NForm>
      <div class="authorization-permission-tools"><NInput v-model:value="keyword" :input-props="{ 'aria-label': '搜索权限' }" placeholder="搜索权限名称或代码" clearable /><label><NSwitch v-model:value="onlySelected" size="small" /> 仅看已选（{{ form.permissions.length }}）</label></div>
      <div class="authorization-permissions">
        <section v-for="group in groups" :key="group" class="authorization-permission-group"><header><h3>{{ group }}</h3><label><input type="checkbox" :aria-label="'全选' + group" :disabled="readonly || !!pending || !grantable(group).length" :checked="grantable(group).length > 0 && groupCount(group) === grantable(group).length" :indeterminate="groupCount(group) > 0 && groupCount(group) < grantable(group).length" @change="toggleGroup(group)" /> 全选本组可授予项</label></header>
          <div v-for="p in visible.filter(/* 只显示当前模块下的权限。 */ p => p.module === group)" :key="p.code" class="authorization-permission"><NCheckbox :checked="form.permissions.includes(p.code)" :disabled="readonly || !!pending || !p.can_grant" @update:checked="/* 把复选框的新值写回对应权限。 */ value => toggle(p.code, value)"><strong>{{ p.name }}</strong></NCheckbox><code>{{ p.code }}</code><small v-if="p.hint || !p.can_grant" :class="{ 'authorization-warning': !p.can_grant }">{{ !p.can_grant ? p.reason : p.hint }}</small></div>
        </section><p v-if="!visible.length" class="muted">没有符合条件的权限</p>
      </div>
      <p v-if="formError" class="inline-error" role="alert">{{ formError }}</p><NButton v-if="conflict" :disabled="!!pending" @click="reloadDraft">重新加载最新数据并核对</NButton>
      <AuthorizationPreview v-if="preview" :preview="preview" />
      <div class="modal-actions"><NButton :disabled="saving" @click="open = false">取消</NButton><NButton v-if="!readonly && !preview" type="primary" :loading="pending === 'preview'" :disabled="duplicateCode || conflict" @click="prepare">预览变更</NButton><NButton v-if="!readonly && preview" type="primary" :disabled="saving" :loading="saving" @click="commit">确认保存角色</NButton></div>
    </NModal>
  </section>
</template>


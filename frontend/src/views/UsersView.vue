<!-- 查询和维护组织成员及其角色，在保存前展示变更影响并检查版本冲突。 -->
<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch, type Directive } from 'vue'
import { NButton, NInput, NSelect, NSwitch, NModal, NForm, NFormItem, NPagination, NSpin, NTag, NCheckbox, useMessage } from 'naive-ui'
import { UserPlus, Pencil, Users, ShieldCheck, Search } from 'lucide-vue-next'
import { api, ApiError, formatTime } from '../api/client'
import { readMembers, readRoles, roleVersions, type ManagedMember, type ManagedRole, type EffectivePermissions, type AuthorizationPreview as Preview } from '../api/authorization'
import AuthorizationPreview from '../components/AuthorizationPreview.vue'
import { useAuth } from '../stores/auth'

const auth = useAuth(), toast = useMessage()
const rows = ref<ManagedMember[]>([]), roles = ref<ManagedRole[]>([]), total = ref<number | null>(null), page = ref(1)
const loading = ref(false), open = ref(false), saving = ref(false), error = ref(''), formError = ref(''), conflict = ref(false)
const selected = ref<ManagedMember | null>(null), preview = ref<Preview | null>(null), effective = ref<EffectivePermissions | null>(null)
const usernameInput = ref<InstanceType<typeof NInput>>(), duplicateUsername = ref(false)
const validationAttempted = ref(false), roleMenuOpen = ref(false)
const query = ref(''), status = ref<string | null>(null), filterRole = ref<string | null>(null), useAccountName = ref(false)
const form = ref({ username: '', display_name: '', password: '', role_ids: [] as string[], is_active: true })
// 目标成员不可编辑时将表单切为只读。
const readonly = computed(() => !!selected.value && !selected.value.can_edit)
// 生成角色分配选项，对不可分配角色显示原因并禁用。
const options = computed(() => roles.value.map(r => ({ label: r.name + (r.can_assign ? '' : ' · ' + r.reasons.assign), value: r.id, disabled: !r.can_assign })))
let alive = true, sequence = 0, detailSequence = 0
// 离开成员页时废弃列表和详情请求。
onUnmounted(() => { alive = false; sequence++; detailSequence++ })
// 表单变化后使旧预览失效。
watch([form, useAccountName], () => { preview.value = null }, { deep: true })
watch(() => form.value.username, () => { duplicateUsername.value = false })
// 关闭成员表单时清除密码、有效权限及预览，并废弃详情请求。
watch(open, value => { if (!value) { form.value.password = ''; detailSequence++; effective.value = null; preview.value = null } })
// 加载当前组织的成员及角色数据，按搜索条件更新分页表格。
async function load() {
  const epoch = ++sequence
  loading.value = true; error.value = ''
  rows.value = []; total.value = null
  const params = new URLSearchParams({ page: String(page.value), q: query.value })
  if (status.value) params.set('status', status.value)
  if (filterRole.value) params.set('role_id', filterRole.value)
  try {
    const [members, roleData] = await Promise.all([readMembers(params), readRoles()])
    if (!alive || epoch !== sequence) return
    rows.value = members.items; total.value = members.total; roles.value = roleData.items
  } catch (e) { if (alive && epoch === sequence) error.value = (e as Error).message }
  finally { if (alive && epoch === sequence) loading.value = false }
}
// 应用新的成员搜索条件并回到第一页。
function search() { page.value = 1; void load() }
// 打开新建或编辑成员的表单，复制当前角色与状态供修改。
async function show(member?: ManagedMember) {
  duplicateUsername.value = false
  validationAttempted.value = false; roleMenuOpen.value = false
  selected.value = member || null; formError.value = ''; conflict.value = false; preview.value = null; effective.value = null
  useAccountName.value = !!member && member.member_display_name === null
  form.value = member
    ? { username: member.username, display_name: member.member_display_name || '', password: '', role_ids: member.roles.map(/* 提取成员角色标识用于回填编辑表单。 */ r => r.id), is_active: member.membership_status === 'active' }
    : { username: '', display_name: '', password: '', role_ids: roles.value.filter(/* 为新成员查找当前管理员可分配的默认成员角色。 */ r => r.code === 'member' && r.can_assign).map(/* 提取符合条件的默认角色标识。 */ r => r.id), is_active: true }
  open.value = true
  const epoch = ++detailSequence
  if (member) {
    try {
      const data = await api<EffectivePermissions>(`/admin/users/${member.id}/permissions`)
      if (alive && open.value && epoch === detailSequence) effective.value = data
    } catch (e) { if (alive && epoch === detailSequence) formError.value = (e as Error).message }
  }
}
// 组装成员及角色分配请求，编辑时携带成员和角色的预期版本。
function body() {
  const rolesVersion = roleVersions(form.value.role_ids, roles.value)
  return selected.value
    ? { display_name: useAccountName.value ? null : form.value.display_name, is_active: form.value.is_active, role_ids: form.value.role_ids,
        expected_authz_version: selected.value.authz_version, expected_role_revisions: rolesVersion }
    : { username: form.value.username, display_name: form.value.display_name, password: form.value.password,
        role_ids: form.value.role_ids, expected_role_revisions: rolesVersion }
}
const fieldErrors = computed(() => {
  const errors = { account: '', display: '', password: '', roles: '' }
  if (validationAttempted.value) {
    if (!selected.value) {
      if (!form.value.username.trim()) errors.account = '请输入账号'
      else if (!/^[a-z][a-z0-9_.-]{2,63}$/.test(form.value.username)) errors.account = '账号须以小写字母开头，且为 3–64 位小写字母、数字或 ._-'
      const passwordLength = Array.from(form.value.password).length
      if (!passwordLength) errors.password = '请输入初始密码'
      else if (passwordLength < 12) errors.password = '初始密码至少需要 12 位'
      else if (passwordLength > 128) errors.password = '初始密码最多允许 128 位'
    }
    if (!useAccountName.value && !form.value.display_name.trim()) errors.display = '请输入组织内显示名'
    if (!form.value.role_ids.length) errors.roles = '请至少选择一个角色'
    else if (form.value.role_ids.length > 20) errors.roles = '最多可选择 20 个角色'
  }
  if (duplicateUsername.value) errors.account = '账号已存在，请更换'
  return errors
})
// Naive UI 多选的 Tab 停靠点位于标签容器，input-props 不会传给这个节点。
const vRoleTrigger: Directive<HTMLElement, Record<string, string | null>> = (element, { value }) => {
  const trigger = element.querySelector('.n-base-selection-tags')
  if (!trigger) return
  for (const [name, attr] of Object.entries(value)) {
    if (attr === null) trigger.removeAttribute(name)
    else trigger.setAttribute(name, attr)
  }
}
const roleTriggerAttrs = computed(() => ({
  id: 'member-roles', role: 'combobox', 'aria-labelledby': 'member-roles-label', 'aria-required': 'true',
  'aria-invalid': String(!!fieldErrors.value.roles), 'aria-expanded': String(roleMenuOpen.value),
  'aria-controls': roleMenuOpen.value ? 'member-role-options' : null,
  'aria-describedby': fieldErrors.value.roles ? 'member-roles-error' : 'member-roles-value',
  'aria-disabled': String(readonly.value || saving.value),
}))
function focusRoleTrigger() { document.getElementById('member-roles')?.focus() }
function syncActiveRole() {
  void nextTick(() => {
    const active = roleMenuOpen.value && document.querySelector('#member-role-options .n-base-select-option--pending')
    const trigger = document.getElementById('member-roles')
    if (active && active.id) trigger?.setAttribute('aria-activedescendant', active.id)
    else trigger?.removeAttribute('aria-activedescendant')
  })
}
watch(roleMenuOpen, syncActiveRole, { flush: 'post' })
function validate() {
  validationAttempted.value = true
  const first = Object.entries(fieldErrors.value).find(([, message]) => message)
  if (!first) return true
  void nextTick(() => document.getElementById('member-' + first[0])?.focus())
  return false
}
// 将保存或预览失败原因呈现在表单内，版本冲突时允许重新读取。
function failure(e: unknown) {
  const code = e instanceof ApiError ? e.code : ''
  duplicateUsername.value = !selected.value && code === 'USERNAME_EXISTS'
  conflict.value = code === 'ROLE_VERSION_CONFLICT' || (!!selected.value && code === 'AUTHZ_VERSION_CONFLICT')
  if (duplicateUsername.value || conflict.value) preview.value = null
  formError.value = duplicateUsername.value ? '' : (e as Error).message
  if (duplicateUsername.value) void nextTick(() => usernameInput.value?.focus())
}
// 对拟议成员变更先做校验并请求预览，供管理员核对权限影响。
async function prepare() {
  if (saving.value || duplicateUsername.value || conflict.value || !validate()) return
  const epoch = detailSequence
  formError.value = ''; saving.value = true
  try {
    const payload = body(), stamp = JSON.stringify(payload)
    const result = selected.value
      ? await api<Preview>(`/admin/users/${selected.value.id}/preview`, { method: 'POST', body: stamp })
      : { added_permissions: [...new Set(roles.value.filter(/* 仅合并草稿中已选角色的权限。 */ r => form.value.role_ids.includes(r.id)).flatMap(/* 从每个已选角色取得权限清单。 */ r => r.permissions))].sort(), removed_permissions: [] }
    if (alive && open.value && epoch === detailSequence && stamp === JSON.stringify(body())) preview.value = result
  } catch (e) { if (alive && open.value && epoch === detailSequence) failure(e) } finally { if (alive) saving.value = false }
}
// 提交已确认的成员修改，刷新列表及当前账号权限，避免沿用旧身份。
async function commit() {
  if (!preview.value || readonly.value || saving.value || !validate()) return
  const epoch = detailSequence
  saving.value = true; formError.value = ''
  try {
    await api(`/admin/users${selected.value ? '/' + selected.value.id : ''}`, { method: selected.value ? 'PATCH' : 'POST', body: JSON.stringify(body()) })
    form.value.password = ''; open.value = false; auth.notifyAuthorizationChange()
    await auth.refreshUser()
    if (alive && auth.can('users:manage')) await load()
    toast.success('成员信息已保存')
  } catch (e) { if (alive && open.value && epoch === detailSequence) failure(e) } finally { if (alive) saving.value = false }
}
// 从服务端重新读取目标成员及角色版本，再恢复可编辑草稿。
async function reloadDraft() {
  const epoch = detailSequence
  saving.value = true
  try {
    if (!selected.value) {
      const latest = await readRoles()
      if (alive && open.value && epoch === detailSequence) {
        roles.value = latest.items
        form.value.role_ids = form.value.role_ids.filter(id => latest.items.some(r => r.id === id && r.can_assign))
        conflict.value = false; formError.value = ''; preview.value = null
      }
      return
    }
    const [members, data] = await Promise.all([readMembers(new URLSearchParams({ q: selected.value.username })), readRoles()])
    // 按当前成员标识查找刷新后的最新记录。
    const latest = members.items.find(m => m.id === selected.value?.id)
    if (!latest) throw new Error('成员已不可见，请关闭并刷新列表')
    if (alive && open.value && epoch === detailSequence) { roles.value = data.items; await show(latest) }
  } catch (e) {
    if (alive && open.value && epoch === detailSequence) formError.value = (e as Error).message
  } finally { if (alive) saving.value = false }
}
onMounted(load)
</script>
<template>
  <section class="content-page">
    <div class="page-heading"><div><h2>成员管理</h2><p>组织内的身份、角色与执行权限，一处核对。</p></div><NButton type="primary" @click="show()"><template #icon><UserPlus :size="17" /></template>添加成员</NButton></div>
    <div class="notice-strip"><ShieldCheck :size="17" /><span>撤权即时限制新请求；停用后旧登录失效。系统保护最后一位组织管理员。</span></div>
    <form class="authorization-filters" aria-label="成员筛选" @submit.prevent="search">
      <NInput v-model:value="query" :input-props="{ 'aria-label': '搜索成员' }" placeholder="搜索账号或姓名" clearable :maxlength="64"><template #prefix><Search :size="15" /></template></NInput>
      <NSelect v-model:value="status" :input-props="{ 'aria-label': '成员状态筛选' }" clearable placeholder="全部状态" :options="[{ label: '已启用', value: 'active' }, { label: '已停用', value: 'disabled' }]" />
      <NSelect v-model:value="filterRole" :input-props="{ 'aria-label': '角色筛选' }" clearable placeholder="全部角色" :options="roles.map(/* 用角色名称展示筛选项并提交角色标识。 */ r => ({ label: r.name, value: r.id }))" />
      <NButton attr-type="submit" :loading="loading">查询</NButton>
    </form>
    <p v-if="error" class="inline-error" role="alert">成员列表加载失败。{{ error }} <NButton text @click="load">重试</NButton></p>
    <NSpin :show="loading"><div class="data-panel"><div class="panel-toolbar"><strong>团队成员 <span v-if="total !== null" class="count-badge">{{ total }}</span></strong></div>
      <div class="table-scroll"><table><thead><tr><th>成员</th><th>账号</th><th>角色</th><th>状态</th><th>加入时间</th><th>操作</th></tr></thead><tbody>
        <tr v-for="row in rows" :key="row.id"><td><div class="member-cell"><span class="avatar small">{{ row.display_name.slice(0, 1) }}</span>{{ row.display_name }}</div></td><td>{{ row.username }}</td><td><div class="tag-list"><NTag v-for="role in row.roles" :key="role.id" size="small" :bordered="false">{{ role.name }}</NTag></div></td><td><span class="status-label" :class="{ disabled: !row.is_active }">{{ !row.account_is_active ? '账号已停用' : row.membership_status === 'active' ? '已启用' : '组织内停用' }}</span></td><td>{{ formatTime(row.created_at) }}</td><td><NButton text type="primary" @click="show(row)"><template #icon><Pencil :size="15" /></template>{{ row.can_edit ? '编辑' : '查看' }}</NButton></td></tr>
      </tbody></table></div>
      <div v-if="total === 0" class="empty-state"><Users :size="32" /><p>没有符合条件的成员</p></div>
      <div v-if="total !== null" class="table-footer"><span>共 {{ total }} 位成员</span><NPagination v-model:page="page" :item-count="total" :page-size="20" :page-slot="3" @update:page="load" /></div>
    </div></NSpin>
    <NModal v-model:show="open" preset="card" :title="selected ? (readonly ? '成员详情' : '编辑成员') : '添加成员'" class="authorization-modal" :style="{ width: 'min(680px, calc(100vw - 24px))' }">
      <p v-if="readonly" class="authorization-warning">{{ selected?.reason }}</p>
      <p v-if="selected && !selected.account_is_active" class="authorization-warning">全局账号已停用，需账号管理方恢复；本组织启用不会恢复登录。</p>
      <NForm :disabled="readonly || saving" @submit.prevent="prepare">
        <NFormItem label="账号" :label-props="{ for: 'member-account' }" :required="!selected" :validation-status="fieldErrors.account ? 'error' : undefined">
          <NInput ref="usernameInput" v-model:value="form.username" :disabled="!!selected || saving" placeholder="小写字母开头，至少 3 位" :maxlength="64"
            :input-props="{ id: 'member-account', 'aria-label': '账号', 'aria-required': !selected, 'aria-invalid': !!fieldErrors.account, 'aria-describedby': fieldErrors.account ? 'member-account-error' : undefined }" />
          <template v-if="fieldErrors.account" #feedback><span id="member-account-error" role="alert">{{ fieldErrors.account }}</span></template>
        </NFormItem>
        <NFormItem label="组织内显示名" :label-props="{ for: 'member-display' }" :required="!useAccountName" :validation-status="fieldErrors.display ? 'error' : undefined">
          <div class="authorization-field"><NInput v-model:value="form.display_name" :disabled="useAccountName" placeholder="仅在当前组织生效" :maxlength="64"
            :input-props="{ id: 'member-display', 'aria-label': '组织内显示名', 'aria-required': !useAccountName, 'aria-invalid': !!fieldErrors.display, 'aria-describedby': fieldErrors.display ? 'member-display-error' : undefined }" />
            <NCheckbox v-if="selected" v-model:checked="useAccountName">使用账号姓名（不设置组织别名）</NCheckbox></div>
          <template v-if="fieldErrors.display" #feedback><span id="member-display-error" role="alert">{{ fieldErrors.display }}</span></template>
        </NFormItem>
        <NFormItem v-if="!selected" label="初始密码" :label-props="{ for: 'member-password' }" required :validation-status="fieldErrors.password ? 'error' : undefined">
          <NInput v-model:value="form.password" type="password" show-password-on="click" placeholder="至少 12 位，请通过安全方式交付"
            :input-props="{ id: 'member-password', 'aria-label': '初始密码', 'aria-required': true, 'aria-invalid': !!fieldErrors.password, 'aria-describedby': fieldErrors.password ? 'member-password-error' : undefined }" />
          <template v-if="fieldErrors.password" #feedback><span id="member-password-error" role="alert">{{ fieldErrors.password }}</span></template>
        </NFormItem>
        <NFormItem :label-props="{ for: 'member-roles', onClick: focusRoleTrigger }" required :validation-status="fieldErrors.roles ? 'error' : undefined">
          <template #label><span id="member-roles-label">角色</span></template>
          <NSelect v-role-trigger="roleTriggerAttrs" v-model:value="form.role_ids" v-model:show="roleMenuOpen" multiple :options="options"
            placeholder="选择可分配角色" @keydown="syncActiveRole"
            :menu-props="{ id: 'member-role-options', role: 'listbox', 'aria-labelledby': 'member-roles-label', 'aria-multiselectable': true, onMousemove: syncActiveRole, onKeydown: syncActiveRole }"
            :node-props="option => ({ id: 'member-role-' + option.value, role: 'option', 'aria-selected': form.role_ids.includes(String(option.value)), 'aria-disabled': !!option.disabled })" />
          <span id="member-roles-value" class="sr-only">{{ options.filter(option => form.role_ids.includes(option.value)).map(option => option.label).join('、') || '尚未选择角色' }}</span>
          <template v-if="fieldErrors.roles" #feedback><span id="member-roles-error" role="alert">{{ fieldErrors.roles }}</span></template>
        </NFormItem>
        <NFormItem v-if="selected" label="启用组织成员"><NSwitch v-model:value="form.is_active" /></NFormItem>
      </NForm>
      <section v-if="effective" class="authorization-effective"><h3>有效权限 · {{ effective.permissions.length }}</h3><p class="muted">权限取角色并集；私有会话、记忆与文件归属仍独立检查。</p><div v-for="permission in effective.permissions" :key="permission.code" class="authorization-source"><code>{{ permission.code }}</code><span>{{ permission.roles.map(/* 提取角色名称供成员列表显示。 */ r => r.name).join('、') }}</span></div><RouterLink v-if="auth.can('logs:read')" to="/logs" @click="open = false">前往日志中心查看授权变更</RouterLink></section>
      <p v-if="formError" class="inline-error" role="alert">{{ formError }}</p>
      <NButton v-if="conflict" :loading="saving" @click="reloadDraft">{{ selected ? '重新加载最新数据并核对' : '重新加载角色列表并核对' }}</NButton>
      <AuthorizationPreview v-if="preview" :preview="preview" />
      <div class="modal-actions"><NButton :disabled="saving" @click="open = false">取消</NButton><NButton v-if="!readonly && !preview" type="primary" :loading="saving" :disabled="duplicateUsername || conflict" @click="prepare">预览变更</NButton><NButton v-if="!readonly && preview" type="primary" :loading="saving" @click="commit">确认保存成员</NButton></div>
    </NModal>
  </section>
</template>



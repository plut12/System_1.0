<!-- 在知识库管理界面创建和编辑项目组，维护授权可引用的成员集合。 -->
<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { NButton, NDatePicker, NInput, NSelect, NSpin, useMessage } from 'naive-ui'
import { api } from '../api/client'
interface Person { membership_id: string; expires_at: string | null }
interface Group { id: string; name: string; description: string; status: string; version: number; members: Person[] }
const groups = ref<Group[]>([]), choices = ref<{ label: string; value: string }[]>([]), current = ref<Group>(), busy = ref(false), error = ref('')
const name = ref(''), description = ref(''), status = ref('active'), members = ref<Person[]>([]), toast = useMessage()
// 将选定项目组的字段和成员装入编辑表单。
function edit(group?: Group) { current.value = group; name.value = group?.name || ''; description.value = group?.description || ''; status.value = group?.status || 'active'; /* 复制成员条目，避免编辑草稿直接改动原数据。 */ members.value = group ? group.members.map(p => ({ ...p })) : []; error.value = '' }
// 加载当前组织的项目组与可选成员。
async function load() {
  const [data, options] = await Promise.all([api<{ items: Group[] }>('/rag/access/groups'), api<{ members: { id: string; name: string; username: string }[] }>('/rag/access/options')])
  groups.value = data.items; /* 生成按成员标识提交的选择选项。 */ choices.value = options.members.map(m => ({ label: `${m.name} (${m.username})`, value: m.id }))
}
// 加载用户组数据，失败时保留可见错误并在结束时解除忙碌状态。
onMounted(async () => { busy.value = true; try { await load() } catch (e) { error.value = (e as Error).message } finally { busy.value = false } })
// 将多选控件的成员标识同步至项目组草稿。
function selectMembers(ids: string[]) { /* 重建选中成员列表，保留原有成员的到期时间。 */ members.value = ids.map(id => members.value.find(m => m.membership_id === id) || { membership_id: id, expires_at: null }) }
// 创建或更新项目组及成员关系，成功后刷新列表。
async function save() {
  busy.value = true; error.value = ''
  try { await api(`/rag/access/groups${current.value ? `/${current.value.id}` : ''}`, { method: current.value ? 'PATCH' : 'POST', body: JSON.stringify({ name: name.value, description: description.value, status: status.value, members: members.value, ...(current.value ? { expected_version: current.value.version } : {}) }) }); await load(); edit(); toast.success('项目组已保存，资料范围已更新') }
  catch (e) { error.value = (e as Error).message } finally { busy.value = false }
}
</script>
<template><NSpin :show="busy"><div class="groups-form">
  <p>加入项目组会获得该组已授权的资料范围；减少成员权限会终止本组织旧知识执行。</p>
  <div class="row-actions"><NButton @click="edit()">新建项目组</NButton><NSelect :value="current?.id || null" :options="groups.map(/* 在项目组选项中标明停用状态。 */ g => ({ label: `${g.name}${g.status === 'disabled' ? '（停用）' : ''}`, value: g.id }))" placeholder="选择已有项目组" @update:value="edit(groups.find(/* 按用户选择的组标识查找目标组。 */ g => g.id === $event))" /></div>
  <label>项目组名称<NInput v-model:value="name" maxlength="100" /></label>
  <label>说明<NInput v-model:value="description" type="textarea" maxlength="2000" /></label>
  <label>状态<NSelect v-model:value="status" :options="[{ label: '启用', value: 'active' }, { label: '停用：组授权失效', value: 'disabled' }]" /></label>
  <label>项目成员<NSelect :value="members.map(/* 从成员规则中提取已选成员标识。 */ m => m.membership_id)" multiple filterable :options="choices" @update:value="selectMembers" /></label>
  <div v-for="person in members" :key="person.membership_id" class="person-expiry"><span>{{ choices.find(/* 按当前记录定位成员的显示名称。 */ c => c.value === person.membership_id)?.label }}</span><NDatePicker :value="person.expires_at ? Date.parse(person.expires_at) : null" type="datetime" clearable placeholder="长期有效" @update:value="person.expires_at = $event === null ? null : new Date($event).toISOString()" /></div>
  <p v-if="error" class="inline-error" role="alert">{{ error }}</p>
  <NButton type="primary" :disabled="!name.trim()" @click="save">保存项目组</NButton>
</div></NSpin></template>
<style scoped>.groups-form{display:grid;gap:16px}.groups-form label{display:grid;gap:8px}.person-expiry{display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap}.groups-form .row-actions>.n-select{min-width:160px;flex:1}</style>

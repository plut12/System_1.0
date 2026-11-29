<!-- 编辑知识库授权对象、权限和有效期，供用户核对指定成员的实际访问范围。 -->
<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { NButton, NDatePicker, NSelect, NSpin, useDialog } from 'naive-ui'
import { api } from '../api/client'
import type { KnowledgeBase, KnowledgeDocument } from '../api/rag'

const props = defineProps<{ base: KnowledgeBase; document?: KnowledgeDocument }>()
const emit = defineEmits<{ saved: [] }>()
interface Grant { subject_type: 'member' | 'group' | 'organization'; subject_id: string | null; profile: string; expires_at: string | null }
interface Options { members: { id: string; name: string; username: string }[]; groups: { id: string; name: string }[] }
interface Acl { acl_version: number; access_mode?: string; acl_mode?: string; grants: Grant[] }
const options = ref<Options>({ members: [], groups: [] }), mode = ref('private'), grants = ref<Grant[]>([])
const version = ref(1), loading = ref(false), saving = ref(false), error = ref(''), baseline = ref('reader_v1')
const explainMember = ref<string | null>(null), explanation = ref<{ effective_actions: string[]; owner_retained: boolean; sources: Grant[] }>()
const actionLabels: Record<string, string> = { 'kb.view': '查看目录', 'doc.retrieve': '检索问答', 'doc.preview': '全文预览', 'doc.download': '原件下载', 'doc.export': '派生导出', 'doc.create': '上传资料', 'doc.update': '编辑资料', 'doc.remove': '移出资料', 'kb.update': '库设置', 'acl.manage': '管理授权' }
// 查询所选成员的实际权限及其来源，供管理员核对共享规则。
async function explain() {
  if (!explainMember.value) return
  try { explanation.value = await api(`${route.value}/explain?membership_id=${encodeURIComponent(explainMember.value)}`) }
  catch (e) { error.value = (e as Error).message }
}
const dialog = useDialog()
// 按文档或知识库选择相应的访问规则接口。
const route = computed(() => props.document ? `/rag/access/documents/${props.document.id}/restriction` : `/rag/access/knowledge-bases/${props.base.id}/acl`)
// 将项目组与成员转换为带主体类型的授权选项。
const subjects = computed(() => [...options.value.groups.map(g => ({ label: `项目组 · ${g.name}`, value: `group:${g.id}` })), ...options.value.members.map(m => ({ label: `${m.name} (${m.username})`, value: `member:${m.id}` }))])
// 构造可分配的知识权限档位及其操作说明。
const profiles = computed(() => [{ label: '检索者：问答与有界片段', value: 'retriever_v1' }, { label: '资料读者：全文、原件与导出', value: 'reader_v1' }, { label: '编辑者：上传与编辑资料', value: 'editor_v1' }, ...(!props.document ? [{ label: '库管理员：设置与再授权', value: 'manager_v1' }] : [])])
// 根据资源层级提供文档继承或知识库可见性选项。
const modes = computed(() => props.document ? [{ label: '继承知识库', value: 'inherit' }, { label: '限制为指定成员或项目组', value: 'restricted' }] : [{ label: '私有：仅所有者', value: 'private' }, { label: '指定成员或项目组', value: 'restricted' }, { label: '全组织：包括以后加入的成员', value: 'organization' }])
// 只有受限或组织范围需要编辑显式授权条目。
const enabled = computed(() => mode.value === 'restricted' || mode.value === 'organization')
// 解析表单中的主体类型与标识，并写回当前授权行。
function choose(row: Grant, value: string) { const [kind, id] = value.split(':'); row.subject_type = kind as 'member' | 'group'; row.subject_id = id }
// 将界面上的有效期转换为服务端接受的值。
function expires(row: Grant, value: number | null) { row.expires_at = value === null ? null : new Date(value).toISOString() }
// 同时加载现有规则与授权主体，分别还原组织规则和逐项授权。
onMounted(async () => {
  loading.value = true
  try {
    const [data, choices] = await Promise.all([api<Acl>(route.value), api<Options>('/rag/access/options')])
    options.value = choices; version.value = data.acl_version; mode.value = data.acl_mode || data.access_mode || 'private'
    // 找出作用于整个组织的授权。
    baseline.value = data.grants.find(g => g.subject_type === 'organization')?.profile || 'reader_v1'
    // 提取需要以成员或项目组展示的授权。
    grants.value = data.grants.filter(g => g.subject_type !== 'organization')
  } catch (e) { error.value = (e as Error).message } finally { loading.value = false }
})
// 提交知识库授权前先生成影响预览，按用户确认结果保存对应规则。
async function save() {
  // 检查是否存在尚未选定主体的授权条目。
  if (enabled.value && grants.value.some(g => !g.subject_id)) { error.value = '请完整选择授权对象'; return }
  const rows: Grant[] = enabled.value ? grants.value : []
  const body = { expected_acl_version: version.value, [props.document ? 'acl_mode' : 'access_mode']: mode.value,
    grants: [...rows, ...(mode.value === 'organization' ? [{ subject_type: 'organization', subject_id: null, profile: baseline.value, expires_at: null }] : [])] }
  saving.value = true; error.value = ''
  try {
    if (!props.document) await api(`${route.value}/preview`, { method: 'POST', body: JSON.stringify(body) })
    dialog.warning({ title: '保存资料权限？', content: '所有者保留访问权限。减少授权会终止本组织旧知识执行；移除一条授权后，其他项目组或直授仍可能提供访问。', positiveText: '保存变更', negativeText: '取消',
      // 确认后提交新规则，成功通知父级，失败保留错误供用户处理。
      onPositiveClick: async () => { try { await api(route.value, { method: 'PUT', body: JSON.stringify(body) }); emit('saved') } catch (e) { error.value = (e as Error).message; return false } } })
  } catch (e) { error.value = (e as Error).message } finally { saving.value = false }
}
</script>

<template>
  <NSpin :show="loading"><div class="access-form">
    <p>{{ document ? '文档范围只收紧知识库权限，不能单独向库外人员开放。' : '按项目组统一管理资料，个别协作者可直接授权。' }}</p>
    <p class="access-note">检索者可看到回答与片段；关闭下载不能阻止复制已显示内容。</p>
    <label>访问范围<NSelect v-model:value="mode" :options="modes" aria-label="访问范围" /></label>
    <label v-if="mode === 'organization'">全组织基线<NSelect v-model:value="baseline" :options="profiles.slice(0, 2)" /></label>
    <div v-if="enabled" class="access-grants">
      <div v-for="(row, index) in grants" :key="index" class="access-grant">
        <NSelect :value="row.subject_id ? `${row.subject_type}:${row.subject_id}` : null" filterable :options="subjects" placeholder="选择项目组或成员" aria-label="授权对象" @update:value="choose(row, $event)" />
        <NSelect v-model:value="row.profile" :options="profiles" aria-label="资料权限" />
        <NDatePicker :value="row.expires_at ? Date.parse(row.expires_at) : null" type="datetime" clearable placeholder="长期有效" aria-label="到期时间" @update:value="expires(row, $event)" />
        <NButton size="small" @click="grants.splice(index, 1)">移除</NButton>
      </div>
      <NButton @click="grants.push({ subject_type: 'group', subject_id: null, profile: 'reader_v1', expires_at: null })">添加项目组或成员</NButton>
      <p v-if="!grants.length && mode === 'restricted'" class="access-note">空名单会阻止所有非所有者访问。</p>
    </div>
    <p v-if="error" class="inline-error" role="alert">{{ error }}</p>
    <label v-if="!document">检查成员实际权限<NSelect v-model:value="explainMember" filterable :options="options.members.map(/* 将成员姓名和用户名组合成可区分的选项。 */ m => ({ label: `${m.name} (${m.username})`, value: m.id }))" @update:value="explanation = undefined" /></label>
    <NButton v-if="!document" :disabled="!explainMember" @click="explain">查看当前有效权限</NButton>
    <p v-if="explanation">{{ explanation.owner_retained ? '库所有者，保留资源权限。' : `命中 ${explanation.sources.length} 条直接或项目组授权。` }} {{ explanation.effective_actions.map(/* 优先显示操作的中文名称，未登记名称时保留操作码。 */ a => actionLabels[a] || a).join('、') || '当前没有可用操作（可能缺少系统功能权限）。' }}</p>
    <NButton type="primary" :disabled="loading" :loading="saving" @click="save">预览并保存</NButton>
  </div></NSpin>
</template>

<style scoped>
.access-form{display:grid;gap:16px}.access-form p{margin:0;line-height:1.7}.access-form label{display:grid;gap:8px}.access-note{color:var(--text-muted);font-size:13px}.access-grants{display:grid;gap:12px}.access-grant{display:grid;grid-template-columns:minmax(150px,1fr) minmax(160px,1fr);gap:10px;padding:14px;border:1px solid var(--border-soft);border-radius:8px}@media(max-width:560px){.access-grant{grid-template-columns:minmax(0,1fr)}}
</style>

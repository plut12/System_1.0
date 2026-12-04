<!-- 管理文件空间中的上传、搜索、预览和下载，并可将所选原件加入知识库。 -->
<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { NButton, NCheckbox, NInput, NPagination, NSelect, NSpin, NTag, useDialog, useMessage } from 'naive-ui'
import { Upload, Download, Trash2, FileText, RefreshCw, FolderOpen, BookOpen, Search } from 'lucide-vue-next'
import { api, ApiError, authorizedFetch, formatBytes, formatTime, type Page } from '../api/client'
import { addFiles, listKnowledge, stages, uploadOriginal, type KnowledgeBase } from '../api/rag'
import { useAuth } from '../stores/auth'
interface FileRow { id: string; name: string; owner_id: string; size_bytes: number; status: string; created_at: string; knowledge_bases?: { id: string; document_id?: string; name: string; status: string; stage: string; active_version: number }[] }
interface FileResult { name: string; ok: boolean; message: string }
const rows = ref<FileRow[]>([]), total = ref(0), page = ref(1), loading = ref(false), uploading = ref(false), error = ref(''), fileInput = ref<HTMLInputElement>()
const errorRequestId = ref('')
const downloading = ref(new Set<string>())
const bases = ref<KnowledgeBase[]>([]), targetId = ref<string | null>(null), adding = ref<string | null>(null), targetError = ref('')
const selected = ref<Record<string, FileRow>>({}), results = ref<FileResult[]>([]), progress = ref(''), stop = ref(false)
const searchText = ref(''), appliedSearch = ref(''), status = ref(''), fileType = ref('')
// 汇总跨页选择中保存的文件记录。
const selectedRows = computed(() => Object.values(selected.value))
// 统计当前已选文件数。
const selectedCount = computed(() => selectedRows.value.length)
// 本页只有处于就绪状态的文件可以批量选中。
const pageSelectable = computed(() => rows.value.filter(row => row.status === 'ready'))
// 统计当前页可选文件中已经勾选的数量。
const checkedOnPage = computed(() => pageSelectable.value.filter(row => selected.value[row.id]).length)
// 仅将当前成员可管理的知识库列为加入目标。
const targets = computed(() => bases.value.filter(item => item.can_manage).map(item => ({ label: item.name, value: item.id })))
const auth = useAuth(), toast = useMessage(), dialog = useDialog()
const statuses: Record<string, string> = { ready: '可下载', pending: '上传中', failed: '上传失败', deleting: '待重试删除' }
// 把状态编码与名称转换为筛选项。
const statusOptions = [{ label: '全部状态', value: '' }, ...Object.entries(statuses).map(([value, label]) => ({ value, label }))]
// 用大写格式名展示文件类型筛选项。
const typeOptions = [{ label: '全部类型', value: '' }, ...['pdf', 'docx', 'xlsx', 'pptx', 'txt', 'md', 'csv', 'png', 'jpg', 'jpeg'].map(value => ({ value, label: value.toUpperCase() }))]
// 加入知识库需要同时具备知识读取与写入权限。
const canAdd = computed(() => auth.can('rag:read') && auth.can('rag:write'))
// 上传或加入知识库期间标记为忙碌。
const working = computed(() => uploading.value || !!adding.value)
let loadEpoch = 0, targetEpoch = 0, disposed = false, timer: ReturnType<typeof setTimeout> | undefined
let deleteDialog: ReturnType<typeof dialog.warning> | undefined
/** 查询、总数与页码由服务端统一过滤；旧响应不得覆盖新搜索。 */
async function load(show = true) {
  const epoch = ++loadEpoch
  if (show) {
    loading.value = true
    rows.value = []
    total.value = 0
    deleteDialog?.destroy()
  }
  error.value = ''
  errorRequestId.value = ''
  const params = new URLSearchParams({ page: String(page.value), q: appliedSearch.value, status: status.value, file_type: fileType.value })
  try { const data = await api<Page<FileRow>>(`/files?${params}`); if (epoch === loadEpoch) { rows.value = data.items; total.value = data.total } }
  catch (e) {
    if (epoch !== loadEpoch) return
    rows.value = []
    total.value = 0
    selected.value = {}
    deleteDialog?.destroy()
    errorRequestId.value = e instanceof ApiError ? e.requestId : ''
    const message = (e as Error).message
    error.value = errorRequestId.value ? message : message.replace('凭请求编号联系管理员', '联系管理员')
  }
  finally { if (epoch === loadEpoch) loading.value = false }
}
// 应用文件筛选条件并回到第一页，清除之前条件下的选中记录。
function filter() { appliedSearch.value = searchText.value.trim(); page.value = 1; selected.value = {}; void load() }
// 加载用户可添加文件的目标知识库，供批量入库时选择。
async function loadTargets(q = '') {
  if (!canAdd.value) return
  const epoch = ++targetEpoch; targetError.value = ''
  try { const data = await listKnowledge(1, 100, q); if (epoch === targetEpoch) { /* 在已有结果中保留当前选中的目标知识库。 */ const previous = bases.value.find(row => row.id === targetId.value); /* 检查新页是否已含此前选择，避免重复显示。 */ bases.value = previous && !data.items.some(row => row.id === previous.id) ? [previous, ...data.items] : data.items } }
  catch (e) { if (epoch === targetEpoch) targetError.value = (e as Error).message }
}
// 按单个文件的可选状态更新勾选集合。
function select(row: FileRow, value: boolean) { if (working.value) return; if (value) selected.value[row.id] = row; else delete selected.value[row.id] }
// 逐项更新当前页可操作文件的选择，其他页面的选项独立保留。
function selectPage(value: boolean) { for (const row of pageSelectable.value) select(row, value) }
// 判断批处理是否应因页面卸载、用户停止或权限变化而中止后续提交。
const mustStop = (e: unknown) => e instanceof ApiError && ([401, 403].includes(e.status) || e.code === 'SESSION_CHANGED')
/** 上传与入库分阶段报告，每个失败保留明确结果，离页后停止提交剩余文件。 */
async function upload(event: Event) {
  const input = event.target as HTMLInputElement, files = Array.from(input.files || []), target = targetId.value
  input.value = ''; if (!files.length || working.value) return
  uploading.value = true; stop.value = false; results.value = []
  try {
    for (const [index, file] of files.entries()) {
      if (disposed || stop.value) break
      progress.value = `正在上传 ${index + 1}/${files.length}：${file.name}`
      try {
        const original = await uploadOriginal(file)
        if (target && !disposed && !stop.value) {
          try { await addFiles(target, [original.id]); results.value.push({ name: file.name, ok: true, message: '已上传并加入知识库处理队列' }) }
          catch (e) { results.value.push({ name: file.name, ok: false, message: `原件已保存，入库失败：${(e as Error).message}` }); if (mustStop(e)) break }
        } else results.value.push({ name: file.name, ok: true, message: '原件已保存到文件空间' })
      } catch (e) { results.value.push({ name: file.name, ok: false, message: (e as Error).message }); if (mustStop(e)) break }
    }
    if (!disposed) { progress.value = `已处理 ${results.value.length}/${files.length} 份文件`; page.value = 1; await load() }
  } finally { uploading.value = false }
}
// 将选中的多个原件提交至目标知识库，展示入队、复用或失败结果。
async function addMany(items: FileRow[]) {
  const target = targetId.value; if (!target || working.value || loading.value || error.value || !items.length) return
  stop.value = false; results.value = []; adding.value = items[0]!.id
  try {
    for (const [index, row] of items.entries()) {
      if (disposed || stop.value) break
      adding.value = row.id; progress.value = `正在入库 ${index + 1}/${items.length}：${row.name}`
      try { await addFiles(target, [row.id]); delete selected.value[row.id]; results.value.push({ name: row.name, ok: true, message: '已提交知识库处理，已有资料自动跳过' }) }
      catch (e) { results.value.push({ name: row.name, ok: false, message: (e as Error).message }); if (mustStop(e)) break }
    }
    if (!disposed) { progress.value = `已处理 ${results.value.length}/${items.length} 份文件`; await load() }
  } finally { adding.value = null }
}
// 通过鉴权接口下载文件，并管理同一文件的下载中状态。
async function download(row: FileRow) {
  if (row.status !== 'ready' || downloading.value.has(row.id)) return
  downloading.value.add(row.id)
  try {
    const response = await authorizedFetch(`/files/${row.id}/download`)
    const url = URL.createObjectURL(await response.blob())
    const anchor = document.createElement('a')
    anchor.href = url
    anchor.download = row.name
    anchor.click()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  }
  catch (e) { toast.error((e as Error).message) }
  finally { downloading.value.delete(row.id) }
}
// 在用户确认后删除原件，刷新当前分页以反映实际剩余数据。
function remove(row: FileRow) {
  // 确认后删除文件，成功时同步选择与列表，失败时保留错误提示。
  deleteDialog = dialog.warning({ title: '删除文件？', content: `“${row.name}”将从文件空间移除，其知识库内容也会停止参与检索。`, positiveText: '删除', negativeText: '取消', onPositiveClick: async () => {
    if (disposed || loading.value || error.value || !rows.value.some(item => item.id === row.id)) return
    try { await api(`/files/${row.id}`, { method: 'DELETE' }); delete selected.value[row.id]; if (rows.value.length === 1 && page.value > 1) page.value--; await load(); toast.success('文件已删除') }
    catch (e) { toast.error((e as Error).message); return false }
  } })
}
// 列表中仍有入库任务时定时刷新对应进度，页面已卸载时停止调度。
function schedule() { if (!disposed) /* 列表空闲且仍有文件正在入库时刷新，随后重新安排轮询。 */ timer = setTimeout(async () => { /* 检查文件是否还有未结束的知识库关联作业。 */ if (!working.value && rows.value.some(row => row.knowledge_bases?.some(kb => ['queued', 'running'].includes(kb.status)))) await load(false); schedule() }, 2500) }
// 进入页面时并行加载文件和目标知识库，然后开始轮询。
onMounted(async () => { await Promise.all([load(), loadTargets()]); schedule() })
// 离开页面时停止批量操作与轮询，并使已发出的查询失效。
onUnmounted(() => { disposed = true; stop.value = true; loadEpoch++; targetEpoch++; clearTimeout(timer); deleteDialog?.destroy() })
</script>
<template>
  <section class="content-page files-page">
    <div class="page-heading"><div><h1>文件空间</h1><p>保存原件，选择资料加入知识库。</p></div><div class="row-actions"><NButton @click="load(); loadTargets()"><template #icon><RefreshCw :size="16" /></template>刷新</NButton><NButton v-if="auth.can('files:write')" type="primary" :loading="uploading" :disabled="!!adding" @click="fileInput?.click()"><template #icon><Upload :size="16" /></template>{{ targetId ? '上传并加入知识库' : '上传文件' }}</NButton><input ref="fileInput" class="sr-only" type="file" multiple aria-label="选择上传文件" accept=".pdf,.docx,.xlsx,.pptx,.txt,.md,.csv,.png,.jpg,.jpeg" @change="upload" /></div></div>
    <p class="file-notice">支持多选上传，单个文件最大 20 MiB。加入共享知识库后，授权成员可查看对应资料。</p>
    <div v-if="canAdd" class="file-knowledge-target"><BookOpen :size="17" /><label for="file-knowledge-target">入库目标</label><NSelect id="file-knowledge-target" v-model:value="targetId" filterable remote clearable :options="targets" @search="loadTargets" placeholder="仅保存原件，或搜索知识库" aria-label="文件入库目标" :disabled="working" /><RouterLink to="/knowledge">管理知识库</RouterLink><p v-if="targetError" class="inline-error">{{ targetError }}</p></div>
    <form class="file-filters" @submit.prevent="filter"><NInput v-model:value="searchText" clearable placeholder="搜索文件名称" :maxlength="200" :input-props="{ 'aria-label': '搜索文件名称' }" /><NSelect v-model:value="status" :options="statusOptions" aria-label="文件状态" @update:value="filter" /><NSelect v-model:value="fileType" :options="typeOptions" aria-label="文件类型" @update:value="filter" /><NButton attr-type="submit"><template #icon><Search :size="16" /></template>搜索</NButton></form>
    <div v-if="working || results.length" class="file-results" role="status"><div><strong>{{ progress }}</strong><NButton v-if="working" :disabled="stop" @click="stop = true">{{ stop ? '等待当前文件完成' : '停止后续提交' }}</NButton></div><details v-if="results.length" :open="results.some(/* 定位批量处理中失败的项目。 */ row => !row.ok)"><summary>逐项结果：{{ results.filter(/* 筛出本批处理成功的项目。 */ row => row.ok).length }} 份完成，{{ results.filter(/* 筛出本批处理失败的项目。 */ row => !row.ok).length }} 份未完成</summary><ul><li v-for="(row, index) in results" :key="index" :class="{ 'inline-error': !row.ok }">{{ row.name }}：{{ row.message }}</li></ul></details></div>
    <p v-if="error" class="inline-error" role="alert">
      筛选失败，请重试。{{ error }}
      <span v-if="errorRequestId" class="file-request-id">请求编号 <code>{{ errorRequestId }}</code></span>
      <NButton text @click="load()">重试</NButton>
    </p>
    <NSpin :show="loading"><div class="data-panel"><div class="panel-toolbar"><strong>{{ appliedSearch || status || fileType ? '筛选结果' : '全部文件' }} <span v-if="!loading && !error" class="count-badge">{{ total }}</span></strong><span v-if="selectedCount && !loading">已选 {{ selectedCount }} 份</span><template v-if="canAdd && selectedCount && !loading"><NButton :disabled="!targetId || working" type="primary" @click="addMany(selectedRows)">加入知识库</NButton><NButton :disabled="working" @click="selected = {}">清空选择</NButton></template></div>
    <div class="table-scroll"><table><thead><tr><th v-if="canAdd"><NCheckbox aria-label="全选当前页文件" :checked="!!pageSelectable.length && checkedOnPage === pageSelectable.length" :indeterminate="checkedOnPage > 0 && checkedOnPage < pageSelectable.length" :disabled="working || !pageSelectable.length" @update:checked="selectPage" /></th><th>文件名称</th><th>大小</th><th>原件状态</th><th>知识库处理</th><th>上传时间</th><th class="align-right">操作</th></tr></thead><tbody><tr v-for="row in rows" :key="row.id" :class="{ 'file-selected': selected[row.id] }"><td v-if="canAdd" class="file-check"><NCheckbox :aria-label="`选择文件 ${row.name}`" :checked="!!selected[row.id]" :disabled="working || row.status !== 'ready'" @update:checked="select(row, $event)" /></td><td class="file-title"><span class="file-name"><FileText :size="20" />{{ row.name }}</span></td><td data-label="大小">{{ formatBytes(row.size_bytes) }}</td><td data-label="状态"><NTag size="small" :bordered="false" :type="row.status === 'ready' ? 'success' : 'warning'">{{ statuses[row.status] || row.status }}</NTag></td><td class="file-libraries" data-label="知识库"><div class="file-knowledge-links"><RouterLink v-for="kb in row.knowledge_bases || []" :key="kb.id" :to="{ path: '/knowledge', query: { kb: kb.id, ...(kb.document_id ? { doc: kb.document_id } : {}) } }" :title="`${kb.name} · ${stages[kb.stage] || kb.stage}`"><NTag size="small" :bordered="false" :type="kb.status === 'failed' ? 'error' : kb.status === 'ready' ? 'success' : 'info'">{{ kb.name }} · {{ stages[kb.stage] || kb.stage }}<template v-if="kb.active_version && kb.status !== 'ready'">（v{{ kb.active_version }}可用）</template></NTag></RouterLink><span v-if="!row.knowledge_bases?.length" class="muted">尚未加入</span></div></td><td class="file-created" data-label="上传">{{ formatTime(row.created_at) }}</td><td class="file-actions"><div class="row-actions justify-end"><NButton v-if="canAdd && targetId" text size="small" :disabled="row.status !== 'ready' || working" :loading="adding === row.id" @click="addMany([row])">加入知识库</NButton><button class="icon-button" :disabled="row.status !== 'ready' || downloading.has(row.id)" :aria-busy="downloading.has(row.id)" :aria-label="`下载 ${row.name}`" :title="downloading.has(row.id) ? '下载中' : '下载'" @click="download(row)"><NSpin v-if="downloading.has(row.id)" :size="17" /><Download v-else :size="17" /><span class="file-action-label">{{ downloading.has(row.id) ? '下载中' : '下载' }}</span></button><button v-if="auth.can('files:write') && row.owner_id === auth.user?.membership_id" class="icon-button danger" :disabled="working" :aria-label="`删除 ${row.name}`" title="删除" @click="remove(row)"><Trash2 :size="17" /><span class="file-action-label">删除</span></button></div></td></tr></tbody></table></div>
    <div v-if="!rows.length && !loading && !error" class="empty-state"><FolderOpen :size="36" /><h3>{{ appliedSearch || status || fileType ? '没有匹配的文件' : '项目资料，从这里归档' }}</h3><p>{{ appliedSearch || status || fileType ? '调整名称、状态或类型后再试。' : auth.can('files:write') ? '上传第一份文件，建立你的工作资料空间。' : '当前没有你可以访问的文件。' }}</p></div><div v-if="!loading && !error" class="table-footer"><span>共 {{ total }} 份文件</span><NPagination v-model:page="page" :item-count="total" :page-size="20" :disabled="working" @update:page="load()" /></div></div></NSpin>
  </section>
</template>
<style scoped>
.file-request-id{display:inline-block;max-width:100%;overflow-wrap:anywhere}.file-request-id code{user-select:all}
.file-notice{font-size:12px;color:var(--text-muted);margin:0 0 16px}.file-knowledge-target{display:flex;align-items:center;gap:12px;margin:16px 0;flex-wrap:wrap;font-size:13px}.file-knowledge-target>.n-select{width:min(360px,100%)}.file-knowledge-target>a{color:var(--accent)}.file-knowledge-links{display:flex;flex-wrap:wrap;gap:6px;max-width:310px}.file-knowledge-links a{text-decoration:none}.file-filters{display:flex;gap:10px;margin:18px 0}.file-filters>.n-input{flex:1;min-width:0}.file-filters>.n-select{width:130px}.file-results{padding:14px 16px;margin:16px 0;background:var(--surface-sunken);border-radius:10px;font-size:13px}.file-results>div{display:flex;gap:12px;align-items:center;justify-content:space-between}.file-results details{margin-top:8px}.file-results ul{max-height:240px;overflow:auto;line-height:1.8;overflow-wrap:anywhere}.file-action-label{display:none}.muted{font-size:12px;color:var(--text-muted)}.file-title{max-width:360px}.file-name{overflow-wrap:anywhere}.files-page .panel-toolbar{gap:12px;flex-wrap:wrap}.file-check{width:44px}.files-page table{width:100%}
@media(max-width:760px){.file-knowledge-target>.n-select{width:100%}.file-filters{flex-wrap:wrap}.file-filters>.n-input{flex-basis:100%}.file-filters>.n-select{flex:1;min-width:90px}.files-page .table-scroll{overflow:visible}.files-page table,.files-page tbody{display:block;min-width:0}.files-page thead{display:none}.files-page tr{display:grid;position:relative;grid-template-columns:24px minmax(0,1fr) minmax(0,1fr);gap:10px 12px;padding:16px;border-bottom:1px solid var(--border-soft)}.files-page td{display:block;border:0;padding:0;white-space:normal;min-width:0;font-size:13px}.file-check{grid-column:1;width:24px}.files-page .file-title{grid-column:2 / -1;max-width:none}.files-page tr:not(:has(.file-check)) .file-title{grid-column:1 / -1}.file-title .file-name{align-items:flex-start;white-space:normal;overflow-wrap:anywhere}.files-page td[data-label="大小"]{grid-column:1 / 3}.files-page td[data-label="状态"]{grid-column:3}.files-page td[data-label]::before{content:attr(data-label) '：';color:var(--text-muted)}.files-page .file-libraries,.files-page .file-created,.files-page .file-actions{grid-column:1 / -1;width:100%}.files-page .file-libraries{display:flex;gap:4px}.file-knowledge-links{max-width:100%;flex:1;min-width:0}.file-knowledge-links :deep(.n-tag){height:auto;white-space:normal}.file-action-label{display:inline;margin-left:6px}.files-page .file-actions{padding-top:8px}.files-page .icon-button{min-height:44px;min-width:44px}.file-results>div{align-items:flex-start;flex-wrap:wrap}}
</style>

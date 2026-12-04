<!-- 管理知识库、文档入库与索引任务，展示统计并提供批量操作和访问授权。 -->
<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useConversations } from '../stores/conversations'
import { NButton, NCheckbox, NInput, NInputNumber, NModal, NPagination, NProgress, NSelect, NSpin, NTag, useDialog, useMessage } from 'naive-ui'
import { BookOpen, CheckCircle2, FileText, FolderOpen, FolderPlus, Plus, RefreshCw, Search, Settings2, Trash2, Upload } from 'lucide-vue-next'
import { api, ApiError, formatBytes, type Page } from '../api/client'
import { addFiles, deleteKnowledge, downloadSource, getKnowledge, knowledgeOptions, listChunks, listDocuments, listKnowledge, removeDocument, retrieve, retryDocument, saveKnowledge, stages, uploadOriginal, type KnowledgeBase, type KnowledgeChunk, type KnowledgeDocument, type KnowledgeInput, type KnowledgeOptions, type RetrievalResult } from '../api/rag'
import { useAuth } from '../stores/auth'
import KnowledgeAccessPanel from '../components/KnowledgeAccessPanel.vue'
import KnowledgeGroupsPanel from '../components/KnowledgeGroupsPanel.vue'
import { canBatchDocument, runDocumentBatch, type BatchAction, type BatchResult } from '../lib/knowledgeBatch'
import { documentExtensions, planKnowledgeUpload, runKnowledgeUpload, uploadFilePath, type UploadResult, type UploadSkip } from '../lib/knowledgeUpload'
const auth = useAuth(), toast = useMessage(), dialog = useDialog(), route = useRoute(), router = useRouter(), chats = useConversations()
const pinnedBase = ref<KnowledgeBase>(), baseSearch = ref(''), appliedBaseSearch = ref(''), documentSearch = ref(''), appliedDocumentSearch = ref(''), documentStatus = ref(''), documentFocus = ref(typeof route.query.doc === 'string' ? route.query.doc : '')
const activeTab = ref<'documents' | 'search'>('documents'), advancedOpen = ref(false), startingChat = ref(false), pickerSearch = ref('')
const hasDocumentFilter = computed(() => !!(appliedDocumentSearch.value || documentStatus.value || documentFocus.value))
const documentStates = [{ label: '全部状态', value: '' }, { label: '已就绪', value: 'ready' }, { label: '处理中', value: 'processing' }, { label: '处理失败', value: 'failed' }]
const accessOpen = ref(false), groupsOpen = ref(false), accessDocument = ref<KnowledgeDocument>()
// 将知识库可见范围转换为用户可以识别的标签。
const visibilityLabel = (value: string) => ({ private: '仅自己', restricted: '指定项目组 / 成员', organization: '组织共享' }[value] || value)
// 打开指定知识库或文档的授权编辑面板，并绑定当前目标。
function openAccess(document?: KnowledgeDocument) { accessDocument.value = document; accessOpen.value = true }
// 共享配置保存后刷新服务端状态，避免继续展示旧权限。
async function accessSaved() { accessOpen.value = false; result.value = undefined; chunkOpen.value = false; await loadBases(); await loadDocs() }
const bases = ref<KnowledgeBase[]>([]), selectedId = ref(''), options = ref<KnowledgeOptions>(), loading = ref(true), error = ref('')
const basePage = ref(1), baseTotal = ref(0), docPage = ref(1), docTotal = ref(0), docs = ref<KnowledgeDocument[]>([]), docsLoading = ref(true), docsError = ref('')
// 优先从当前页查找选中知识库，必要时使用深链接已加载的记录。
const selected = computed(() => bases.value.find(item => item.id === selectedId.value) || (pinnedBase.value?.id === selectedId.value ? pinnedBase.value : undefined))
// 即使选中知识库不在当前页，也保留可显示的选择项。
const baseChoices = computed(() => [...(selected.value && !bases.value.some(row => row.id === selectedId.value) ? [selected.value] : []), ...bases.value].map(row => ({ label: row.name, value: row.id })))
// 管理操作同时要求知识库级管理权和知识写入权限。
const canManage = computed(() => !!selected.value?.can_manage && auth.can('rag:write'))
const checkedDocs = ref<Record<string, KnowledgeDocument>>({}), batchRunning = ref(false), batchStop = ref(false)
const batchProgress = ref({ completed: 0, total: 0 }), batchResult = ref<BatchResult>()
// 汇总跨页选中的文档记录。
const checkedRows = computed(() => Object.values(checkedDocs.value))
// 统计当前文档页已勾选的条目。
const pageChecked = computed(() => docs.value.filter(row => !!checkedDocs.value[row.id]).length)
// 当前页非空且每行都已勾选才显示全选。
const pageAllChecked = computed(() => docs.value.length > 0 && pageChecked.value === docs.value.length)
// 分别统计已选文档中符合重建和重试条件的数量。
const batchCounts = computed(() => ({ reindex: checkedRows.value.filter(row => canBatchDocument('reindex', row)).length, retry: checkedRows.value.filter(row => canBatchDocument('retry', row)).length }))
const batchLabels: Record<BatchAction, string> = { reindex: '重新索引', retry: '重试', remove: '移出' }
// 按批量操作种类和逐项结果生成完成摘要。
const batchSummary = computed(() => {
  const result = batchResult.value
  if (!result) return ''
  const success = result.action === 'remove' ? `已移出 ${result.succeeded.length} 份` : `已提交${batchLabels[result.action]} ${result.succeeded.length} 份`
  return [success, result.failed.length && `${result.failed.length} 份失败`, result.skipped.length && `${result.skipped.length} 份已跳过`, result.unsubmitted.length && `${result.unsubmitted.length} 份未提交`].filter(Boolean).join('，')
})
const formOpen = ref(false), editing = ref<KnowledgeBase>(), saving = ref(false), formError = ref('')
// 为新知识库创建私有可见、带默认分块长度和重叠值的表单。
const blank = (): KnowledgeInput => ({ name: '', description: '', visibility: 'private', embedding_model_id: '', rerank_model_id: null, chunk_size: 900, chunk_overlap: 120 })
const form = ref<KnowledgeInput>(blank())
const input = ref<HTMLInputElement>(), folderInput = ref<HTMLInputElement>(), uploading = ref(false), uploadLabel = ref(''), uploadError = ref('')
const uploadOpen = ref(false), pendingUploads = ref<File[]>([]), skippedUploads = ref<UploadSkip<File>[]>([]), uploadResult = ref<UploadResult<File>>()
const uploadRestricted = ref(false)
const uploadStop = ref(false), uploadProgress = ref({ completed: 0, total: 0 }), uploadSelectionReady = ref(false)
const folderSupported = 'webkitdirectory' in document.createElement('input')
// 优先使用服务端上传大小限制，未加载配置时使用默认上限。
const maxUploadBytes = computed(() => options.value?.max_upload_bytes || 20 * 1024 * 1024)
// 优先采用服务端允许的格式，配置缺失时使用内置扩展名。
const uploadExtensions = computed(() => options.value?.formats.length ? options.value.formats : documentExtensions)
// 上传同时检查知识库管理能力和原始文件读写权限。
const canUpload = computed(() => canManage.value && auth.can('files:read') && auth.can('files:write'))
// 汇总排队、复用及其他上传结果。
const uploadSummary = computed(() => uploadResult.value ? [
  `${uploadResult.value.queued} 份资料已加入处理队列`, uploadResult.value.reused && `${uploadResult.value.reused} 份重复资料已跳过`,
  skippedUploads.value.length && `${skippedUploads.value.length} 份文件已跳过`, uploadResult.value.failed.length && `${uploadResult.value.failed.length} 份未完成`,
  uploadResult.value.unsubmitted.length && `${uploadResult.value.unsubmitted.length} 份未提交`,
].filter(Boolean).join('，') : '')
const pickerOpen = ref(false), files = ref<{ id: string; name: string; status: string; size_bytes: number }[]>([]), picked = ref<string[]>([]), filePage = ref(1), fileTotal = ref(0), filesLoading = ref(false), filesError = ref(''), adding = ref(false)
const appliedPickerSearch = ref(''), addError = ref('')
const query = ref(''), searching = ref(false), searchError = ref(''), result = ref<RetrievalResult>()
const chunkDoc = ref<KnowledgeDocument>(), chunkOpen = ref(false), chunks = ref<KnowledgeChunk[]>([]), chunkPage = ref(1), chunkTotal = ref(0), chunksLoading = ref(false), chunksError = ref('')
let baseEpoch = 0, docEpoch = 0, fileEpoch = 0, searchEpoch = 0, chunkEpoch = 0, disposed = false, timer: ReturnType<typeof setTimeout> | undefined
let selectionEpoch = 0
let confirmation: ReturnType<typeof dialog.warning> | undefined
const currentSelection = (epoch: number) => !disposed && epoch === selectionEpoch
/** 页面的轮询只读取真实状态；离开页面后丢弃所有旧响应。 */
function schedule() { clearTimeout(timer); if (!disposed) /* 仅在页面可见时轮询知识库和文档，随后安排下一次检查。 */ timer = setTimeout(async () => { if (!document.hidden) { await loadBases(false); await loadDocs(false) }; schedule() }, 5000) }
// 按当前搜索条件和分页加载知识库，处理选中项和过期响应。
async function loadBases(show = true) {
  const epoch = ++baseEpoch
  let detailId: string | undefined
  if (show || error.value) loading.value = true
  error.value = ''
  try {
    const data = await listKnowledge(basePage.value, 12, appliedBaseSearch.value)
    if (epoch !== baseEpoch) return
    const wanted = typeof route.query.kb === 'string' ? route.query.kb : selectedId.value || data.items[0]?.id || ''
    // 在列表中查找本次请求要加载的知识库。
    let current = data.items.find(row => row.id === wanted)
    if (!current && wanted) {
      detailId = wanted
      current = await getKnowledge(wanted)
    }
    if (epoch !== baseEpoch) return
    const accessChanged = selected.value && current?.access_version !== selected.value.access_version
    bases.value = data.items; baseTotal.value = data.total; pinnedBase.value = current
    if (current && editing.value?.id === current.id && !current.effective_actions?.includes('kb.update')) formOpen.value = false
    if (wanted !== selectedId.value || accessChanged) await choose(wanted, false)
  } catch (e) {
    if (epoch === baseEpoch) {
      error.value = (e as Error).message
      pinnedBase.value = undefined; bases.value = []; baseTotal.value = 0
      resetDocumentState()
      if (editing.value && e instanceof ApiError && (e.status === 403 || (e.status === 404 && detailId === editing.value.id))) formOpen.value = false
    }
  }
  finally { if (epoch === baseEpoch) loading.value = false }
}
// 加载知识库配置可选的模型等资源，供新建或编辑表单使用。
async function loadOptions() {
  try {
    options.value = await knowledgeOptions()
    if (!editing.value && !form.value.embedding_model_id) {
      // 优先选取默认模型。
      form.value.embedding_model_id = options.value.embedding_models.find(model => model.is_default)?.id || options.value.embedding_models[0]?.id || ''
    }
  } catch (e) { toast.error((e as Error).message) }
}
// 清除依赖当前知识库的操作与结果。目录暂时不可读时，表单草稿仍能保留。
function resetDocumentState() {
  selectionEpoch++
  baseEpoch++; docEpoch++; chunkEpoch++; fileEpoch++
  loading.value = false; docsLoading.value = true; docsError.value = ''
  confirmation?.destroy(); confirmation = undefined
  query.value = ''; chunkOpen.value = false; chunkDoc.value = undefined; chunks.value = []
  pickerOpen.value = false; picked.value = []; files.value = []; adding.value = false
  accessOpen.value = false; accessDocument.value = undefined
  pendingUploads.value = []; batchRunning.value = false; uploading.value = false; startingChat.value = false
  checkedDocs.value = {}; batchResult.value = undefined; uploadResult.value = undefined; skippedUploads.value = []; uploadOpen.value = false
  docPage.value = 1; docs.value = []; docTotal.value = 0; result.value = undefined; searchEpoch++; searching.value = false; searchError.value = ''; uploadError.value = ''
  documentSearch.value = ''; appliedDocumentSearch.value = ''; documentStatus.value = ''; activeTab.value = 'documents'
}
// 深链接和新建保存也经由此处切库，使旧确认和迟到响应失效。
async function choose(id: string, updateRoute = true) {
  if (updateRoute && (batchRunning.value || uploading.value)) return
  if ((editing.value && editing.value.id !== id) || (saving.value && selectedId.value && selectedId.value !== id)) formOpen.value = false
  resetDocumentState()
  selectedId.value = id
  const epoch = selectionEpoch
  if (updateRoute) { documentFocus.value = ''; await router.replace({ query: { ...route.query, kb: id || undefined, doc: undefined } }) }
  else if (id && route.query.kb !== id) await router.replace({ query: { ...route.query, kb: id } })
  if (currentSelection(epoch)) await loadDocs()
}
// 应用知识库搜索条件并从第一页刷新目录。
function filterBases() { appliedBaseSearch.value = baseSearch.value.trim(); basePage.value = 1; void loadBases() }
function clearBaseFilter() { baseSearch.value = ''; filterBases() }
// 应用当前库的文档筛选条件，重置分页后重新读取文档。
function filterDocuments(status?: string) {
  if (typeof status === 'string') documentStatus.value = status
  appliedDocumentSearch.value = documentSearch.value.trim(); docPage.value = 1; checkedDocs.value = {}; activeTab.value = 'documents'
  void loadDocs()
}
// 名称、状态和深链接均可限定文档列表，目录筛选独立保留。
function clearDocumentFilters() {
  documentSearch.value = ''
  if (documentFocus.value) {
    documentFocus.value = ''
    void router.replace({ query: { ...route.query, doc: undefined } })
  }
  filterDocuments('')
}
// 以当前知识库作为检索范围进入工作台提问。
async function startChat() {
  if (!selected.value || startingChat.value) return
  const epoch = selectionEpoch
  startingChat.value = true
  try { const item = await chats.create(undefined, undefined, 'ask', [selected.value.id]); if (currentSelection(epoch)) await router.push(`/chat/${item.id}`) }
  catch (e) { if (currentSelection(epoch)) toast.error((e as Error).message) } finally { if (currentSelection(epoch)) startingChat.value = false }
}
// 深链接变化时按最新目标定位知识库和文档。
watch(() => [route.query.kb, route.query.doc], () => {
  const id = typeof route.query.kb === 'string' ? route.query.kb : ''
  const doc = typeof route.query.doc === 'string' ? route.query.doc : ''
  if (id && id !== selectedId.value) { documentFocus.value = doc; void choose(id, false); void loadBases() }
  else if (doc !== documentFocus.value) { documentFocus.value = doc; docPage.value = 1; void loadDocs() }
})
// 按当前知识库及分页条件读取文档，仅在请求仍匹配当前选择时提交结果。
async function loadDocs(show = true) {
  const id = selectedId.value, epoch = ++docEpoch, requestedPage = docPage.value
  if (!id) return
  if (show || docsError.value) docsLoading.value = true
  docsError.value = ''
  try {
    const data = await listDocuments(id, requestedPage, { q: appliedDocumentSearch.value, status: documentStatus.value, documentId: documentFocus.value })
    if (epoch !== docEpoch || id !== selectedId.value) return
    if (data.items.some(row => row.knowledge_base_id !== id)) {
      docsError.value = '文档列表与当前知识库不一致，请刷新后再试'
      docs.value = []; docTotal.value = 0; checkedDocs.value = {}
      return
    }
    docTotal.value = data.total
    const lastPage = Math.max(1, Math.ceil(data.total / 20))
    // 重试或删除会让当前筛选集合缩小；重新读取最后有效页，不保留空的越界页。
    if (requestedPage > lastPage) { docPage.value = lastPage; await loadDocs(show); return }
    docs.value = data.items
    for (const row of data.items) if (checkedDocs.value[row.id]) checkedDocs.value[row.id] = row
  }
  catch (e) { if (epoch === docEpoch) docsError.value = (e as Error).message }
  finally { if (epoch === docEpoch) docsLoading.value = false }
}
// 按创建或编辑模式填充知识库表单，保留现有配置以供修改。
function openForm(current?: KnowledgeBase) { editing.value = current; form.value = current ? { name: current.name, description: current.description, visibility: current.visibility, embedding_model_id: current.embedding_model_id, rerank_model_id: current.rerank_model_id, chunk_size: current.chunk_size, chunk_overlap: current.chunk_overlap } : blank(); formError.value = ''; advancedOpen.value = !!current; formOpen.value = true; void loadOptions() }
// 提交经过校验的知识库配置，成功后刷新目录和当前选中项。
async function save() {
  if (saving.value) return
  if (!form.value.name.trim() || !form.value.embedding_model_id) { formError.value = '请填写名称并选择嵌入模型'; return }
  if (!form.value.chunk_size || form.value.chunk_overlap == null || form.value.chunk_overlap >= form.value.chunk_size / 2) { formError.value = '重叠长度应小于分块长度的一半'; return }
  saving.value = true; formError.value = ''
  const submitted = form.value, previous = editing.value
  const currentForm = () => !disposed && formOpen.value && form.value === submitted
  try {
    const row = await saveKnowledge(submitted, previous)
    if (!currentForm()) return
    formOpen.value = false
    pinnedBase.value = row
    if (!previous) {
      basePage.value = 1
      await choose(row.id)
    } else {
      await loadDocs()
    }
    await loadBases()
    toast.success(previous ? '设置已保存，已有文档可重新索引' : '知识库已创建')
  } catch (e) { if (currentForm()) formError.value = (e as Error).message }
  finally { saving.value = false }
}
// 经确认后删除指定知识库，并重新选取仍可访问的列表项。
function removeBase(row: KnowledgeBase) {
  const epoch = selectionEpoch
  confirmation = dialog.warning({
    title: '删除知识库？', content: `删除“${row.name}”及其索引。文件空间中的原件保留。`, positiveText: '删除', negativeText: '取消',
    onPositiveClick: async () => {
      if (!currentSelection(epoch) || selected.value?.id !== row.id || !selected.value.is_owner) return
      try {
        await deleteKnowledge(row.id)
        if (!currentSelection(epoch)) return
        pinnedBase.value = undefined
        if (bases.value.length === 1 && basePage.value > 1) basePage.value--
        await choose('')
        await loadBases()
      } catch (e) { if (currentSelection(epoch)) { toast.error((e as Error).message); return false } }
    },
  })
}
/** 原生选择只读取用户选中的File，预览相对路径但不提交本机目录路径。 */
function openUpload(folder = false) {
  if (!canUpload.value || uploading.value || batchRunning.value) return
  pendingUploads.value = []; skippedUploads.value = []; uploadResult.value = undefined; uploadSelectionReady.value = false; uploadOpen.value = true; uploadRestricted.value = false
  if (folder && folderSupported) folderInput.value?.click()
}
// 整理所选文件或文件夹，按大小与格式列出可上传和跳过的文档。
function prepareUpload(event: Event) {
  const target = event.target as HTMLInputElement, incoming = Array.from(target.files || [])
  target.value = ''
  if (uploading.value || batchRunning.value || !canUpload.value) return
  const plan = planKnowledgeUpload(incoming, maxUploadBytes.value, uploadExtensions.value)
  pendingUploads.value = plan.accepted; skippedUploads.value = plan.skipped
  uploadSelectionReady.value = true; uploadOpen.value = true
}
// 按上传计划逐项保存原件并提交入库，跟踪已完成、失败、跳过及中止状态。
async function upload() {
  const id = selectedId.value, epoch = selectionEpoch, incoming = [...pendingUploads.value]
  const restricted = uploadRestricted.value
  if (!incoming.length || uploading.value || batchRunning.value || !canUpload.value || !id) return
  uploadOpen.value = false; pendingUploads.value = []; uploading.value = true; uploadError.value = ''; uploadResult.value = undefined; uploadStop.value = false
  uploadProgress.value = { completed: 0, total: incoming.length }
  // 上传期间重新检查页面、知识库标识与权限，避免将后续文件提交到已离开的范围。
  const valid = () => currentSelection(epoch) && canUpload.value
  try {
    const outcome = await runKnowledgeUpload(incoming, {
      // 按本次操作固定的知识库及大小上限上传原文件。
      upload: file => uploadOriginal(file, maxUploadBytes.value, id), /* 将已上传文件排入当前知识库，并带上初始限制。 */ enqueue: original => addFiles(id, [original.id], restricted),
      // 只向仍有效的上传操作回写已完成数量和路径。
      progress: (completed, total, path) => { if (valid()) { uploadProgress.value = { completed, total }; uploadLabel.value = path } },
      // 会话范围仍有效且用户未停止时才继续处理下一文件。
      shouldContinue: () => valid() && !uploadStop.value, canEnqueue: valid,
      // 身份、权限或队列限制等阻断性错误会终止后续上传。
      stopOnError: error => error instanceof ApiError && ([401, 403].includes(error.status) || ['SESSION_CHANGED', 'KNOWLEDGE_QUEUE_FULL'].includes(error.code)),
    })
    if (!valid()) return
    uploadResult.value = outcome
    if (outcome.failed.length || outcome.unsubmitted.length || skippedUploads.value.length) toast.warning(uploadSummary.value)
    else reportAdded(outcome.queued, outcome.reused)
  } catch (e) { if (valid()) uploadError.value = (e as Error).message }
  finally { if (currentSelection(epoch)) { uploading.value = false; uploadLabel.value = ''; await loadDocs(); await loadBases(false) } }
}
// 读取可添加到知识库的个人原件，供文件选择器分页显示。
async function loadFiles() {
  const epoch = ++fileEpoch
  filesLoading.value = true
  files.value = []
  fileTotal.value = 0
  filesError.value = ''
  addError.value = ''
  try {
    const data = await api<Page<(typeof files.value)[number]>>(`/files?page=${filePage.value}&q=${encodeURIComponent(appliedPickerSearch.value)}`)
    if (epoch === fileEpoch) {
      files.value = data.items
      fileTotal.value = data.total
    }
  } catch (e) {
    if (epoch !== fileEpoch) return
    picked.value = []
    filesError.value = (e as Error).message
  } finally {
    if (epoch === fileEpoch) filesLoading.value = false
  }
}
function filterFiles() {
  appliedPickerSearch.value = pickerSearch.value.trim()
  picked.value = []
  filePage.value = 1
  void loadFiles()
}
// 打开已有文件选择器并加载当前可用的文件。
function openFiles() { pickerSearch.value = ''; pickerOpen.value = true; filterFiles() }
// 在选择集合中切换单个文件，以便一次提交多个原件。
function toggleFile(id: string, checked: boolean) { /* 移除取消选择的文件标识。 */ picked.value = checked ? [...picked.value, id] : picked.value.filter(value => value !== id) }
/** 区分新提交与已有内容，重复加入不显示正在重新处理。 */
function reportAdded(queued: number, reused: number) { toast.success(reused ? (queued ? `${queued} 份资料已加入处理队列，${reused} 份重复资料已跳过` : `${reused} 份资料已存在，已跳过重复处理`) : `${queued} 份资料已加入处理队列`) }
// 将勾选的文件标识提交到当前知识库，显示入队结果并刷新文档列表。
async function addSelected() {
  const id = selectedId.value, epoch = selectionEpoch, fileIds = [...picked.value]
  if (adding.value || filesLoading.value || filesError.value || !canManage.value || !fileIds.length) return
  addError.value = ''
  adding.value = true
  try {
    const result = await addFiles(id, fileIds)
    if (!currentSelection(epoch)) return
    pickerOpen.value = false
    reportAdded(result.queued_count ?? fileIds.length, result.reused_count ?? 0)
    await loadDocs(); await loadBases(false)
  } catch (e) { if (currentSelection(epoch)) addError.value = (e as Error).message }
  finally { if (currentSelection(epoch)) adding.value = false }
}
// 为选中的失败文档提交重建请求，成功后刷新任务状态。
async function retry(row: KnowledgeDocument) { try { await retryDocument(row.id); await loadDocs(); await loadBases(false) } catch (e) { toast.error((e as Error).message) } }
// 用户确认后移除库内文档并刷新列表，同时处理删除后为空的分页。
function removeDoc(row: KnowledgeDocument) {
  const epoch = selectionEpoch
  confirmation = dialog.warning({
    title: '移出知识库？', content: `移除“${row.name}”的知识索引，保留原件。`, positiveText: '移出', negativeText: '取消',
    onPositiveClick: async () => {
      if (!currentSelection(epoch) || row.knowledge_base_id !== selectedId.value) return
      try {
        await removeDocument(row.id)
        if (!currentSelection(epoch)) return
        delete checkedDocs.value[row.id]; await loadDocs(); await loadBases(false)
      } catch (e) { if (currentSelection(epoch)) { toast.error((e as Error).message); return false } }
    },
  })
}
/** 当前页全选只更改当前页，其他分页的选择保留。 */
function checkPage(checked: boolean) { if (batchRunning.value || !canManage.value) return; for (const row of docs.value) checkDocument(row, checked) }
// 按文档标识更新批量操作的勾选集合。
function checkDocument(row: KnowledgeDocument, checked: boolean) { if (row.knowledge_base_id !== selectedId.value || batchRunning.value || !canManage.value) return; if (checked) checkedDocs.value[row.id] = row; else delete checkedDocs.value[row.id] }
// 仅在没有批量操作执行时清空选中的文档。
function clearChecked() { if (!batchRunning.value) checkedDocs.value = {} }
/** 确认框冻结目标库和文档快照，避免后续页面变化把动作发送到新选择。 */
function requestBatch(action: BatchAction) {
  if (batchRunning.value || uploading.value || !canManage.value) return
  // 按具体操作统计当前可执行的文档。
  const epoch = selectionEpoch, id = selectedId.value, rows = [...checkedRows.value]
  if (rows.some(row => row.knowledge_base_id !== id)) {
    clearChecked()
    toast.warning('文档所属知识库已变化，请重新选择')
    return
  }
  const count = rows.filter(row => canBatchDocument(action, row)).length
  if (!count) return
  // 用户确认后再次检查页面、当前库和权限，仍匹配才实际启动批量操作。
  const start = () => { if (currentSelection(epoch) && selected.value?.id === id && canManage.value && !batchRunning.value) void executeBatch(action, epoch, rows) }
  if (action === 'retry') { start(); return }
  confirmation = dialog.warning({
    title: action === 'remove' ? `移出选中的 ${count} 份文档？` : `重新索引 ${count} 份文档？`,
    content: action === 'remove' ? '移出后这些资料不再参与知识检索，已有回答的相关引用可能不可用。文件空间中的原件保留。' : '将按知识库当前设置重新解析并生成向量；处理中的文档和不可用原件会跳过，重建期间保留可用旧版本。',
    positiveText: action === 'remove' ? '确认移出' : '确认重新索引', negativeText: '取消',
    onPositiveClick: start,
  })
}
/** 每项由原接口独立鉴权，成功取消选择，失败保留；离页或停止后不继续发送。 */
async function executeBatch(action: BatchAction, epoch: number, rows: KnowledgeDocument[]) {
  batchRunning.value = true; batchStop.value = false; batchResult.value = undefined
  try {
    const outcome = await runDocumentBatch(action, rows,
      // 按批量操作类型选择移除或重新排队。
      row => action === 'remove' ? removeDocument(row.id) : retryDocument(row.id),
      // 页面仍在展示原知识库时才回写批量进度。
      (completed, total) => { if (currentSelection(epoch)) batchProgress.value = { completed, total } },
      // 页面有效、目标未变且仍有管理权限时才能继续处理。
      () => currentSelection(epoch) && !batchStop.value && canManage.value)
    if (!currentSelection(epoch)) return
    batchResult.value = outcome
    for (const row of outcome.succeeded) delete checkedDocs.value[row.id]
    if (outcome.failed.length) toast.warning('部分操作未完成，失败项已保留选中')
    else toast.success(batchSummary.value)
    if (action === 'remove') docPage.value = Math.max(1, Math.min(docPage.value, Math.ceil((docTotal.value - outcome.succeeded.length) / 20)))
    await loadDocs(); await loadBases(false)
  } finally { if (currentSelection(epoch)) batchRunning.value = false }
}
// 打开指定文档的分块预览，重置旧内容与页码后加载其已发布片段。
async function inspect(row: KnowledgeDocument) { chunks.value = []; chunkTotal.value = 0; chunkDoc.value = row; chunkPage.value = 1; chunkOpen.value = true; await loadChunkPage() }
// 按当前文档和页码读取分块，并忽略切换文档之前的响应。
async function loadChunkPage() { const epoch = ++chunkEpoch, id = chunkDoc.value?.id; if (!id) return; chunksLoading.value = true; chunksError.value = ''; try { const data = await listChunks(id, chunkPage.value); if (epoch === chunkEpoch) { chunks.value = data.items; chunkTotal.value = data.total } } catch (e) { if (epoch === chunkEpoch) chunksError.value = (e as Error).message } finally { if (epoch === chunkEpoch) chunksLoading.value = false } }
// 在选中的知识范围内执行检索，展示命中片段及诊断信息。
async function search() {
  const epoch = ++searchEpoch, id = selectedId.value; if (!query.value.trim() || !id) return
  searching.value = true; searchError.value = ''; result.value = undefined
  try { const data = await retrieve({ query: query.value, knowledge_base_ids: [id], limit: 6 }); if (epoch === searchEpoch && id === selectedId.value) result.value = data }
  catch (e) { if (epoch === searchEpoch) searchError.value = (e as Error).message } finally { if (epoch === searchEpoch) searching.value = false }
}
// 通过受权下载接口获取知识原件，避免直接暴露对象存储地址。
async function download(row: { id: string; name: string }) { try { await downloadSource(row.id, row.name) } catch (e) { toast.error((e as Error).message) } }
// 同时加载知识库与配置，然后启动轮询。
onMounted(async () => { await Promise.all([loadBases(), loadOptions()]); schedule() })
// 卸载时取消轮询，并使各类在途查询与批量操作失效。
onUnmounted(() => { disposed = true; confirmation?.destroy(); clearTimeout(timer); baseEpoch++; docEpoch++; fileEpoch++; searchEpoch++; chunkEpoch++ })
</script>

<template>
  <section class="content-page knowledge-page">
    <div class="page-heading"><div><h1>知识库</h1><p>将项目资料转为可检索、可引用的工作依据。</p></div><div class="row-actions"><NButton :disabled="batchRunning || uploading" @click="loadBases(); loadDocs(); loadOptions()"><template #icon><RefreshCw :size="16" /></template>刷新</NButton><NButton v-if="auth.can('groups:manage')" @click="groupsOpen = true">项目组管理</NButton><NButton v-if="auth.can('rag:write')" type="primary" :disabled="batchRunning || uploading" @click="openForm()"><template #icon><Plus :size="16" /></template>新建知识库</NButton></div></div>
    <div class="notice-strip knowledge-service-note"><BookOpen :size="17" /><span>文件原件统一保存在文件空间 · 支持文档、表格与扫描件 · 检索内容遵循知识库可见范围</span><NTag v-if="options" size="small" :bordered="false" :type="options.worker_online ? 'success' : 'warning'">{{ options.worker_online ? '处理服务在线' : '处理服务离线，任务将排队' }}</NTag></div>
    <p v-if="error" class="inline-error" role="alert">{{ error }}</p>
    <NSpin :show="loading"><div class="knowledge-layout">
      <aside class="data-panel knowledge-directory" aria-label="知识库目录"><form class="knowledge-directory-search" @submit.prevent="filterBases"><NInput v-model:value="baseSearch" clearable placeholder="搜索知识库" :maxlength="200" :input-props="{ 'aria-label': '搜索知识库' }" /><NButton attr-type="submit" aria-label="查找知识库"><Search :size="16" /></NButton></form><NSelect class="knowledge-mobile-select" :value="selectedId || null" :options="baseChoices" placeholder="选择知识库" aria-label="当前知识库" :disabled="batchRunning || uploading" @update:value="choose" /><div class="panel-toolbar"><strong>我的可用知识库</strong><span>{{ baseTotal }}</span></div><button v-for="kb in bases" :key="kb.id" type="button" class="knowledge-choice" :class="{ active: selectedId === kb.id }" :aria-pressed="selectedId === kb.id" :disabled="batchRunning || uploading" @click="choose(kb.id)"><BookOpen :size="20" /><span><strong>{{ kb.name }}</strong><small>{{ visibilityLabel(kb.visibility) }} · {{ kb.ready_count }}/{{ kb.document_count }} 份就绪</small></span><CheckCircle2 v-if="selectedId === kb.id" :size="16" /></button>
        <div v-if="!bases.length && !baseTotal && !loading && !error" class="knowledge-empty">
          <template v-if="appliedBaseSearch"><p>没有匹配的知识库</p><NButton @click="clearBaseFilter">清除筛选</NButton></template>
          <template v-else>还没有可用知识库。创建知识库并加入资料后，即可在 Ask 对话中选择。</template>
        </div>
        <NPagination v-if="baseTotal > 12" v-model:page="basePage" :item-count="baseTotal" :page-size="12" simple @update:page="loadBases()" /></aside>
      <div v-if="selected" class="knowledge-main">
        <div class="data-panel knowledge-summary"><div class="knowledge-summary-heading"><div class="knowledge-title"><h2 :key="selected.id">{{ selected.name }}</h2><NTag size="small" :bordered="false">{{ visibilityLabel(selected.visibility) }}</NTag><NTag v-if="!selected.can_manage" size="small" :bordered="false">只读</NTag></div><p>{{ selected.description || '为 Ask 问答提供资料依据。' }}</p></div><div class="row-actions"><NButton v-if="auth.can('chat:use')" type="primary" :loading="startingChat" :disabled="!selected.ready_count" @click="startChat">基于此库提问</NButton><NButton v-if="selected.effective_actions?.includes('acl.manage')" size="small" @click="openAccess()">共享与权限</NButton><NButton v-if="selected.effective_actions?.includes('kb.update')" size="small" aria-label="知识库设置" :disabled="batchRunning || uploading" @click="openForm(selected)"><Settings2 :size="16" /></NButton><NButton v-if="selected.is_owner" size="small" aria-label="删除知识库" :disabled="batchRunning || uploading" @click="removeBase(selected)"><Trash2 :size="16" /></NButton></div><dl class="knowledge-stats" aria-label="知识库统计">
          <div class="knowledge-stat"><dt>文档</dt><dd>{{ selected.document_count.toLocaleString('zh-CN') }}<small>份</small></dd></div>
          <div class="knowledge-stat"><dt>已就绪</dt><dd>{{ selected.ready_count.toLocaleString('zh-CN') }}<small>份</small></dd></div>
          <div class="knowledge-stat"><dt>处理中</dt><dd><button type="button" @click="filterDocuments('processing')" aria-label="查看处理中的文档">{{ selected.processing_count.toLocaleString('zh-CN') }}</button><small>份</small></dd></div>
          <div class="knowledge-stat" :class="{ 'knowledge-stat-error': selected.failed_count > 0 }"><dt>失败</dt><dd><button type="button" @click="filterDocuments('failed')" aria-label="查看处理失败的文档">{{ selected.failed_count?.toLocaleString('zh-CN') ?? '—' }}</button><small>份</small></dd></div>
        </dl><details class="knowledge-stat-note"><summary>更多统计与处理设置</summary><span>已发布 {{ selected.chunk_count?.toLocaleString('zh-CN') ?? '—' }} 个片段 · 原件 {{ selected.total_size_bytes == null ? '—' : formatBytes(selected.total_size_bytes) }} · 分块 {{ selected.chunk_size }} 字 / 重叠 {{ selected.chunk_overlap }} 字。重建中的旧版本仍计入已就绪。</span></details></div>
        <div class="knowledge-content-tabs" role="tablist" aria-label="知识库内容"><button id="knowledge-doc-tab" role="tab" :aria-selected="activeTab === 'documents'" aria-controls="knowledge-doc-panel" @click="activeTab = 'documents'">知识文档</button><button id="knowledge-search-tab" role="tab" :aria-selected="activeTab === 'search'" aria-controls="knowledge-search-panel" @click="activeTab = 'search'">检索验证</button></div>
        <div v-show="activeTab === 'documents'" id="knowledge-doc-panel" role="tabpanel" aria-labelledby="knowledge-doc-tab" class="data-panel knowledge-documents">
          <form class="knowledge-document-filters" @submit.prevent="filterDocuments()"><NInput v-model:value="documentSearch" clearable placeholder="搜索文档名称" :maxlength="200" :input-props="{ 'aria-label': '搜索知识文档名称' }" /><NSelect v-model:value="documentStatus" :options="documentStates" aria-label="知识文档状态" @update:value="filterDocuments" /><NButton attr-type="submit">搜索</NButton></form>
          <p v-if="documentFocus" class="knowledge-hint">当前按文件关联的文档筛选。<NButton text @click="clearDocumentFilters">查看库内全部文档</NButton></p>

          <div class="panel-toolbar">
            <strong>知识文档 <span class="count-badge">{{ docTotal }}</span></strong>
            <div v-if="canManage" class="row-actions knowledge-upload-actions">
              <NButton v-if="auth.can('files:read')" size="small" :disabled="uploading || batchRunning" @click="openFiles"><template #icon><FolderPlus :size="15" /></template>从文件空间加入</NButton>
              <NButton v-if="canUpload" size="small" :disabled="uploading || batchRunning || !folderSupported" :title="folderSupported ? '选择整个文件夹，包含子文件夹中的资料' : '当前浏览器不支持文件夹选择，请使用选择文件'" @click="openUpload(true)"><template #icon><FolderOpen :size="15" /></template>上传文件夹</NButton>
              <NButton v-if="canUpload" type="primary" size="small" :loading="uploading" :disabled="batchRunning || uploading" @click="openUpload()"><template #icon><Upload :size="15" /></template>上传并处理</NButton>
              <input ref="input" type="file" multiple class="sr-only" :accept="uploadExtensions.join(',')" aria-label="上传知识文档" @change="prepareUpload" />
              <input ref="folderInput" type="file" multiple webkitdirectory class="sr-only" :accept="uploadExtensions.join(',')" aria-label="上传知识文件夹" @change="prepareUpload" />
            </div>
          </div>
          <div v-if="canManage" v-show="checkedRows.length || batchRunning || batchResult" class="knowledge-batch" role="region" aria-label="文档批量操作">
            <div class="knowledge-batch-selection">
              <strong>已选 {{ checkedRows.length }} 份</strong>
              <span>{{ checkedRows.length ? '跨页保留选择' : '勾选文档后批量操作' }}</span>
              <NButton text size="small" :disabled="!checkedRows.length || batchRunning" @click="clearChecked">清空选择</NButton>
            </div>
            <div v-show="checkedRows.length" class="knowledge-batch-actions">
              <NButton size="small" :disabled="!batchCounts.reindex || batchRunning || uploading" @click="requestBatch('reindex')"><template #icon><RefreshCw :size="14" /></template>批量重新索引</NButton>
              <NButton size="small" :disabled="!batchCounts.retry || batchRunning || uploading" @click="requestBatch('retry')">重试失败项<template v-if="batchCounts.retry">（{{ batchCounts.retry }}）</template></NButton>
              <NButton size="small" type="error" secondary :disabled="!checkedRows.length || batchRunning || uploading" @click="requestBatch('remove')"><template #icon><Trash2 :size="14" /></template>批量移出</NButton>
            </div>
            <div v-if="batchRunning" class="knowledge-batch-progress" role="status" aria-live="polite">
              <span>{{ batchStop ? '正在停止提交' : '正在提交批量操作' }} · {{ batchProgress.completed }}/{{ batchProgress.total }}</span>
              <NProgress type="line" :percentage="batchProgress.total ? Math.round(batchProgress.completed / batchProgress.total * 100) : 0" :show-indicator="false" />
              <NButton text size="small" :disabled="batchStop" @click="batchStop = true">停止提交</NButton>
              <small>已提交的后台任务继续运行。</small>
            </div>
          </div>
          <div v-if="batchResult" class="knowledge-batch-result" role="status">
            <p>{{ batchSummary }}<template v-if="batchResult.failed.length">；失败项已保留选中，可再次操作。</template></p>
            <details v-if="batchResult.failed.length" open><summary>查看失败原因</summary><ul><li v-for="item in batchResult.failed" :key="item.document.id"><strong>{{ item.document.name }}</strong>：{{ item.message }}</li></ul></details>
          </div>
          <div v-if="uploading" class="knowledge-upload-progress" role="status" aria-live="polite">
            <div><strong>{{ uploadStop ? '当前文件完成后停止' : '正在上传资料' }} · {{ uploadProgress.completed }}/{{ uploadProgress.total }}</strong><NButton text size="small" :disabled="uploadStop" @click="uploadStop = true">停止上传</NButton></div>
            <NProgress type="line" :percentage="uploadProgress.total ? Math.round(uploadProgress.completed / uploadProgress.total * 100) : 0" :show-indicator="false" />
            <span>{{ uploadLabel }}</span>
          </div>
          <div v-if="uploadResult" class="knowledge-upload-result" role="status">
            <p>{{ uploadSummary }}</p>
            <details v-if="uploadResult.failed.length" open><summary>查看未完成项</summary><ul><li v-for="item in uploadResult.failed.slice(0, 50)" :key="uploadFilePath(item.file)"><strong>{{ uploadFilePath(item.file) }}</strong>：{{ item.message }}</li></ul><small v-if="uploadResult.failed.length > 50">仅显示前50项，共{{ uploadResult.failed.length }}项。</small></details>
            <details v-if="skippedUploads.length"><summary>查看跳过项（{{ skippedUploads.length }}）</summary><ul><li v-for="(item, index) in skippedUploads.slice(0, 50)" :key="index">{{ uploadFilePath(item.file) }}：{{ item.reason }}</li></ul><small v-if="skippedUploads.length > 50">仅显示前50项。</small></details>
          </div>
          <p v-if="uploadError" class="inline-error" role="alert">{{ uploadError }}</p>
          <p v-if="docsError" class="inline-error" role="alert">{{ docsError }}</p>
          <NSpin :show="docsLoading">
            <div class="table-scroll"><table>
              <thead><tr><th v-if="canManage" class="knowledge-select-cell"><NCheckbox aria-label="全选当前页文档" :checked="pageAllChecked" :indeterminate="pageChecked > 0 && !pageAllChecked" :disabled="!docs.length || batchRunning || docsLoading" @update:checked="checkPage" /></th><th>文档</th><th>处理状态</th><th>片段 / 版本</th><th class="align-right">操作</th></tr></thead>
              <tbody><tr v-for="row in docs" :key="row.id" :class="{ 'knowledge-row-selected': canManage && !!checkedDocs[row.id] }">
                <td v-if="canManage" class="knowledge-select-cell"><NCheckbox :aria-label="`选择文档 ${row.name}`" :checked="!!checkedDocs[row.id]" :disabled="batchRunning || docsLoading" @update:checked="checkDocument(row, $event)" /></td>
                <td><span class="file-name"><FileText :size="19" /><span>{{ row.name }}<small class="knowledge-file-meta">{{ formatBytes(row.size_bytes) }}</small></span></span></td>
                <td><NTag size="small" :bordered="false" :type="row.file_status !== 'ready' || row.status === 'failed' ? 'error' : row.status === 'ready' ? 'success' : 'info'">{{ row.file_status !== 'ready' ? '原件不可用' : stages[row.stage] || row.stage }}</NTag><small v-if="row.progress?.total && row.status === 'running'" class="knowledge-file-meta">{{ row.progress.completed }}/{{ row.progress.total }}</small><small v-if="row.error_message" class="inline-error">{{ row.error_message }}</small></td>
                <td>{{ row.chunk_count }} 片段<small class="knowledge-file-meta">{{ row.active_version ? `可用 v${row.active_version}` : '尚未发布' }}<template v-if="row.version > row.active_version"> · 目标 v{{ row.version }}</template></small></td>
                <td><div class="row-actions justify-end"><NButton v-if="row.effective_actions?.includes('doc.preview')" text size="small" :disabled="!row.active_version || row.file_status !== 'ready'" @click="inspect(row)">片段</NButton><NButton v-if="selected.effective_actions?.includes('acl.manage')" text size="small" @click="openAccess(row)">文档权限</NButton><NButton v-if="row.effective_actions?.includes('doc.download')" text size="small" :disabled="row.file_status !== 'ready'" @click="download(row)">原件</NButton><NButton v-if="row.effective_actions?.includes('doc.update')" text size="small" :disabled="batchRunning || ['queued', 'running'].includes(row.status) || row.file_status !== 'ready'" @click="retry(row)">{{ row.status === 'failed' ? '重试' : '重新索引' }}</NButton><NButton v-if="row.effective_actions?.includes('doc.remove')" text size="small" type="error" :disabled="batchRunning || uploading" @click="removeDoc(row)">移出</NButton></div></td>
              </tr></tbody>
            </table></div>
            <div v-if="!docs.length && !docTotal && !docsLoading && !docsError" class="empty-state">
              <FileText :size="32" />
              <template v-if="hasDocumentFilter"><h3>没有匹配的文档</h3><NButton @click="clearDocumentFilters">清除筛选</NButton></template>
              <template v-else><h3>加入第一份知识资料</h3><p>上传新文件，或引用文件空间中已有的原件。</p></template>
            </div>
          </NSpin>
          <div class="table-footer"><span>{{ canManage ? '表头复选框全选当前页，可跨页选择；处理中与原件不可用项会跳过重建。' : '上传成功后在后台解析；重建期间保留可用旧版本。' }}</span><NPagination v-model:page="docPage" :item-count="docTotal" :page-size="20" simple :disabled="docsLoading" @update:page="loadDocs()" /></div>
        </div>
        <div v-show="activeTab === 'search'" id="knowledge-search-panel" role="tabpanel" aria-labelledby="knowledge-search-tab" class="data-panel knowledge-search"><div class="panel-toolbar"><strong><Search :size="16" /> 检索验证</strong><span>检查资料命中与来源</span></div><form class="row-actions" @submit.prevent="search"><NInput v-model:value="query" placeholder="例如：救生设备应多久检查一次？" :maxlength="2000" :input-props="{ 'aria-label': '检索知识库内容' }" /><NButton attr-type="submit" type="primary" :loading="searching" :disabled="!query.trim()">检索</NButton></form><p v-if="searchError" class="inline-error" role="alert">{{ searchError }}</p><template v-if="result"><p class="knowledge-hint">{{ result.citations.length }} 个片段 · {{ result.diagnostics.duration_ms }} ms · {{ result.diagnostics.degraded ? '部分检索服务降级，已保留可用结果' : '混合检索已完成' }}</p><p v-if="result.diagnostics.warnings.length" class="knowledge-hint">{{ result.diagnostics.warnings.join(' · ') }}</p><p v-if="!result.citations.length" class="knowledge-empty">没有找到相关片段。请检查文档是否处理完成，或调整问题关键词。</p><details v-for="source in result.citations" :key="source.chunk_id" class="knowledge-evidence"><summary>[{{ source.n }}] {{ source.filename }} <small>{{ source.locator }} · v{{ source.document_version }} · {{ source.channels.join(' + ') }}</small></summary><p>{{ source.text }}</p><NButton v-if="source.can_download !== false" text size="small" @click="download({ id: source.document_id, name: source.filename })">下载原件</NButton></details></template></div>
      </div>
      <div v-else-if="!loading && !error && !appliedBaseSearch && !baseTotal" class="data-panel empty-state">
        <BookOpen :size="40" /><h3>让项目资料参与回答</h3>
        <p>建立知识库，上传规范、报告或表格，再到 Ask 对话选择使用。</p>
        <NButton v-if="auth.can('rag:write')" type="primary" @click="openForm()">新建知识库</NButton>
      </div>
    </div></NSpin>
    <NModal v-model:show="uploadOpen" preset="card" title="添加知识文档" class="knowledge-modal knowledge-upload-modal">
      <div class="knowledge-upload-intro"><span class="knowledge-upload-symbol"><Upload :size="30" :stroke-width="1.5" /></span><h3>将资料加入「{{ selected?.name }}」</h3><p>选择一个或多个文件，也可以上传整个文件夹。</p><div class="knowledge-upload-choices"><NButton type="primary" @click="input?.click()"><template #icon><FileText :size="17" /></template>选择文件</NButton><NButton :disabled="!folderSupported" @click="folderInput?.click()"><template #icon><FolderOpen :size="17" /></template>选择文件夹</NButton></div><small>文件夹包含子目录中的资料；单个文件最大 {{ formatBytes(maxUploadBytes) }}。</small><small v-if="!folderSupported">当前浏览器不支持文件夹选择，可使用“选择文件”多选资料。</small></div>
      <p class="knowledge-upload-formats">支持 {{ uploadExtensions.map(/* 去掉扩展名开头的点并用大写显示。 */ extension => extension.slice(1).toUpperCase()).join('、') }}</p>
      <div v-if="uploadSelectionReady" class="knowledge-upload-preview">
        <div class="knowledge-upload-preview-heading"><strong>待上传 {{ pendingUploads.length }} 份</strong><NTag v-if="skippedUploads.length" size="small" type="warning" :bordered="false">跳过 {{ skippedUploads.length }} 份</NTag></div>
        <p v-if="!pendingUploads.length" class="knowledge-hint">没有可上传的资料，请检查文件格式和大小后重新选择。</p>
        <ul v-if="pendingUploads.length" class="knowledge-upload-file-list"><li v-for="(file, index) in pendingUploads.slice(0, 100)" :key="index"><FileText :size="15" /><span>{{ uploadFilePath(file) }}</span><small>{{ formatBytes(file.size) }}</small></li></ul>
        <p v-if="pendingUploads.length > 100" class="knowledge-upload-formats">预览前100份，开始后将处理全部{{ pendingUploads.length }}份。</p>
        <details v-if="skippedUploads.length" class="knowledge-upload-skipped"><summary>查看跳过的文件</summary><ul><li v-for="(item, index) in skippedUploads.slice(0, 50)" :key="index">{{ uploadFilePath(item.file) }}：{{ item.reason }}</li></ul></details>
      </div>
      <label v-if="selected?.is_owner && selected.effective_actions?.includes('acl.manage')" class="knowledge-hint"><NCheckbox v-model:checked="uploadRestricted">新文档首次发布仅我可见，之后再设置文档共享</NCheckbox></label><div class="row-actions justify-end knowledge-upload-footer"><NButton @click="uploadOpen = false">取消</NButton><NButton type="primary" :disabled="!pendingUploads.length || !canUpload" @click="upload">开始上传<template v-if="pendingUploads.length">（{{ pendingUploads.length }}）</template></NButton></div>
    </NModal>
    <NModal v-model:show="accessOpen" preset="card" :title="accessDocument ? '文档访问范围' : '共享与权限'" class="knowledge-modal"><KnowledgeAccessPanel v-if="accessOpen && selected" :key="accessDocument?.id || selected.id" :base="selected" :document="accessDocument" @saved="accessSaved" /></NModal>
    <NModal v-model:show="groupsOpen" preset="card" title="项目 / 课题组管理" class="knowledge-modal"><KnowledgeGroupsPanel v-if="groupsOpen" /></NModal>
    <NModal v-model:show="formOpen" preset="card" :title="editing ? '知识库设置' : '新建知识库'" class="knowledge-modal" :mask-closable="!saving"><form class="knowledge-form" @submit.prevent="save"><label>名称<NInput v-model:value="form.name" :maxlength="100" placeholder="例如：海工平台检验规范" :input-props="{ 'aria-label': '知识库名称' }" /></label><label>说明<NInput v-model:value="form.description" type="textarea" :maxlength="2000" :autosize="{ minRows: 2, maxRows: 4 }" :input-props="{ 'aria-label': '知识库说明' }" /></label><label>可见范围<NSelect v-model:value="form.visibility" :options="[{ label: '仅自己', value: 'private' }, { label: '指定项目组 / 成员（创建后配置共享）', value: 'restricted' }, { label: '组织共享（组织内有知识库读取权限的成员可查看资料）', value: 'organization' }]" aria-label="知识库可见范围" /></label><p v-if="!editing" class="knowledge-hint">已使用可用的默认处理配置，可按需展开高级设置。</p><details class="knowledge-advanced" :open="advancedOpen"><summary>高级设置：模型与分块</summary><label>嵌入模型<NSelect v-model:value="form.embedding_model_id" :options="options?.embedding_models.map(/* 以配置名和模型名区分嵌入模型选项。 */ model => ({ label: `${model.name} · ${model.model_name}`, value: model.id })) || []" placeholder="请选择已启用的嵌入模型" aria-label="知识库嵌入模型" /></label><label>重排模型（可选）<NSelect v-model:value="form.rerank_model_id" clearable :options="options?.rerank_models.map(/* 将模型名称与配置标识映射为选择项。 */ model => ({ label: model.name, value: model.id })) || []" placeholder="不使用重排" aria-label="知识库重排模型" /></label><div class="knowledge-form-grid"><label>分块长度<NInputNumber v-model:value="form.chunk_size" :min="256" :max="3000" aria-label="分块长度" /></label><label>重叠长度<NInputNumber v-model:value="form.chunk_overlap" :min="0" :max="1000" aria-label="重叠长度" /></label></div><p class="knowledge-hint">变更模型或分块设置后，对已有文档点击“重新索引”生效。单个原件最大 20 MiB；支持 PDF、DOCX、XLSX、PPTX、TXT、MD、CSV、PNG、JPG。{{ options?.ocr_available ? '扫描件 OCR 已可用。' : '当前 OCR 依赖未就绪，扫描件处理可能失败。' }}</p></details><p v-if="options && !options.embedding_models.length" class="inline-error">暂无可用的嵌入模型。<RouterLink v-if="auth.can('models:manage')" to="/models">前往配置模型</RouterLink><span v-else>请联系管理员配置。</span></p><p v-if="formError" class="inline-error" role="alert">{{ formError }}</p><div class="row-actions justify-end"><NButton :disabled="saving" @click="formOpen = false">取消</NButton><NButton attr-type="submit" type="primary" :loading="saving" :disabled="!form.embedding_model_id">保存知识库</NButton></div></form></NModal>
    <NModal v-model:show="pickerOpen" preset="card" title="从文件空间加入" class="knowledge-modal">
      <p class="knowledge-hint">引用已有原件建立索引；个人原件保留独立文件权限。如需由知识库统一控制原件，请使用“上传并处理”。</p>
      <form class="knowledge-document-filters" @submit.prevent="filterFiles">
        <NInput v-model:value="pickerSearch" clearable placeholder="搜索文件名称" :maxlength="200" :input-props="{ 'aria-label': '搜索已有原件' }" :disabled="adding" />
        <NButton attr-type="submit" :disabled="adding">搜索</NButton>
      </form>
      <p v-if="filesError" class="inline-error" role="alert">筛选失败，请重试。{{ filesError }} <NButton text @click="loadFiles">重试</NButton></p>
      <p v-if="addError" class="inline-error" role="alert">{{ addError }}</p>
      <NSpin :show="filesLoading"><div class="knowledge-picker">
        <label v-for="file in files" :key="file.id"><NCheckbox :checked="picked.includes(file.id)" :disabled="file.status !== 'ready' || adding" @update:checked="toggleFile(file.id, $event)" /><span>{{ file.name }}<small>{{ formatBytes(file.size_bytes) }} · {{ file.status === 'ready' ? '可加入' : '原件未就绪' }}</small></span></label>
        <p v-if="!files.length && !filesLoading && !filesError">{{ appliedPickerSearch ? '没有匹配的文件。' : '文件空间暂无资料。' }}</p>
      </div></NSpin>
      <div v-if="!filesLoading && !filesError" class="table-footer"><NPagination v-model:page="filePage" :item-count="fileTotal" :page-size="20" simple :disabled="adding" @update:page="loadFiles" /><NButton type="primary" :disabled="!picked.length" :loading="adding" @click="addSelected">加入 {{ picked.length }} 份文件</NButton></div>
    </NModal>
    <NModal v-model:show="chunkOpen" preset="card" :title="`${chunkDoc?.name || '文档'} · 已发布片段`" class="knowledge-modal"><p v-if="chunksError" class="inline-error" role="alert">{{ chunksError }}</p><NSpin :show="chunksLoading"><details v-for="chunk in chunks" :key="chunk.id" class="knowledge-evidence" open><summary>#{{ chunk.position + 1 }} · {{ chunk.locator }} · {{ chunk.chapter_path }}</summary><p>{{ chunk.content }}</p></details></NSpin><NPagination v-model:page="chunkPage" :item-count="chunkTotal" :page-size="20" @update:page="loadChunkPage" /></NModal>
  </section>
</template>
<style scoped>
.knowledge-layout{display:grid;grid-template-columns:260px minmax(0,1fr);gap:20px;align-items:start}.knowledge-directory{padding-bottom:12px;overflow:hidden}.knowledge-choice{display:flex;align-items:center;gap:12px;width:calc(100% - 16px);margin:4px 8px;padding:15px 12px;text-align:left;border:1px solid transparent;background:transparent;border-radius:10px;cursor:pointer;color:var(--text-secondary)}.knowledge-choice.active{background:var(--surface-muted,#eef7fb);border-color:var(--border-soft);color:var(--accent,#147c9b)}.knowledge-choice>span{flex:1;min-width:0}.knowledge-choice strong{display:block;overflow-wrap:anywhere;color:var(--text-primary)}.knowledge-choice small,.knowledge-file-meta{display:block;margin-top:5px;color:var(--text-muted);font-size:12px}.knowledge-main{display:grid;gap:20px;min-width:0}.knowledge-summary{padding:22px;display:flex;gap:18px;flex-wrap:wrap;justify-content:space-between}.knowledge-title{display:flex;align-items:center;gap:10px;flex-wrap:wrap}.knowledge-summary-heading{min-width:0;max-width:100%}.knowledge-title h2{min-width:0;max-width:100%;overflow-wrap:anywhere;margin:0;font-size:21px}.knowledge-summary p{color:var(--text-secondary);margin:10px 0 0;overflow-wrap:anywhere}.knowledge-stats{width:100%;display:flex;align-items:center;gap:24px;flex-wrap:wrap;padding-top:18px;border-top:1px solid var(--border-soft);font-size:13px;color:var(--text-secondary)}.knowledge-stats strong{font-size:21px;margin-right:6px;color:var(--text-primary)}.knowledge-empty,.knowledge-hint{padding:8px 16px;color:var(--text-muted);font-size:13px;line-height:1.7}.knowledge-search>form{padding:16px}.knowledge-search .panel-toolbar strong{display:flex;align-items:center;gap:8px}.knowledge-evidence{margin:12px 16px;border:1px solid var(--border-soft);border-radius:8px;padding:12px}.knowledge-evidence summary{cursor:pointer;line-height:1.7;overflow-wrap:anywhere}.knowledge-evidence small{color:var(--text-muted);font-size:12px}.knowledge-evidence p{white-space:pre-wrap;overflow-wrap:anywhere;line-height:1.8;font-size:13px;max-height:360px;overflow:auto}.knowledge-form{display:grid;gap:18px}.knowledge-form label{display:grid;gap:8px;font-size:13px}.knowledge-form-grid{display:grid;grid-template-columns:1fr 1fr;gap:16px}.knowledge-form .knowledge-hint{padding:0;margin:0}.knowledge-picker{display:grid;gap:6px;max-height:430px;overflow:auto}.knowledge-picker label{display:flex;align-items:center;gap:12px;padding:12px;border-bottom:1px solid var(--border-soft);overflow-wrap:anywhere}.knowledge-picker small{display:block;margin-top:4px;color:var(--text-muted)}.knowledge-page table{font-size:13px}.knowledge-page table .inline-error{display:block;max-width:250px;font-size:12px}.knowledge-page .table-footer{gap:12px;flex-wrap:wrap}.knowledge-directory>.n-pagination{padding:12px}.knowledge-choice:focus-visible{outline:2px solid var(--accent,#147c9b);outline-offset:-2px}
@media(max-width:1100px){.knowledge-layout{grid-template-columns:210px minmax(0,1fr)}.knowledge-page .panel-toolbar{align-items:flex-start;gap:12px;flex-wrap:wrap}}
@media(max-width:760px){.knowledge-layout{grid-template-columns:minmax(0,1fr)}.knowledge-directory{max-height:300px;overflow:auto}.knowledge-page .page-heading{gap:16px;flex-wrap:wrap}.knowledge-page .notice-strip{align-items:flex-start;flex-wrap:wrap}.knowledge-stats{gap:14px}.knowledge-form-grid{grid-template-columns:1fr}}

.knowledge-batch{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;padding:12px 20px;background:var(--surface-muted,#f5f8fc);border-bottom:1px solid var(--border-soft)}
.knowledge-batch-selection,.knowledge-batch-actions{display:flex;align-items:center;gap:12px;flex-wrap:wrap;min-width:0}.knowledge-batch-selection strong{font-size:13px;color:var(--text-primary)}.knowledge-batch-selection>span{font-size:12px;color:var(--text-muted)}.knowledge-batch-actions{gap:8px}
.knowledge-page .knowledge-select-cell{width:44px;min-width:44px;padding-left:16px;padding-right:8px;text-align:center}.knowledge-row-selected>td{background:var(--accent-soft)}
.knowledge-batch-progress{display:flex;align-items:center;gap:12px;flex-wrap:wrap;width:100%;font-size:12px;color:var(--text-secondary)}.knowledge-batch-progress .n-progress{max-width:220px;min-width:100px;flex:1}.knowledge-batch-progress small{font-size:12px;color:var(--text-muted)}
.knowledge-batch-result{margin:12px 20px;padding:12px 14px;border:1px solid var(--border-soft);border-radius:8px;font-size:13px;color:var(--text-secondary);overflow-wrap:anywhere}.knowledge-batch-result p{margin:0}.knowledge-batch-result details{margin-top:8px}.knowledge-batch-result summary{cursor:pointer;color:var(--danger)}.knowledge-batch-result ul{padding-left:20px;margin-bottom:0;line-height:1.8}
@media(max-width:760px){.knowledge-batch{padding:12px 16px}.knowledge-batch-actions{width:100%}.knowledge-batch-selection{gap:8px}.knowledge-batch-result{margin:12px 16px}.knowledge-batch-progress .n-progress{max-width:none}}
.knowledge-upload-actions{flex-wrap:wrap;gap:8px}.knowledge-upload-intro{display:flex;align-items:center;flex-direction:column;text-align:center;border:1px dashed var(--border-accent);border-radius:13px;background:var(--surface-muted,#f5f8fc);padding:28px 18px}.knowledge-upload-symbol{width:62px;height:62px;display:flex;align-items:center;justify-content:center;border-radius:18px;background:var(--accent-soft);color:var(--accent);margin-bottom:17px}.knowledge-upload-intro h3{font-size:17px;margin:0 0 9px;overflow-wrap:anywhere}.knowledge-upload-intro p{font-size:13px;color:var(--text-secondary);margin:0 0 18px}.knowledge-upload-choices{display:flex;justify-content:center;gap:10px;flex-wrap:wrap;margin-bottom:16px}.knowledge-upload-intro small{font-size:12px;color:var(--text-muted);line-height:1.8}.knowledge-upload-formats{font-size:11px;line-height:1.8;color:var(--text-muted);margin:10px 0 14px;overflow-wrap:anywhere}.knowledge-upload-preview{border:1px solid var(--border-soft);border-radius:10px;padding:14px}.knowledge-upload-preview-heading{display:flex;align-items:center;gap:10px;font-size:13px;color:var(--text-primary)}.knowledge-upload-file-list{padding:0;margin:12px 0 0;list-style:none;max-height:220px;overflow:auto}.knowledge-upload-file-list li{display:flex;gap:8px;align-items:flex-start;padding:9px 0;border-top:1px solid var(--border-soft);font-size:12px}.knowledge-upload-file-list li>span{flex:1;min-width:0;overflow-wrap:anywhere;color:var(--text-secondary)}.knowledge-upload-file-list li>small{flex-shrink:0;color:var(--text-muted)}.knowledge-upload-footer{margin-top:20px}.knowledge-upload-skipped{margin-top:12px;font-size:12px;color:var(--text-muted)}.knowledge-upload-skipped summary{cursor:pointer}.knowledge-upload-skipped ul,.knowledge-upload-result ul{padding-left:18px;line-height:1.8;max-height:220px;overflow:auto;overflow-wrap:anywhere}.knowledge-upload-progress,.knowledge-upload-result{margin:14px 20px;padding:14px;border:1px solid var(--border-soft);border-radius:9px;font-size:12px;color:var(--text-secondary);overflow-wrap:anywhere}.knowledge-upload-progress>div:first-child{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:10px}.knowledge-upload-progress>span{display:block;margin-top:8px;color:var(--text-muted)}.knowledge-upload-result p{margin:0}.knowledge-upload-result details{margin-top:8px}.knowledge-upload-result summary{cursor:pointer}.knowledge-upload-result small{color:var(--text-muted)}
@media(max-width:760px){.knowledge-upload-progress,.knowledge-upload-result{margin:12px 16px}.knowledge-upload-intro{padding:22px 12px}.knowledge-upload-choices{gap:8px}.knowledge-upload-file-list li{flex-wrap:wrap}.knowledge-upload-file-list li>span{min-width:120px}}
/* 紧凑显示运行摘要，使文档列表能出现在首屏。 */
.knowledge-page .page-heading{margin-bottom:16px}.knowledge-page .knowledge-service-note{padding:4px 0;background:transparent;border:0}.knowledge-documents>.panel-toolbar{padding:12px 20px}.knowledge-batch{padding:8px 20px}
.knowledge-summary{padding:16px 20px;gap:12px}.knowledge-summary .knowledge-stats{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;width:100%;margin:0;padding:12px 0 0}.knowledge-stat{min-width:0}.knowledge-stat dt{font-size:12px;color:var(--text-muted)}.knowledge-stat dd{margin:5px 0 0;font-size:22px;line-height:1.3;font-weight:600;color:var(--text-primary);font-variant-numeric:tabular-nums}.knowledge-stat dd small{font-size:12px;font-weight:400;color:var(--text-muted);margin-left:5px}.knowledge-stat dd button{font:inherit;color:var(--accent);border:0;background:none;padding:0;min-width:28px;text-align:left}.knowledge-stat-error dd button{color:var(--danger)}.knowledge-stat-note{width:100%;font-size:12px;line-height:1.7;color:var(--text-muted)}.knowledge-stat-note summary{cursor:pointer}.knowledge-content-tabs{display:flex;gap:24px;border-bottom:1px solid var(--border-soft)}.knowledge-content-tabs button{background:none;border:0;border-bottom:2px solid transparent;padding:10px 2px;font-size:14px;color:var(--text-muted)}.knowledge-content-tabs button[aria-selected=true]{color:var(--accent);border-bottom-color:var(--accent)}.knowledge-directory-search,.knowledge-document-filters{display:flex;gap:8px;padding:12px}.knowledge-directory-search .n-input,.knowledge-document-filters .n-input{flex:1;min-width:0}.knowledge-document-filters>.n-select{width:140px}.knowledge-mobile-select{display:none}.knowledge-main{gap:14px}.knowledge-service-note{margin-bottom:16px;padding:10px 14px;font-size:12px}.knowledge-advanced{padding:12px 14px;border:1px solid var(--border-soft);border-radius:8px}.knowledge-advanced summary{cursor:pointer;font-size:13px;color:var(--text-secondary)}.knowledge-advanced label,.knowledge-advanced .knowledge-form-grid{margin-top:14px}.knowledge-form .inline-error a{color:var(--accent);text-decoration:underline}
@media(max-width:760px){.knowledge-layout{gap:14px}.knowledge-directory{padding:10px;max-height:none}.knowledge-directory .panel-toolbar,.knowledge-directory .knowledge-choice{display:none}.knowledge-directory-search{padding:0 0 8px}.knowledge-mobile-select{display:block}.knowledge-summary{padding:14px;gap:12px}.knowledge-summary p{margin-top:6px;font-size:13px}.knowledge-summary .row-actions{width:100%;flex-wrap:wrap}.knowledge-summary .knowledge-stats{gap:8px}.knowledge-stat dd{font-size:20px}.knowledge-stat dd button{min-height:40px}.knowledge-title h2{font-size:19px}.knowledge-service-note{display:none}.knowledge-page .page-heading{margin-bottom:16px}.knowledge-document-filters{flex-wrap:wrap}.knowledge-document-filters .n-input{flex-basis:100%}.knowledge-document-filters>.n-select{flex:1}.knowledge-upload-actions :deep(.n-button),.knowledge-batch-actions :deep(.n-button){min-height:40px}.knowledge-page table .row-actions{flex-wrap:wrap;justify-content:flex-start}.knowledge-page table th,.knowledge-page table td{padding:12px 10px}}
</style>
<style>.knowledge-modal{width:min(740px,calc(100vw - 28px))!important;max-height:90vh;overflow:auto}.knowledge-upload-modal{width:min(640px,calc(100vw - 28px))!important}</style>

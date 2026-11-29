<!-- 让用户从文本、文件或知识库文档添加参考材料，并将来源信息保存到写作项目。 -->
<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { NButton, NInput, NModal, NSelect, useMessage } from 'naive-ui'
import { Upload, FilePlus2 } from 'lucide-vue-next'
import { api, type Page } from '../../api/client'
import { listDocuments, listKnowledge, uploadOriginal, type KnowledgeBase, type KnowledgeDocument } from '../../api/rag'
import { addAcademicSource, type AcademicProject } from '../../api/academic'
import { useAuth } from '../../stores/auth'
const props = defineProps<{ show: boolean; project: AcademicProject }>()
const emit = defineEmits<{ 'update:show': [show: boolean]; saved: [project: AcademicProject] }>()
const toast = useMessage(), auth = useAuth()
const mode = ref('text'), title = ref(''), authors = ref(''), year = ref(''), doi = ref(''), level = ref('user_provided'), text = ref('')
const fileId = ref<string | null>(null), kbId = ref<string | null>(null), docId = ref<string | null>(null)
const files = ref<{ id: string; name: string; status: string }[]>([]), bases = ref<KnowledgeBase[]>([]), docs = ref<KnowledgeDocument[]>([])
const loading = ref(false), uploading = ref(false), error = ref(''), fileInput = ref<HTMLInputElement | null>(null)
// 根据手录、文件或知识文档三种模式分别检查必填资料。
const ready = computed(() => title.value.trim() && (mode.value === 'text' ? text.value.trim() : mode.value === 'file' ? fileId.value : docId.value))
let epoch = 0, docEpoch = 0
// 每次打开重置字段并发起加载，仅接受本次打开对应的结果。
watch(() => props.show, async show => {
  const current = ++epoch; if (!show) return
  mode.value = 'text'; title.value = ''; authors.value = ''; year.value = ''; doi.value = ''; text.value = ''; level.value = 'user_provided'
  fileId.value = null; kbId.value = null; docId.value = null; error.value = ''
  const results = await Promise.allSettled([api<Page<{ id: string; name: string; status: string }>>('/files?page_size=100'), auth.can('rag:read') ? listKnowledge() : Promise.resolve(null)])
  if (current !== epoch) return
  // 只列出已经就绪的原始文件。
  files.value = results[0].status === 'fulfilled' ? results[0].value.items.filter(item => item.status === 'ready') : []
  bases.value = results[1].status === 'fulfilled' && results[1].value ? results[1].value.items : []
  if (results[0].status === 'rejected') error.value = '文件列表读取失败，仍可粘贴材料。'
})
// 切换知识库时废弃旧文档请求，清空选择并按页加载新库。
watch(kbId, async id => {
  const current = ++docEpoch; docs.value = []; docId.value = null; if (!id) return
  try {
    let page = 1, total = Infinity
    while (docs.value.length < total && page <= 10) {
      const result = await listDocuments(id, page++)
      if (current !== docEpoch) return
      docs.value.push(...result.items); total = result.total
    }
    // 只展示已有发布版本且原文件就绪的文档。
    docs.value = docs.value.filter(item => item.active_version > 0 && item.file_status === 'ready')
  } catch (e) { if (current === docEpoch) error.value = (e as Error).message }
})
// 选中文件后仅在标题为空时自动带入文件名。
watch(fileId, id => { if (id && !title.value) /* 按文件标识查找默认标题。 */ title.value = files.value.find(item => item.id === id)?.name || '' })
// 选中文档后只在标题为空时采用该文档名称。
watch(docId, id => { if (id && !title.value) /* 按文档标识查找默认标题。 */ title.value = docs.value.find(item => item.id === id)?.name || '' })
// 上传所选原件到文件空间，将返回的文件标识作为项目材料来源。
async function upload(event: Event) {
  const file = (event.target as HTMLInputElement).files?.[0]; if (!file) return
  uploading.value = true
  try { const result = await uploadOriginal(file); files.value.unshift(result); fileId.value = result.id; title.value ||= result.name }
  catch (e) { toast.error((e as Error).message) }
  finally { uploading.value = false; if (fileInput.value) fileInput.value.value = '' }
}
// 根据文本、原件或知识文档类型组装来源请求，保存成功后回传新的项目状态。
async function save() {
  if (!ready.value || loading.value) return
  loading.value = true; error.value = ''
  try {
    const body = { title: title.value, authors: authors.value, year: year.value, doi: doi.value, evidence_level: level.value,
      ...(mode.value === 'text' ? { text: text.value } : mode.value === 'file' ? { file_id: fileId.value! } : { knowledge_document_id: docId.value! }) }
    emit('saved', await addAcademicSource(props.project, body)); emit('update:show', false)
  } catch (e) { error.value = (e as Error).message }
  finally { loading.value = false }
}
</script>
<template><NModal :show="show" @update:show="emit('update:show', $event)" preset="card" title="添加写作材料" :mask-closable="!loading && !uploading" :style="{ width: '680px', maxWidth: 'calc(100vw - 24px)' }"><p class="academic-hint">只使用你明确选择的资料。作者、年份与 DOI 由你提供，系统会核对原文引用，书目信息仍需核验。</p><div class="academic-tabs"><button :class="{ active: mode === 'text' }" @click="mode = 'text'">粘贴材料</button><button :class="{ active: mode === 'file' }" @click="mode = 'file'">文件空间</button><button v-if="auth.can('rag:read')" :class="{ active: mode === 'knowledge' }" @click="mode = 'knowledge'">知识库文档</button></div><form class="academic-source-form" @submit.prevent="save"><p v-if="error" class="inline-error" role="alert">{{ error }}</p><template v-if="mode === 'file'"><label>选择原件<NSelect v-model:value="fileId" :options="files.map(/* 用资源标识提交选择，并向用户显示资源名称。 */ item => ({ value: item.id, label: item.name }))" filterable placeholder="选择已上传文件" :input-props="{ 'aria-label': '选择资料文件' }" /></label><NButton :loading="uploading" @click="fileInput?.click()"><Upload :size="15" />上传新原件</NButton><input ref="fileInput" type="file" hidden accept=".pdf,.docx,.xlsx,.pptx,.txt,.md,.csv,.png,.jpg,.jpeg" @change="upload" /></template><template v-if="mode === 'knowledge'"><label>知识库<NSelect v-model:value="kbId" :options="bases.map(/* 显示可选知识库名称并保留其标识。 */ item => ({ value: item.id, label: item.name }))" placeholder="选择有权访问的知识库" /></label><label>已就绪文档<NSelect v-model:value="docId" :options="docs.map(/* 显示可选文档名称并保留其标识。 */ item => ({ value: item.id, label: item.name }))" filterable placeholder="选择已完成索引的文档" /></label></template><label>题名或资料名称 <b>*</b><NInput v-model:value="title" :maxlength="500" :input-props="{ 'aria-label': '资料题名' }" /></label><div class="academic-form-pair"><label>作者<NInput v-model:value="authors" :maxlength="1000" :input-props="{ 'aria-label': '资料作者' }" /></label><label>年份<NInput v-model:value="year" :maxlength="10" :input-props="{ 'aria-label': '资料年份' }" /></label></div><label>DOI（可选）<NInput v-model:value="doi" placeholder="10.xxxx/xxxxx" :maxlength="250" :input-props="{ 'aria-label': '资料DOI' }" /></label><label>证据范围<NSelect v-model:value="level" :options="[{ value: 'user_provided', label: '用户提供的材料' }, { value: 'abstract', label: '仅摘要' }, { value: 'fulltext', label: '论文全文' }]" /></label><label v-if="mode === 'text'">原文内容 <b>*</b><NInput v-model:value="text" type="textarea" :maxlength="100000" :autosize="{ minRows: 7, maxRows: 15 }" :input-props="{ 'aria-label': '资料原文' }" /></label><div class="academic-editor-actions"><NButton :disabled="loading" @click="emit('update:show', false)">取消</NButton><NButton type="primary" :disabled="!ready || uploading" :loading="loading" attr-type="submit"><FilePlus2 :size="15" />纳入项目材料</NButton></div></form></NModal></template>

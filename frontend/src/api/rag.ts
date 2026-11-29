/** 知识库只引用文件空间原件；所有检索与下载由服务端重新鉴权。 */
import { api, authorizedFetch, formatBytes, type Page } from './client'
import type { ExtensionCapability } from './extensions'

export interface KnowledgeBase {
  id: string; name: string; description: string; visibility: 'private' | 'restricted' | 'organization'; owner_id: string; can_manage: boolean
  effective_actions: string[]; acl_version: number; access_version: number; is_owner: boolean
  embedding_model_id: string; rerank_model_id: string | null; chunk_size: number; chunk_overlap: number; revision: number
  document_count: number; ready_count: number; processing_count: number; created_at: string
  chunk_count: number; failed_count: number; total_size_bytes: number
}
export type KnowledgeInput = Pick<KnowledgeBase, 'name' | 'description' | 'visibility' | 'embedding_model_id' | 'rerank_model_id' | 'chunk_size' | 'chunk_overlap'>
export interface KnowledgeOptions {
  embedding_models: { id: string; name: string; provider: string; model_name: string; is_default: boolean }[]
  rerank_models: { id: string; name: string; provider: string; model_name: string; is_default: boolean }[]
  worker_online: boolean; ocr_available: boolean; formats: string[]; max_upload_bytes: number
}
export interface KnowledgeDocument {
  id: string; knowledge_base_id: string; file_id: string; name: string; file_status: string; size_bytes: number
  status: string; stage: string; version: number; active_version: number; chunk_count: number; page_count: number
  error_code: string | null; error_message: string | null; updated_at: string
  effective_actions: string[]; acl_mode: 'inherit' | 'restricted'; acl_version: number
  progress: { completed: number; total: number; attempts: number } | null
}
export interface KnowledgeChunk { id: string; content: string; position: number; page: number | null; chapter_path: string; locator: string; document_version: number }
export interface RetrievalRequest { query: string; knowledge_base_ids: string[]; limit?: number }
export interface RetrievalHit { chunk_id: string; document_id: string; document_version: number; text: string; score: number }
export interface Citation {
  n: number; chunk_id: string; document_id: string; document_version: number; locator: string | null
  knowledge_base_id: string; file_id: string; filename: string; chapter_path: string; page: number | null
  can_download?: boolean
  text: string; score: number; channels: string[]
}
export interface RetrievalDiagnostics { strategy: string; chunk_count: number; candidate_count: number; hit_count: number; rerank: string; degraded: boolean; warnings: string[]; duration_ms: number }
export interface RagContext extends RetrievalDiagnostics { retrieval_id: string; knowledge_base_ids: string[]; evidence_count: number; state: string; candidates: Citation[]; citations: Citation[]; unresolved_citation_numbers?: number[] }
export interface RetrievalResult { hits: RetrievalHit[]; citations: Citation[]; retrieval_id: string; diagnostics: RetrievalDiagnostics }
export interface IndexRequest { knowledge_base_id: string; file_ids: string[]; client_request_id: string; initial_restricted?: boolean }
export interface IndexResult { job_id: string; status: string; job_ids: string[]; document_ids: string[]; queued_count: number; reused_count: number }
export const stages: Record<string, string> = { queued: '等待处理', downloading: '读取原件', parsing: '解析 / OCR', splitting: '结构分块', embedding: '生成向量', indexing: '写入索引', publishing: '校验发布', running: '处理中', ready: '已就绪', failed: '处理失败', deleted: '已移除' }
// 查询服务端知识检索模块的可用状态。
export const ragCapability = () => api<ExtensionCapability>('/rag/capabilities')
// 读取知识库配置表单需要的模型和可用选项。
export const knowledgeOptions = () => api<KnowledgeOptions>('/rag/options')
// 按搜索词与页码加载当前身份可见的知识库。
export const listKnowledge = (page = 1, size = 100, q = '') => api<Page<KnowledgeBase>>(`/rag/knowledge-bases?page=${page}&page_size=${size}${q.trim() ? `&q=${encodeURIComponent(q.trim())}` : ''}`)
// 读取所选知识库的配置与可用操作。
export const getKnowledge = (id: string) => api<KnowledgeBase>(`/rag/knowledge-bases/${encodeURIComponent(id)}`)
// 根据是否已有标识，创建知识库或提交已有知识库的配置变更。
export const saveKnowledge = (body: KnowledgeInput, current?: KnowledgeBase) => api<KnowledgeBase>(`/rag/knowledge-bases${current ? `/${current.id}` : ''}`, { method: current ? 'PATCH' : 'POST', body: JSON.stringify({ ...body, ...(current ? { expected_revision: current.revision } : {}) }) })
// 向服务端提交删除指定知识库的请求。
export const deleteKnowledge = (id: string) => api(`/rag/knowledge-bases/${id}`, { method: 'DELETE' })
// 按知识库、状态及搜索条件分页读取文档。
export const listDocuments = (id: string, page = 1, filters: { q?: string; status?: string; documentId?: string } = {}) => {
  const params = new URLSearchParams({ page: String(page) })
  if (filters.q?.trim()) params.set('q', filters.q.trim())
  if (filters.status) params.set('status', filters.status)
  if (filters.documentId) params.set('document_id', filters.documentId)
  return api<Page<KnowledgeDocument>>(`/rag/knowledge-bases/${id}/documents?${params}`)
}
// 分页读取某篇文档当前发布版本的分块，用于核对正文和出处。
export const listChunks = (id: string, page = 1) => api<Page<KnowledgeChunk>>(`/rag/documents/${id}/chunks?page=${page}`)
// 请求移除指定知识文档，并交由后端检查操作权限。
export const removeDocument = (id: string) => api(`/rag/documents/${id}`, { method: 'DELETE' })
// 对失败的文档入库提交重试，再由页面跟踪新任务。
export const retryDocument = (id: string) => api(`/rag/documents/${id}/retry`, { method: 'POST' })
// 发送带知识库范围的检索请求，返回候选片段、引用和诊断。
export const retrieve = (body: RetrievalRequest) => api<RetrievalResult>('/rag/query', { method: 'POST', body: JSON.stringify(body) })
// 将所选文件提交到知识库索引队列，使用请求标识支持幂等。
export const enqueueIndex = (body: IndexRequest) => api<IndexResult>('/rag/index-jobs', { method: 'POST', body: JSON.stringify(body) })
// 将文件标识与新请求号封装为入库请求，可指定新文档的初始可见性。
export const addFiles = (id: string, fileIds: string[], initialRestricted = false) => enqueueIndex({ knowledge_base_id: id, file_ids: fileIds, client_request_id: crypto.randomUUID(), ...(initialRestricted ? { initial_restricted: true } : {}) })
// 上传原件到文件空间，供后续入库引用文件标识。
export async function uploadOriginal(file: File, maxBytes = 20 * 1024 * 1024, knowledgeBaseId?: string): Promise<{ id: string; name: string; status: string }> {
  if (file.size > maxBytes) throw new Error(`单个文件不能超过 ${formatBytes(maxBytes)}`)
  const body = new FormData(); body.append('file', file, file.name)
  return api(`/files${knowledgeBaseId ? `?custodian_kb_id=${encodeURIComponent(knowledgeBaseId)}` : ''}`, { method: 'POST', body })
}
// 通过鉴权接口下载来源文件，使用完毕后释放临时链接。
export async function downloadSource(id: string, filename: string) {
  const response = await authorizedFetch(`/rag/documents/${id}/download`)
  const url = URL.createObjectURL(await response.blob()), anchor = document.createElement('a')
  anchor.href = url; anchor.download = filename; anchor.click()
  // 下载触发后再回收临时对象地址。
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

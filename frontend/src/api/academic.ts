// 封装学术写作 API 和类型，供页面管理项目、材料、大纲、章节及导出版本。
import { api, type Page } from './client'
import type { ManuscriptRun } from './agents'

export type AcademicTask = 'proposal' | 'review' | 'paper' | 'grant' | 'revision'
export type AcademicCommand = 'prepare' | 'compose' | 'review' | 'rewrite' | 'export'
export interface TemplateField { key: string; label: string; required: boolean; hint: string; multiline: boolean; max_length: number }
export interface AcademicTemplate {
  id: string; version_id: string; key: string; name: string; task: AcademicTask; version: number
  description: string; language: string; format: string; layout: string; official_format: boolean
  fields: TemplateField[]; sections: { id: string; heading: string; required: boolean }[]
  requires_sources: boolean; target_length: number; provenance: string; available: boolean; agent_key: string
}
export type AcademicBlock = { type: 'paragraph'; text: string } | { type: 'list'; items: string[] } | { type: 'table'; columns: string[]; rows: string[][] }
export interface AcademicSection { id: string; heading: string; blocks: AcademicBlock[]; evidence_ids: string[]; locked: boolean }
export interface AcademicOutline { sections: { id: string; heading: string; purpose: string }[]; gaps: string[] }
export interface AcademicDocument { title: string; sections: AcademicSection[]; complete: boolean }
export interface AcademicSource {
  scope?: string; selected_count?: number
  id: string; title: string; authors: string; year: string; doi: string; evidence_level: string; metadata_status: string
  included: boolean; exclusion_reason: string; file_id: string | null; knowledge_document_id: string | null; document_version: number | null
}
export interface AcademicEvidence {
  chunk_id?: string; document_version?: number; selected_number?: number
  id: string; source_id: string; source_title: string; quote: string; finding: string; method: string; limitation: string
  theme: string; page: number | null; locator: string; evidence_level: string; quote_verified: boolean
}
export interface AcademicReview { summary?: string; findings?: { section_id: string; severity: string; message: string; evidence_id: string | null }[] }
export interface AcademicProjectSummary {
  id: string; title: string; task: AcademicTask; state: string; revision: number; document_revision: number
  outline_revision: number; outline_confirmed: boolean; template_version_id: string; target_length: number; created_at: string; updated_at: string
  conversation_id: string | null
}
export interface AcademicProject extends AcademicProjectSummary {
  fields: Record<string, string>; template: AcademicTemplate; outline: AcademicOutline | Record<string, never>
  synthesis: { evidence_ids?: string[]; prepared?: boolean; themes?: string[]; gaps?: string[]; source_coverage?: { source_id: string; evidence_count: number; selected_characters: number; available_characters: number; gaps: string[] }[] }
  sources: AcademicSource[]; document: AcademicDocument | null; document_stale: boolean; review: AcademicReview; accepted_revision: number | null
  run: ManuscriptRun | null
  versions: { revision: number; change_note: string; created_at: string; accepted_at: string | null }[]
  exports: { format: string; file_id: string; name: string; size_bytes: number; available: boolean; document_id: string; created_at: string }[]
}
export interface AcademicVersion { revision: number; document: AcademicDocument; review: AcademicReview; change_note: string; accepted_at: string | null; created_at: string }
// 读取项目指定修订号的文档、审校意见和验收状态，用于查看历史版本。
export const academicVersion = (id: string, revision: number) => api<AcademicVersion>(`/academic/projects/${id}/versions/${revision}`)
export interface AcademicOptions { models: { id: string; name: string; is_default: boolean }[]; worker_online: boolean; export_ready: boolean; can_write: boolean }
export const taskLabels: Record<AcademicTask, string> = { proposal: '开题与研究方案', review: '文献综述', paper: '期刊论文', grant: '基金申请', revision: '修改润色' }
export const stateLabels: Record<string, string> = { draft: '准备材料', running: '正在创作', awaiting_outline: '待确认提纲', outline_confirmed: '提纲已确认', review_required: '待核对正文', accepted: '版本已接受', ready: '可下载', failed: '执行未完成', cancelled: '已停止' }
// 加载当前成员可见的学术任务与模板，供新项目选择。
export const academicTemplates = () => api<{ items: AcademicTemplate[] }>('/academic/templates')
// 获取可用写作模型、执行进程及导出能力，供页面判断是否可提交。
export const academicOptions = () => api<AcademicOptions>('/academic/options')
// 分页读取当前成员的写作项目列表。
export const academicProjects = (page = 1) => api<Page<AcademicProjectSummary>>(`/academic/projects?page=${page}`)
// 提交模板、初始字段和专家选择，创建绑定到当前用户的写作项目。
export const createAcademicProject = (body: { template_version_id: string; agent_key?: string; conversation_id?: string; title: string; fields: Record<string, string>; target_length: number }) => api<AcademicProject>('/academic/projects', { method: 'POST', body: JSON.stringify(body) })
// 按项目标识加载最新详情，供页面恢复材料与执行状态。
export const academicProject = (id: string, signal?: AbortSignal) => api<AcademicProject>(`/academic/projects/${encodeURIComponent(id)}`, { signal })
// 提交项目修改及预期版本，将并发冲突交给服务端检查。
export const saveAcademicProject = (id: string, body: { expected_revision: number; fields: Record<string, string>; title: string; target_length: number }) => api<AcademicProject>(`/academic/projects/${id}`, { method: 'PATCH', body: JSON.stringify(body) })
// 在执行写作前检查缺失字段与材料，返回阻塞项供页面提示。
export const academicPreflight = (id: string) => api<{ ready: boolean; issues: string[]; warnings: string[] }>(`/academic/projects/${id}/preflight`, { method: 'POST' })
// 向指定项目提交写作阶段请求，返回可跟踪的专家运行。
export const runAcademic = (id: string, body: { expected_revision: number; expected_permission_revision?: number; expected_workspace_revision?: number; client_request_id: string; model_config_id: string; command: AcademicCommand; section_id?: string; instructions?: string; message?: string }) => api<ManuscriptRun>(`/academic/projects/${id}/runs`, { method: 'POST', body: JSON.stringify(body) })
// 将确认或修改后的大纲连同预期修订号提交给项目。
export const saveAcademicOutline = (project: AcademicProject, outline: AcademicOutline) => api<AcademicProject>(`/academic/projects/${project.id}/outline`, { method: 'PATCH', body: JSON.stringify({ expected_revision: project.revision, outline, confirmed: true }) })
// 按章节标识提交编辑结果，服务端据此创建新的文档版本。
export const saveAcademicSection = (project: AcademicProject, section: AcademicSection) => api<AcademicProject>(`/academic/projects/${project.id}/sections/${section.id}`, { method: 'PATCH', body: JSON.stringify({ expected_revision: project.revision, document_revision: project.document_revision, section }) })
// 提交用户对当前文档版本的验收决定，供后续导出使用。
export const acceptAcademicDocument = (project: AcademicProject) => api<AcademicProject>(`/academic/projects/${project.id}/acceptance`, { method: 'POST', body: JSON.stringify({ expected_revision: project.revision, document_revision: project.document_revision }) })
// 将一批个人文件标识作为附件绑定到指定项目。
export const addAcademicAttachments = (project: AcademicProject, attachmentIds: string[]) =>
  api<AcademicProject>('/academic/projects/' + project.id + '/attachments', { method: 'POST',
    body: JSON.stringify({ expected_revision: project.revision, attachment_ids: attachmentIds }) })
// 读取项目当前可见的证据条目，供正文引用定位使用。
export const academicEvidence = (id: string) => api<{ items: AcademicEvidence[] }>(`/academic/projects/${id}/evidence`)
// 将文本、个人文件或知识文档登记为项目参考材料。
export const addAcademicSource = (project: AcademicProject, body: { title: string; authors: string; year: string; doi: string; evidence_level: string; text?: string; file_id?: string; knowledge_document_id?: string }) => api<AcademicProject>(`/academic/projects/${project.id}/sources`, { method: 'POST', body: JSON.stringify({ ...body, expected_revision: project.revision }) })
// 提交材料的纳入或排除状态，使后续写作使用已确认的来源范围。
export const selectAcademicSource = (project: AcademicProject, source: AcademicSource, included: boolean, exclusion_reason: string) => api<AcademicProject>(`/academic/projects/${project.id}/sources/${source.id}`, { method: 'PATCH', body: JSON.stringify({ expected_revision: project.revision, included, exclusion_reason }) })

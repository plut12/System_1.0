// 封装评测题库、运行、试次、复核和基线对比接口，以及评测页面使用的数据类型。
import { api } from './client'
import type { ExpertReleaseSummary } from './agents'

export interface EvalAssertion { id: string; label: string; kind: string; values: string[]; required: boolean; passed?: boolean; evidence?: string[]; grader_version?: string }
export interface EvalSource { role: 'manuscript' | 'review'; url: string; sha256: string; attribution: string; locator: string; license: string }
export interface EvalProvenance { corpus_version: string; source_group: string; split: 'development' | 'validation' | 'holdout'; material_kind: string; annotation_status: string; sources: EvalSource[] }
export interface EvalCase { id: string; title: string; prompt: string; material: string; tags: string[]; assertions: EvalAssertion[]; clarification: string; reference_notes: string; provenance?: EvalProvenance | null }
export interface EvalDataset { id: string; series_id: string; name: string; version: number; description: string; manifest_hash: string; case_count: number; created_at: string; cases?: EvalCase[] }
export interface EvalReview { revision: number; decision: string; scores: Record<string, number>; comment: string }
export interface EvalEvent { sequence: number; type: string; data: Record<string, unknown>; created_at: string }
export interface EvalTrial {
  id: string; run_id: string; case_id: string; title: string; trial_index: number; status: string; outcome: string | null; error_code: string | null
  grades: EvalAssertion[]; usage: Record<string, number>; review_revision: number; event_sequence: number
  output?: string; artifacts?: { id: string; name: string; content: string }[]; case?: EvalCase; reviews?: EvalReview[]
}
export interface EvalSnapshot {
  hash: string; adapter_version: string; grader_version: string; runtime_digest: string; dataset_hash: string; dataset_name: string; dataset_version: number
  agent: { id: string; key: string; name: string; version: number }; model: { name: string; model_name: string; provider: string }; package_sha256?: string
  expert_release?: ExpertReleaseSummary | null
}
export interface EvalRun {
  id: string; title: string; dataset_id: string; agent_id: string; model_id: string; baseline_id: string | null; status: string; verdict: string; is_baseline: boolean
  config: Record<string, number>; metrics: Record<string, number | string | null>; snapshot: EvalSnapshot; created_at: string; trials?: EvalTrial[]
}
export interface EvalOptions {
  agents: { id: string; key: string; name: string; version: number; current_release_id?: string | null; releases?: ExpertReleaseSummary[] }[]
  models: { id: string; name: string }[]; worker_online: boolean; adapter_version: string; scope: string; dimensions: string[]
}
export interface EvalComparison { baseline: EvalRun; candidate: EvalRun; note: string; pairs: { case_id: string; trial_index: number; baseline: EvalTrial | null; candidate: EvalTrial }[] }
export interface EvalPage<T> { items: T[]; total: number; page: number; page_size: number }
const base = '/evaluations'
// 读取评测可用的专家、模型、评分维度及后台队列状态。
export const evaluationOptions = () => api<EvalOptions>(`${base}/options`)
// 按分页与关键字查询可见的评测题库。
export const evaluationDatasets = (page = 1, query = '') => api<EvalPage<EvalDataset>>(`${base}/datasets?page=${page}${query.trim() ? `&q=${encodeURIComponent(query.trim())}` : ''}`)
// 获取所选题库的固定版本及其题目，供检查或复制。
export const evaluationDataset = (id: string) => api<EvalDataset>(`${base}/datasets/${id}`)
export type EvalStarterSource = 'synthetic' | 'marine-public' | 'rag-public'
// 按来源加载内置示例或公开评审题库，作为新版本的起点。
export const evaluationStarter = (source: EvalStarterSource = 'rag-public') => api<{ name: string; description: string; cases: EvalCase[]; series_id?: string | null }>(`${base}/starter?source=${source}`)
// 发布用户编辑的题库，取得服务端分配的版本与摘要。
export const publishEvaluationDataset = (body: unknown) => api<EvalDataset>(`${base}/datasets`, { method: 'POST', body: JSON.stringify(body) })
// 查询评测运行列表，支持分页、搜索及基线筛选。
export const evaluationRuns = (page = 1, query = '', baselineOnly = false) => api<EvalPage<EvalRun>>(`${base}/runs?page=${page}${query.trim() ? `&q=${encodeURIComponent(query.trim())}` : ''}${baselineOnly ? '&baseline_only=true' : ''}`)
// 读取指定评测运行的最新状态和试次详情。
export const evaluationRun = (id: string) => api<EvalRun>(`${base}/runs/${id}`)
// 提交专家、模型、题库及重复次数，创建可跟踪的评测运行。
export const createEvaluationRun = (body: unknown) => api<EvalRun>(`${base}/runs`, { method: 'POST', body: JSON.stringify(body) })
// 请求取消评测运行，以服务端返回的状态更新页面。
export const cancelEvaluationRun = (id: string) => api<EvalRun>(`${base}/runs/${id}/cancel`, { method: 'POST' })
// 将符合条件的评测运行提交为批准基线。
export const approveEvaluationBaseline = (id: string) => api<EvalRun>(`${base}/runs/${id}/baseline`, { method: 'POST' })
// 传入候选运行和基线标识，获取可比试次的对照结果。
export const compareEvaluationRuns = (id: string, baseline: string) => api<EvalComparison>(`${base}/runs/${id}/compare?baseline_id=${baseline}`)
// 读取试次输出、评分与已有复核记录。
export const evaluationTrial = (id: string) => api<EvalTrial>(`${base}/trials/${id}`)
// 按事件序号向后拉取试次轨迹，供增量刷新。
export const evaluationEvents = (id: string, after = 0) => api<{ items: EvalEvent[]; last_sequence: number; event_sequence: number }>(`${base}/trials/${id}/events?after_sequence=${after}`)
// 提交指定试次的人工判断、各维度分数及复核依据。
export const reviewEvaluationTrial = (id: string, body: unknown) => api<EvalTrial>(`${base}/trials/${id}/reviews`, { method: 'POST', body: JSON.stringify(body) })
// 读取包含运行、题目和复核证据的完整报告，供下载。
export const evaluationReport = (id: string) => api<Record<string, unknown>>(`${base}/runs/${id}/report`)


import { api } from './client'
import type { LayoutBlock } from './catalogLayouts'
import type { ResearchGuide } from './agents'

export type ResearchScope = 'pilot' | 'all'
export type ResearchStatus = 'missing' | 'draft' | 'published' | 'conflict'
interface ResearchEntry {
  key: string
  name: string
  description: string
  instructions: string
}
interface ResearchAgent extends ResearchEntry {
  research_guide?: ResearchGuide
  id: string | null
  code: string
  subtitle: string
  tags: string[]
  examples: string[]
  skills: string[]
  tool_keys: string[]
  status: ResearchStatus
}
interface ResearchBlock {
  title: string
  description: string
  kind: 'category' | 'scene'
  cover: LayoutBlock['cover']
  limit: number
  items: { key: string; pinned: boolean; note: string }[]
}
export interface ResearchPreview {
  bundled?: boolean
  scope: ResearchScope
  version: string
  organization: string
  digest: string
  can_create: boolean
  can_publish: boolean
  issues: string[]
  agents: ResearchAgent[]
  skills: (ResearchEntry & { status: ResearchStatus | 'builtin' })[]
  blocks: ResearchBlock[]
}

const path = '/admin/research-experts'
export const previewResearchExperts = (scope: ResearchScope, signal?: AbortSignal) =>
  api<ResearchPreview>(path + '/preview?scope=' + scope, { signal, cache: 'no-store' })

// 只提交本次预览的范围和摘要，服务端重新核对定义、技能及其依赖。
export function submitResearchExperts(action: 'drafts' | 'publish', preview: ResearchPreview, signal?: AbortSignal) {
  return api<ResearchPreview>(path + '/' + action, {
    method: 'POST', body: JSON.stringify({ scope: preview.scope, expected_digest: preview.digest }), signal,
  })
}

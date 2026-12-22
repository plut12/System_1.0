import { api } from './client'

export type ModuleKey = 'agents' | 'skills' | 'tools'
export type Surface = 'experts' | 'recommended' | 'hub' | 'suites' | 'apps' | 'tools'
export interface LayoutItem { id: string; pinned: boolean; note: string }
export interface LayoutBlock {
  id: string
  surface: Surface
  kind: 'category' | 'scene' | 'feature' | 'source'
  scope: 'agent' | 'team' | 'both'
  title: string
  description: string
  cover: 'navy' | 'teal' | 'indigo'
  limit: number
  items: LayoutItem[]
  source_key: string
}
export interface MemberLayout { version: number; custom: boolean; blocks: LayoutBlock[] }
export interface AdminBlock extends LayoutBlock {
  visible: boolean
  archived: boolean
  starts_at: string | null
  ends_at: string | null
  group_ids: string[]
  rule: { category: string; tag: string; stage: string }
  excluded_ids: string[]
}
export interface Layout { blocks: AdminBlock[]; mode: 'custom' | 'default' }
export interface Candidate {
  id: string
  surface: Surface
  type: string
  name: string
  description: string
  category: string
  tags: string[]
  stage: string
}
export interface LayoutState {
  version: number
  base_revision_id: string | null
  draft_version: number
  draft: Layout
  current: Layout
  has_draft: boolean
  groups: { id: string; name: string }[]
  candidates: Candidate[]
  issues: string[]
  warnings?: string[]
}
export interface LayoutPreview { preview: MemberLayout; issues: string[]; expected_digest: string }
export interface Revision { id: string; version: number; created_at: string; reason: string; layout: Layout }

const adminPath = (module: ModuleKey) => '/admin/catalog-layouts/' + module
const expected = (state: LayoutState) => ({
  expected_version: state.draft_version, base_revision_id: state.base_revision_id,
})
export const getMemberLayout = (module: ModuleKey) => api<MemberLayout>('/catalog-layouts/' + module)
export const getLayoutState = (module: ModuleKey) => api<LayoutState>(adminPath(module))
export const saveLayoutDraft = (module: ModuleKey, state: LayoutState, layout: Layout) =>
  api<LayoutState>(adminPath(module) + '/draft', {
    method: 'PUT', body: JSON.stringify({ ...expected(state), layout }),
  })
export const previewLayout = (module: ModuleKey, layout: Layout) =>
  api<LayoutPreview>(adminPath(module) + '/preview', {
    method: 'POST', body: JSON.stringify({ layout }),
  })
export const publishLayout = (module: ModuleKey, state: LayoutState, expected_digest: string, request_id: string, reason: string) =>
  api<LayoutState>(adminPath(module) + '/publish', {
    method: 'POST', body: JSON.stringify({ ...expected(state), expected_digest, request_id, reason }),
  })
export const getLayoutRevisions = (module: ModuleKey, page = 1) =>
  api<{ items: Revision[] }>(adminPath(module) + '/revisions?page=' + page + '&limit=20')

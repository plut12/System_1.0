// 封装专家和技能定义的列表及保存请求，将管理页面的编辑结果提交到对应接口。
import { api, type Page } from './client'
import type { ExpertReleaseSummary } from './agents'

export type DefinitionKind = 'agents' | 'skills'
export interface ManagedDefinition {
  zip_editor?: boolean
  id: string; key: string; name: string; description: string; instructions: string; version: number
  is_visible: boolean; is_enabled: boolean; is_builtin: boolean; created_at: string; updated_at: string
  executor_key?: string; executor_version?: number; subtitle?: string; category?: string; icon?: string
  tags?: string[]; abilities?: string[]; examples?: string[]; skill_ids?: string[]
  skills?: { id: string; key?: string; name: string; stage: string; is_enabled: boolean; is_visible: boolean; is_private?: boolean }[]; runnable?: boolean
  stage?: string; input_schema?: Record<string, unknown>; output_schema?: Record<string, unknown>
  tool_names?: string[]; required_permissions?: string[]
  published_release_id?: string | null
  active_release_id?: string | null
  runtime_config?: Record<string, unknown> | null
  discovery_config?: Record<string, unknown> | null
  uses_releases?: boolean
  controlled_search_available?: boolean
  package_id?: string | null
}
/** listDefinitions: 按管理筛选条件分页读取 Agent/Skill，参数统一编码，不绕过管理员校验。 */
export const listDefinitions = (kind: DefinitionKind, page = 1, query = '', pageSize = 20) => api<Page<ManagedDefinition>>(`/admin/${kind}?page=${page}&page_size=${pageSize}&q=${encodeURIComponent(query)}`)
/** saveDefinition: 根据是否已有 ID 选择创建或 PATCH，携带预期版本避免覆盖并发修改。 */
export const saveDefinition = (kind: DefinitionKind, body: Record<string, unknown>, id?: string) => api<ManagedDefinition>(`/admin/${kind}${id ? `/${id}` : ''}`, { method: id ? 'PATCH' : 'POST', body: JSON.stringify(body) })
export const configureControlledSearch = (id: string, version: number) =>
  api<ManagedDefinition>(`/admin/skills/${encodeURIComponent(id)}/adapters/controlled-search`, {
    method: 'POST', body: JSON.stringify({ expected_version: version }),
  })

export interface ExpertReleaseRecord extends ExpertReleaseSummary {
  definition_revision: number; created_at: string; revoked_at?: string | null
  revoke_reason?: string | null; is_current: boolean; tool_keys: string[]
  member_release_ids: string[]; team_execution: TeamExecution
}
export type TeamExecution = 'sequential' | 'parallel'
export interface ReleasePreview {
  expected_dependency_digest: string; tool_keys: string[]
  skills: { key: string; name: string; version: number }[]
  tool_options: { key: string; description: string }[]
  expert_type: 'agent' | 'team'
  source_kind: 'native' | 'package'
  members: { key: string; name: string }[]
  member_options: ExpertReleaseSummary[]
  member_release_ids: string[]
  team_execution: TeamExecution
}
const releasePath = (agentId: string) => `/admin/agents/${encodeURIComponent(agentId)}/releases`
export const listExpertReleases = (id: string, page: number) =>
  api<{ items: ExpertReleaseRecord[]; current_release?: ExpertReleaseRecord | null; current_release_id: string | null; publish_block_reason: string | null }>(`${releasePath(id)}?page=${page}`)
export const previewExpertRelease = (id: string, expectedVersion: number, toolKeys?: string[],
  memberReleaseIds: string[] = [], teamExecution: TeamExecution = 'sequential') =>
  api<ReleasePreview>(releasePath(id) + '/preview', { method: 'POST',
    body: JSON.stringify({ expected_version: expectedVersion, tool_keys: toolKeys,
      member_release_ids: memberReleaseIds, team_execution: teamExecution }) })
export const publishExpertRelease = (id: string, version: number, preview: ReleasePreview, requestId: string) =>
  api<ExpertReleaseRecord>(releasePath(id), { method: 'POST', body: JSON.stringify({
    expected_version: version, tool_keys: preview.tool_keys, expected_dependency_digest: preview.expected_dependency_digest,
    member_release_ids: preview.member_release_ids, team_execution: preview.team_execution,
    client_request_id: requestId,
  }) })
export const changeExpertRelease = (id: string, releaseId: string, operation: 'activate' | 'revoke', body: Record<string, unknown>) =>
  api<ExpertReleaseRecord>(`${releasePath(id)}/${encodeURIComponent(releaseId)}/${operation}`, {
    method: 'POST', body: JSON.stringify(body),
  })

export interface SkillReleaseRecord {
  id: string; no: number; definition_revision: number; digest: string; name: string
  created_at: string; active: boolean; revoked_at: string | null; revoke_reason: string | null
  source_version?: string | null
}
export interface SkillReleasePreview {
  expected_version: number; expected_active_release_id: string | null; expected_digest: string
  instructions: string; active_instructions: string | null
  runtime?: { mode: 'tool_guided' | 'stage'; required_tool_keys: string[]; optional_tool_keys: string[]; resources: string[] } | null
  discovery?: { mode: 'explicit_only' | 'suggested'; terms: string[]; dependencies: { skill_id: string; release_id: string; required: boolean }[]; unavailable_optional: number } | null
}
const skillReleases = (id: string) => `/admin/skills/${encodeURIComponent(id)}/releases`
export const listSkillReleases = (id: string, page: number) =>
  api<{ items: SkillReleaseRecord[]; active_release_id: string | null; draft_version: number; has_more: boolean }>(`${skillReleases(id)}?page=${page}`)
export const skillReleaseDetail = (id: string, release: string) =>
  api<SkillReleaseRecord & { instructions: string }>(`${skillReleases(id)}/${release}`)
export const previewSkillRelease = (id: string, version: number) =>
  api<SkillReleasePreview>(skillReleases(id) + '/preview', { method: 'POST', body: JSON.stringify({ expected_version: version }) })
export const publishSkillRelease = (id: string, preview: SkillReleasePreview, requestId: string) =>
  api<SkillReleaseRecord>(skillReleases(id), { method: 'POST', body: JSON.stringify({
    expected_version: preview.expected_version, expected_digest: preview.expected_digest,
    expected_active_release_id: preview.expected_active_release_id, client_request_id: requestId,
  }) })
export const changeSkillRelease = (id: string, release: string, action: 'activate' | 'revoke', expected: string | null, reason?: string) =>
  api<SkillReleaseRecord>(`${skillReleases(id)}/${release}/${action}`, { method: 'POST',
    body: JSON.stringify({ expected_active_release_id: expected, reason }) })

import { api } from './client'
import type { ManagedDefinition } from './definitionCatalog'

export interface AgentFile {
  path: string
  size: number
  text: string | null
  role?: string | null
  skill?: string | null
}

export interface AgentContent {
  revision: number
  package_id: string
  name: string
  kind: 'agent' | 'team'
  version: string
  entry_path: string
  avatar_path: string | null
  avatar: string | null
  copy_reason: string | null
  preload_enabled: boolean
  files: AgentFile[]
  private_skills: { id: string; name: string; is_enabled: boolean; source_name: string }[]
}

export interface ContentEdit {
  definition: Record<string, unknown>
  package_id: string
  copy_key?: string
  preload_enabled: boolean
  texts: Record<string, string>
  assets: Record<string, string>
}

export interface PackageMember {
  revision: number
  package_id: string
  member_path: string
  entry_agent: ManagedDefinition | null
}

export interface ContentReview {
  digest: string
  name: string
  version: string
  card: Pick<ManagedDefinition, 'name' | 'description' | 'category' | 'subtitle' | 'abilities' | 'examples' | 'tags' | 'icon'>
  preloads: Record<string, string[]>
  skills: string[]
  members: string[]
  warnings: string[]
}

const path = (id: string) => '/admin/agents/' + encodeURIComponent(id) + '/content'
export const readAgentContent = (id: string, signal: AbortSignal) => api<AgentContent | PackageMember>(path(id), { signal })
export const previewContent = (id: string, command: ContentEdit) =>
  api<ContentReview>(path(id) + '/preview', { method: 'POST', body: JSON.stringify(command) })
export const saveContent = (id: string, command: ContentEdit, digest: string) =>
  api<ManagedDefinition>(path(id), { method: 'PATCH', body: JSON.stringify({ ...command, expected_digest: digest }) })

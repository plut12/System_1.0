import { api } from './client'
import type { ResearchGuide } from './agents'

export type FolderSource = 'folder' | 'core' | 'research' | 'funding' | 'special' | 'teams'

interface CatalogFolderPackage {
  name: string
  version: string
  warnings: string[]
  blockers: string[]
  file_count: number
  sha256: string
}

export interface CatalogFolderPlugin extends CatalogFolderPackage {
  entry: string
  skills: string[]
  members: string[]
}

export interface CatalogFolderSkillPackage extends CatalogFolderPackage {
  has_icon: boolean
  resources: string[]
  scripts: number
}

export interface CatalogFolderItem {
  kind: 'skill' | 'expert' | 'team'
  key: string
  path: string
  name: string
  action: 'create' | 'update' | 'unchanged' | 'missing' | 'conflict'
  reason: string
  skills: string[]
  members: string[]
  execution: 'parallel' | 'sequential'
  description: string
  instructions: string
  previous_instructions: string | null
  plugin?: CatalogFolderPlugin | null
  tool_keys?: string[]
  skill_permissions?: Record<string, string[]>
  research_guide?: ResearchGuide
  skill_package?: CatalogFolderSkillPackage | null
}

export interface CatalogFolderPreview {
  directory: string
  digest: string
  items: CatalogFolderItem[]
  can_publish: boolean
}

function endpoint(source: FolderSource) {
  return source === 'folder' ? '/admin/catalog-folders' : '/admin/expert-bundles/' + source
}

export function previewCatalogFolders(signal: AbortSignal, source: FolderSource = 'folder') {
  return api<CatalogFolderPreview>(endpoint(source) + '/preview', { signal, cache: 'no-store' })
}

export function publishCatalogFolders(digest: string, signal: AbortSignal, source: FolderSource = 'folder') {
  if (!digest) throw new Error('请先刷新目录预览')
  return api<{ published: number }>(endpoint(source) + '/publish', {
    method: 'POST', body: JSON.stringify({ expected_digest: digest }), signal,
  })
}

import type { ComputedRef } from 'vue'
import { api, type Page } from './client'
import type { Attachment } from './conversation'
import type { Conversation } from '../stores/conversations'
import type { Writeback } from './workspaceConnector'

export interface WorkspaceChoice {
  id: string
  name: string
}
export interface Workspace extends WorkspaceChoice {
  conversation_count?: number
  revision: number
  archived_at: string | null
  last_used_at: string | null
}
export interface WorkspaceEntry {
  id: string
  name: string
  kind: 'file' | 'folder'
  parent_id: string | null
  relative_path: string
  file_id: string | null
  file?: Attachment | null
  source_kind: string
  source_conversation_id?: string
  source_conversation_title?: string
  source_message_id?: string
  writeback?: Writeback | null
}
export interface WorkspaceHost {
  selection: ComputedRef<WorkspaceChoice | null>
  conversation: ComputedRef<Conversation | null>
  showFilesRequest: ComputedRef<number>
  selectDraft: (choice: WorkspaceChoice | null) => void
  rebind: (choice: WorkspaceChoice | null, artifacts: string[]) => Promise<void>
}
export function queryString(params: Record<string, string | number | boolean | null | undefined>) {
  const q = new URLSearchParams()
  for (const [key, value] of Object.entries(params))
    if (value !== undefined && value !== null && value !== '') q.set(key, String(value))
  return q.toString()
}
export const listSpaces = (q = '', page = 1, archived = false) =>
  api<Page<Workspace>>('/workspaces?' + queryString({ q, page, archived, page_size: 20 }))
export const listEntries = (
  id: string,
  params: { parent_id?: string; q?: string; artifacts?: boolean; page: number },
) => api<Page<WorkspaceEntry>>('/workspaces/' + id + '/entries?' + queryString({ ...params, page_size: 30 }))
export const createSpace = (name: string, requestId: string) =>
  api<Workspace>('/workspaces', {
    method: 'POST',
    body: JSON.stringify({ name, client_request_id: requestId }),
  })
export const editSpace = (space: Workspace, update: { name?: string; archived?: boolean }) =>
  api<Workspace>('/workspaces/' + space.id, {
    method: 'PATCH',
    body: JSON.stringify({ expected_revision: space.revision, ...update }),
  })
export function refreshWorkspaceNavigation(updated?: Workspace) {
  window.dispatchEvent(new CustomEvent('project-workspaces-changed', { detail: updated }))
}

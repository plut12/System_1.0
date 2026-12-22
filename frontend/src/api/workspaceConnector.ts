import { api, type Page } from './client'
import type { Attachment } from './conversation'
import { queryString } from './workspaces'

export interface ConnectorBinding {
  id: string
  status: 'pairing' | 'connected'
  create_only?: boolean
  device_name: string | null
  root_name: string | null
  online: boolean
  last_seen_at: string | null
  last_sync_at: string | null
  pending_writes: number
  conflicts: number
}
export interface ConnectorStatus {
  binding: ConnectorBinding | null
  writable: boolean
}
export interface Pairing {
  pairing_code: string
  expires_at: string
}
export interface LocalFile {
  id: string
  relative_path: string
  size_bytes: number
  sha256: string
  file_id: string | null
  entry_id: string | null
}
export interface LocalRead {
  status: 'pending' | 'synced' | 'failed'
  file_id: string | null
  entry_id: string | null
  file: Attachment | null
  error_code?: string | null
}
export interface Writeback {
  status: 'pending' | 'synced' | 'conflict' | 'failed' | 'cancelled'
  actual_path: string | null
  error_code?: string | null
}
export interface LocalWrite extends Writeback {
  id: string
  relative_path: string
  updated_at: string
}
export const writebackLabel: Record<Writeback['status'], string> = {
  pending: '已生成，待写回',
  synced: '已同步',
  conflict: '有冲突，已保留两份',
  failed: '写回失败',
  cancelled: '已取消写回',
}

const endpoint = (space: string) => '/workspaces/' + encodeURIComponent(space) + '/connector'
export const connectorStatus = (space: string) => api<ConnectorStatus>(endpoint(space))
export const startPairing = (space: string) =>
  api<Pairing>(endpoint(space) + '/pairing', { method: 'POST', body: '{}' })
export const removeBinding = (space: string, bindingId: string) =>
  api(endpoint(space) + '?' + queryString({ binding_id: bindingId }), { method: 'DELETE' })
export const localFiles = (space: string, search: string, page: number) =>
  api<Page<LocalFile>>(endpoint(space) + '/files?' + queryString({ q: search, page, page_size: 20 }))
export const localWrites = (space: string, page: number) =>
  api<Page<LocalWrite>>(endpoint(space) + '/writes?' + queryString({ page, page_size: 20 }))
export const requestLocalFile = (space: string, file: LocalFile) =>
  api<LocalRead>(endpoint(space) + '/files/' + encodeURIComponent(file.id) + '/read', {
    method: 'POST',
    body: JSON.stringify({ sha256: file.sha256 }),
  })

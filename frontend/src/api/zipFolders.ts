import { api, authorizedFetch } from './client'

export interface ZipFolder {
  agent_id: string; name: string; key: string; package: string; version: string
  kind: 'agent' | 'team'; revision: number; enabled: boolean; published: boolean
  original_id: string; package_id: string; directory: string; error: string; needs_copy: boolean
  state: 'queued' | 'ready' | 'failed' | 'conflict' | 'unbound' | 'off'
}
export interface ZipPlan extends ZipFolder {
  digest: string; files: string[]; warnings: string[]; blockers: string[]; restore: boolean
  can_publish: boolean; target_version: string; release_no: number | null
  roles: { name: string; preloads: string[] }[]; public_skills: string[]; private_skills: string[]; tools: string[]
  changes: { path: string; action: 'added' | 'removed' | 'modified'; diff: string
    before: { size: number; sha256: string } | null; after: { size: number; sha256: string } | null }[]
  conflicts: string[]
  fields: Record<string, { base: unknown; current: unknown; local: unknown; effective: unknown }>
  proposed: Record<string, unknown>
}
export interface PreparePlan {
  items: (ZipFolder & { action: 'create' | 'copy' | 'skip'; file_count?: number })[]
  digest: string; queued: number
}
const base = '/admin/imported-expert-folders'
const endpoint = (id: string) => base + '/' + encodeURIComponent(id)
export const listFolders = (page: number, id: string | undefined, signal: AbortSignal) =>
  api<{ total: number; items: ZipFolder[] }>(base + '?limit=50&page=' + page + (id ? '&agent_id=' + encodeURIComponent(id) : ''), { signal, cache: 'no-store' })
export const previewFolder = (id: string, restore: boolean, signal: AbortSignal) =>
  api<ZipPlan>(endpoint(id) + '/preview?restore=' + restore, { signal, cache: 'no-store' })
export const prepareFolders = (ids: string[], newCopy: boolean, digest?: string) =>
  api<PreparePlan>(base + '/prepare', { method: 'POST', body: JSON.stringify({ agent_ids: ids, new_copy: newCopy, expected_digest: digest }) })
export const retryFolder = (id: string) => api<ZipFolder>(endpoint(id) + '/retry', { method: 'POST' })
export function publishFolder(plan: ZipPlan, requestId: string, resolve: Record<string, string>) {
  if (!plan.can_publish || !plan.digest || !requestId) throw new Error('请重新核对文件变更')
  return api<{ release_no: number }>(endpoint(plan.agent_id) + '/publish', { method: 'POST',
    body: JSON.stringify({ expected_digest: plan.digest, restore: plan.restore, request_id: requestId, resolve }) })
}
export async function downloadSource(item: ZipFolder) {
  const response = await authorizedFetch('/admin/capability-packages/' + encodeURIComponent(item.original_id) + '/archive')
  const url = URL.createObjectURL(await response.blob())
  const link = document.createElement('a')
  link.href = url
  link.download = item.key + '-original.zip'
  link.click()
  window.setTimeout(() => URL.revokeObjectURL(url), 30000)
}

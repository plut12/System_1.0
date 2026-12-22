import { api } from './client'

export interface WriteRequest {
  connection_id: string
  action: string
  target: string
  content: string
  message_id: string
  client_request_id: string
}

export interface WritePreview {
  id: string
  connection_id?: string
  message_id: string
  service: string
  action: string
  effect: 'create' | 'send'
  account_label: string
  audience: string
  target: string
  content: string
  digest: string
  expires_at: string
}

export type WriteStatus = 'done' | 'unknown' | 'pending' | 'ready' | 'expired' | 'blocked'
export interface WriteOperation {
  id: string
  status: WriteStatus
  receipt: string | null
  service: string
  action: string
  created_at: string
}

export const writeStatus: Record<WriteStatus, string> = {
  done: '已完成', unknown: '结果待核对', pending: '等待回执', ready: '仅预览，未执行', expired: '预览已过期',
  blocked: '未能核对飞书身份或操作内容，未提交。请检查账号及权限。',
}
const operations = '/integrations/operations'
const operation = (id: string) => operations + '/' + encodeURIComponent(id)
export const previewWrite = (service: string, request: WriteRequest) =>
  api<WritePreview>('/integrations/' + encodeURIComponent(service) + '/preview', {
    method: 'POST', body: JSON.stringify(request), cache: 'no-store',
  })
export const confirmWrite = (preview: WritePreview) =>
  api<WriteOperation>(operation(preview.id) + '/confirm', {
    method: 'POST', body: JSON.stringify({ digest: preview.digest }), cache: 'no-store',
  })
export const getWrite = (id: string) => api<WriteOperation>(operation(id), { cache: 'no-store' })
export const listWrites = () => api<{ items: WriteOperation[] }>(operations, { cache: 'no-store' })

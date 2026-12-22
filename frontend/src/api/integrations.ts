import { api } from './client'
import type { ConnectorBinding } from './workspaceConnector'
import type { Workspace } from './workspaces'

export interface IntegrationAction {
  key: string
  name: string
  effect: 'read' | 'create' | 'send'
  audience: string
}
export interface FeishuCliSkill {
  key: string
  title: string
  description: string
}
export interface FeishuSendGrant {
  connection_id: string
  scopes: string[]
}
export interface Integration {
  id: string
  name: string
  description: string
  kind: 'feishu' | 'github' | 'mcp' | 'openapi'
  auth_mode?: 'oauth' | 'personal' | 'cli'
  cli_ready?: boolean
  cli_skills?: FeishuCliSkill[]
  revision: string
  actions: IntegrationAction[]
  approved_model_ids?: string[]
  connection: {
    id: string
    status: 'connected' | 'expired'
    account_label: string
    missing_send_scopes?: string[]
    last_used_at: string | null
  } | null
}
export interface SpaceDevice {
  space: Workspace
  binding: ConnectorBinding
}
export interface IntegrationCatalog {
  items: Integration[]
  unavailable?: Pick<Integration, 'id' | 'connection'>[]
  devices: SpaceDevice[]
}
export interface IntegrationTemplate {
  id: string
  name: string
  description: string
  category: string
  examples: { action: string; draft: string }[]
  availability: 'available' | 'pending'
  setup: string
}
export interface ConnectorCatalog extends IntegrationCatalog {
  templates: IntegrationTemplate[]
}
export interface IntegrationResource {
  id: string
  name: string
}
interface AuthorizationOperation {
  id: string
  service: string
  status: 'ready' | 'expired' | 'cancelled' | 'done'
}
export interface FeishuChallenge {
  operation_id: string
  stage: 'register' | 'login'
  url: string
  interval: number
  status: 'ready'
}
export type FeishuAttempt = FeishuChallenge | (Omit<AuthorizationOperation, 'status'> & {
  status: 'expired' | 'cancelled' | 'done'
  reason?: string
})
export interface IntegrationPolicy {
  revision: string
  enabled: boolean
  approved_actions: string[]
  member_ids: string[]
  model_ids: string[]
}
export type ManagedIntegration = Integration & IntegrationPolicy & {
  stale: boolean
  action_scopes?: Record<string, string[]>
}
export interface IntegrationAdmin {
  configuration_issues?: string[]
  items: ManagedIntegration[]
  members: { id: string; name: string }[]
  models: { id: string; name: string }[]
}

export const effectLabel = { read: '读取', create: '新增', send: '发送' } as const
export const integrationKind = { feishu: '飞书', github: 'GitHub 仓库', mcp: '远程 MCP', openapi: 'OpenAPI' } as const
const path = (id: string) => '/integrations/' + encodeURIComponent(id)
export const listIntegrations = () => api<IntegrationCatalog>('/integrations', { cache: 'no-store' })
export const listConnectorCatalog = () => api<ConnectorCatalog>('/integrations/catalog', { cache: 'no-store' })
export const listIntegrationResources = (id: string, connectionId: string, page = 1) => {
  const query = new URLSearchParams({ connection_id: connectionId, page: String(page) })
  return api<{ items: IntegrationResource[]; has_more: boolean }>(path(id) + '/resources?' + query, { cache: 'no-store' })
}
export const listManagedIntegrations = () => api<IntegrationAdmin>('/integrations/admin', { cache: 'no-store' })
export const saveIntegrationPolicy = (id: string, policy: IntegrationPolicy) =>
  api(path(id) + '/policy', { method: 'PUT', body: JSON.stringify(policy) })
export const connectIntegration = (item: Integration, credential?: string) =>
  api<{ url?: string; operation_id?: string }>(path(item.id) + '/connect', {
    method: 'POST', body: JSON.stringify({ revision: item.revision, credential }),
  })
export const connectPersonalFeishu = (item: Integration, sendGrant?: FeishuSendGrant) =>
  api<FeishuChallenge>('/integrations/feishu/connect', {
    method: 'POST', body: JSON.stringify({ revision: item.revision, personal_app: true, send_grant: sendGrant }),
  })
export const completeIntegration = (code: string, state: string) =>
  api<{ id: string; operation_id?: string }>('/integrations/callback', { method: 'POST', body: JSON.stringify({ code, state }) })
const operationPath = (id: string) => '/integrations/operations/' + encodeURIComponent(id)
export const advanceFeishu = (id: string) =>
  api<FeishuAttempt>(operationPath(id) + '/feishu', { method: 'POST', cache: 'no-store' })
export const getIntegrationOperation = (id: string) =>
  api<AuthorizationOperation>(operationPath(id), { cache: 'no-store' })
export const cancelIntegrationOperation = (id: string) =>
  api<AuthorizationOperation>(operationPath(id) + '/cancel', { method: 'POST' })
export const disconnectIntegration = (id: string, connectionId: string) =>
  api(path(id) + '/disconnect', { method: 'POST', body: JSON.stringify({ connection_id: connectionId }) })

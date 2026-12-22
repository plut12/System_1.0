import type { LocationQuery } from 'vue-router'
import { api } from '../api/client'
import { listConnectorCatalog, type ConnectorCatalog } from '../api/integrations'
import { connectorCards, feishuCliSkills } from './connectorCatalog'
import {
  draftGeneration, draftKey, readConversationDraft, writeConversationDraft,
  type ConversationDraft, type FeishuInput, type SourceRef,
} from './conversationDrafts'

const exampleSkills: Record<string, string> = {
  send_self: 'lark-im', read_calendar: 'lark-calendar', read_document: 'lark-doc', append_record: 'lark-base',
}

export function feishuDraftId(query: LocationQuery) {
  const id = query.draft
  return typeof id === 'string' && /^feishu-[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/.test(id) ? id : ''
}

// 只信任本次目录返回的文案。入口不包含账号、正文或授权链接，也不创建会话。
export function selectFeishuInput(catalog: ConnectorCatalog, query: LocationQuery) {
  const card = connectorCards(catalog, false).find(c => c.id === 'feishu')
  const service = card?.service
  if (!card || !service?.cli_ready || service.connection?.status !== 'connected') return
  const approved = new Set(feishuCliSkills(service).map(s => s.key))
  const examples = card.examples.filter(e => approved.has(exampleSkills[e.action]))
  let example
  if (query.example !== undefined) {
    if (typeof query.example !== 'string' || !/^\d{1,3}$/.test(query.example)) return
    example = examples.find(e => e.index === Number(query.example))
    if (!example || (query.action !== undefined && query.action !== example.action)) return
  } else {
    if (query.action !== undefined) return
    example = examples[Math.floor(Math.random() * examples.length)]
  }
  const skill = approved.has('lark-shared') ? 'lark-shared' : example && exampleSkills[example.action]
  if (!skill) return
  return { text: example?.draft ?? '', feishuInput: { binding_id: service.connection.id, skill } }
}

export async function prepareFeishuInput(query: LocationQuery, org: string, member: string) {
  const epoch = draftGeneration()
  const catalog = await listConnectorCatalog()
  if (epoch !== draftGeneration()) return
  const input = selectFeishuInput(catalog, query)
  if (!input) return
  const prior = readConversationDraft(draftKey(org, member, ''))
  return storeFeishuDraft(org, member, input, prior.workspace, epoch)
}

// 重新起草只取用户输入，不复制原任务的来源、回执、工具许可或执行进度。
export function storeFeishuDraft(org: string, member: string, input: { text: string; feishuInput: FeishuInput },
  workspace: ConversationDraft['workspace'], epoch: number) {
  if (!org || !member || epoch !== draftGeneration()) return
  const id = 'feishu-' + crypto.randomUUID()
  writeConversationDraft(draftKey(org, member, id), {
    text: input.text, feishuInput: input.feishuInput, entryScene: 'chat', attachments: [], workspace,
  }, epoch)
  return id
}

// 用户明确提交后才准备技能来源。服务端仍按当前授权核验每次操作。
export async function bindFeishuInput(input: FeishuInput, model: string, current: () => boolean): Promise<SourceRef | undefined> {
  const { items } = await listConnectorCatalog()
  if (!current()) return
  const service = items.find(s => s.id === 'feishu')
  if (!service?.cli_ready || service.connection?.status !== 'connected' || service.connection.id !== input.binding_id)
    throw new Error('飞书连接已变化，请从工具与连接重新选择飞书。')
  const skill = feishuCliSkills(service).find(s => s.key === input.skill)
  if (!skill) throw new Error('此飞书技能已不可用，请重新选择。')
  if (!service.approved_model_ids?.length)
    throw new Error('请在「工具与连接 → 接入管理 → 飞书」选择允许处理读取结果的模型。草稿已保留。')
  if (!service.approved_model_ids.includes(model)) throw new Error('请切换到获准处理飞书资料的模型。草稿已保留。')
  const result = await api<{ id: string; expires_at: string }>('/integrations/feishu/read', {
    method: 'POST', body: JSON.stringify({ connection_id: input.binding_id, action: input.skill, resource: '' }),
  })
  return { id: result.id, expires: result.expires_at, service: service.name,
    cliSkill: input.skill === 'lark-shared' ? '自动选择飞书技能' : skill.title }
}

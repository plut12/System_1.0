import type { ConnectorCatalog, FeishuCliSkill, Integration, IntegrationAction, IntegrationTemplate } from '../api/integrations'

/** 公共说明不能充当授权。技能清单和成员可用动作都必须包含该技能。 */
export function feishuCliSkills(service?: Integration): FeishuCliSkill[] {
  if (service?.kind !== 'feishu' || service.id !== 'feishu' || service.auth_mode !== 'cli') return []
  const allowed = new Set(service.actions.filter(a => a.effect === 'read').map(a => a.key))
  return (service.cli_skills ?? []).filter(skill => /^lark-[a-z0-9_-]+$/.test(skill.key) && allowed.delete(skill.key))
}

/** 只准将这两个写入动作作为草稿提示，不授予会话执行写入的权限。 */
export function feishuWrite(service: Integration, action: IntegrationAction) {
  if (service.kind !== 'feishu' || service.id !== 'feishu') return
  if ((action.key === 'send_self' && action.effect === 'send') ||
      (action.key === 'append_record' && action.effect === 'create')) return action.key
}

export interface ConnectorCard {
  id: string
  name: string
  description: string
  category: string
  service?: Integration
  template?: IntegrationTemplate
  examples: { index: number; action: string; draft: string }[]
}

function card(service?: Integration, template?: IntegrationTemplate): ConnectorCard {
  const entry = template ?? service!
  const examples = (template?.examples ?? [])
    .map(({ action, draft }, index) => ({ action, draft, index }))
    .filter(({ action }) => !service || service.actions.some(a => a.key === action && (a.effect === 'read' || feishuWrite(service, a))))
  return {
    id: entry.id, name: entry.name, description: service?.auth_mode === 'cli' ? service.description : entry.description,
    category: template?.category || '工作应用', service, template, examples,
  }
}

/** 公开模板只负责展示。连接、身份和可用权限均来自服务端为当前成员返回的服务。 */
export function connectorCards(data: ConnectorCatalog, mine: boolean): ConnectorCard[] {
  if (mine) {
    const result = data.items.filter(item => item.connection)
      .map(item => card(item, data.templates.find(t => t.id === item.id && t.availability === 'available')))
    for (const prior of data.unavailable ?? []) {
      if (!prior.connection) continue
      result.push(card({
        ...prior, name: prior.id, actions: [], kind: 'openapi', revision: '',
        description: '此服务已停用或你不再拥有访问权限。你仍可断开原账号。',
      }))
    }
    return result
  }
  const services = new Map(data.items.map(item => [item.id, item]))
  const result = data.templates.map(template => {
    const item = services.get(template.id)
    services.delete(template.id)
    return card(template.availability === 'available' ? item : undefined, template)
  })
  for (const item of services.values()) result.push(card(item))
  return result
}

export function matchesConnector(entry: ConnectorCard, term: string) {
  const service = entry.service
  return [entry.id, entry.name, entry.description, entry.category,
    service?.connection?.account_label, service?.name, service?.description,
    ...(service?.actions ?? []).map(action => action.name),
    ...feishuCliSkills(service).flatMap(skill => [skill.key, skill.title, skill.description, '飞书官方 CLI']),
    ...entry.examples.map(example => example.draft),
    service?.kind === 'feishu' ? '会议纪要 飞书 文档' : '',
  ].some(value => value?.toLowerCase().includes(term.trim().toLowerCase()))
}

export function connectorStatus(service?: Integration) {
  if (!service) return '待管理员开通'
  if (!service.actions.length) return '已停用'
  if (!service.connection) return '未连接'
  if (service.connection.status === 'expired') return '需要重连'
  return service.kind === 'github' ? '已授权' : '已连接'
}

// 封装专家和技能定义的列表及保存请求，将管理页面的编辑结果提交到对应接口。
import { api, type Page } from './client'

export type DefinitionKind = 'agents' | 'skills'
export interface ManagedDefinition {
  id: string; key: string; name: string; description: string; instructions: string; version: number
  is_visible: boolean; is_enabled: boolean; is_builtin: boolean; created_at: string; updated_at: string
  executor_key?: string; executor_version?: number; subtitle?: string; category?: string; icon?: string
  tags?: string[]; abilities?: string[]; examples?: string[]; skill_ids?: string[]
  skills?: { id: string; name: string; stage: string; is_enabled: boolean; is_visible: boolean }[]; runnable?: boolean
  stage?: string; input_schema?: Record<string, unknown>; output_schema?: Record<string, unknown>
  tool_names?: string[]; required_permissions?: string[]
}
/** listDefinitions: 按管理筛选条件分页读取 Agent/Skill，参数统一编码，不绕过管理员校验。 */
export const listDefinitions = (kind: DefinitionKind, page = 1, query = '', pageSize = 20) => api<Page<ManagedDefinition>>(`/admin/${kind}?page=${page}&page_size=${pageSize}&q=${encodeURIComponent(query)}`)
/** saveDefinition: 根据是否已有 ID 选择创建或 PATCH，携带预期版本避免覆盖并发修改。 */
export const saveDefinition = (kind: DefinitionKind, body: Record<string, unknown>, id?: string) => api<ManagedDefinition>(`/admin/${kind}${id ? `/${id}` : ''}`, { method: id ? 'PATCH' : 'POST', body: JSON.stringify(body) })

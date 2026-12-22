/** 产品业务技能接口；不读取开发机上的 Codex skills。 */
import { api, authorizedFetch } from './client'
import type { ExtensionCapability } from './extensions'
import type { ChatSkill } from './conversation'

export interface SkillInvocation { version: number; client_request_id: string; arguments?: Record<string, unknown> }
/** skillCapability: 读取技能服务能力状态，区分目录和独立调用是否已实现。 */
export const skillCapability = () => api<ExtensionCapability>('/skills/capabilities')
/** listSkills: 读取当前成员可见技能选项，真正使用时还会校验启用与权限。 */
export async function listSkills(): Promise<ChatSkill[]> {
  const items: ChatSkill[] = []
  let cursor: number | null = 0
  while (cursor !== null) {
    const page: { items: ChatSkill[]; next_cursor: number | null } = await api('/skills/catalog?cursor=' + cursor)
    items.push(...page.items)
    cursor = page.next_cursor
  }
  return items
}
export const skillDetail = (id: string) => api<ChatSkill & { examples: string[] }>(`/skills/${encodeURIComponent(id)}`)
export async function fetchSkillIcon(id: string, releaseId: string, signal: AbortSignal) {
  const response = await authorizedFetch(`/skills/${encodeURIComponent(id)}/icon?release_id=${encodeURIComponent(releaseId)}`, { signal })
  return response.blob()
}
export const setSkillAuto = (id: string, enabled: boolean) => api<{ auto_enabled: boolean }>(
  `/skills/${encodeURIComponent(id)}/preference`, { method: 'PUT', body: JSON.stringify({ auto_enabled: enabled }) })
/** invokeSkill: 提交明确的技能调用输入，不在前端执行技能中的脚本或动态代码。 */
export const invokeSkill = (id: string, body: SkillInvocation) => api<{ invocation_id: string; output: Record<string, unknown> }>(`/skills/${encodeURIComponent(id)}/invoke`, { method: 'POST', body: JSON.stringify(body) })

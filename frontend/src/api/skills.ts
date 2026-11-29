/** 产品业务技能接口；不读取开发机上的 Codex skills。 */
import { api } from './client'
import type { ExtensionCapability } from './extensions'

export interface SkillDefinition {
  chat_available: boolean; chat_unavailable_reason: string | null
  key: string; stage: string; is_visible: boolean; is_enabled: boolean
  id: string; version: number; name: string; description: string; instructions: string
  input_schema: Record<string, unknown>; output_schema: Record<string, unknown>
  tool_names: string[]; required_permissions: string[]
}
export interface SkillInvocation { version: number; client_request_id: string; arguments?: Record<string, unknown> }
/** skillCapability: 读取技能服务能力状态，区分目录和独立调用是否已实现。 */
export const skillCapability = () => api<ExtensionCapability>('/skills/capabilities')
/** listSkills: 读取当前成员可见技能选项，真正使用时还会校验启用与权限。 */
export const listSkills = () => api<SkillDefinition[]>('/skills')
/** invokeSkill: 提交明确的技能调用输入，不在前端执行技能中的脚本或动态代码。 */
export const invokeSkill = (id: string, body: SkillInvocation) => api<{ invocation_id: string; output: Record<string, unknown> }>(`/skills/${encodeURIComponent(id)}/invoke`, { method: 'POST', body: JSON.stringify(body) })

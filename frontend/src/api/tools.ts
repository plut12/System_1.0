// 定义工具目录条目的类型并请求可用工具列表，供能力目录展示。
import { api } from './client'

export interface ToolDefinition {
  key: string; name: string; description: string; category: string; icon: string; version: string
  output_formats: string[]; available: boolean; unavailable_reason: string | null
  invocation_mode: 'agent' | 'planner'; agent_key: string
  direct_available?: boolean
  direct_supported?: boolean
  sandbox_allow_projects?: boolean
  sandbox_allow_devices?: boolean
}

/** listTools: 读取服务端注册工具的状态与权限信息，不把目录卡片当作已授权执行。 */
export const listTools = () => api<ToolDefinition[]>('/tools')

// 定义模型配置与测试事件类型，解析连接测试的流式响应供模型管理页面展示。
import { authorizedFetch } from './client'

export type ModelType = 'chat' | 'embedding' | 'rerank'
export type ModelProvider = 'ollama' | 'api'
export interface ModelConfig {
  id: string; name: string; model_type: ModelType; provider: ModelProvider
  base_url: string; model_name: string; temperature: number; max_tokens: number
  context_window_tokens: number
  has_api_key: boolean; is_enabled: boolean; is_default: boolean
  feishu_renewal?: { revision: string; members: number; actions: number }
}
export interface ModelTestResult {
  ok: boolean; summary: string; latency_ms: number; reply?: string; dimensions?: number
  first_content_ms?: number
  results?: { index: number; relevance_score: number }[]; method?: string
  diagnostics?: { requested_context: number; upstream_total_ms?: number; prepare_ms?: number
    prompt_eval_ms?: number; generation_ms?: number; other_ms?: number; input_tokens?: number; output_tokens?: number }
}
export type ModelTestEvent = { type: 'status'; phase: string; message: string; service_online?: boolean }
  | { type: 'delta'; text: string; first_content_ms: number }
  | { type: 'heartbeat'; elapsed_ms: number }
  | { type: 'result'; result: ModelTestResult }
  | { type: 'error'; code: string; message: string }

/** 消费模型测试 SSE，转发阶段与增量，只有 result 事件才返回成功结果；结束时释放读取器。 */
export async function streamModelTest(id: string, signal: AbortSignal, onEvent: (event: ModelTestEvent) => void): Promise<ModelTestResult> {
  const response = await authorizedFetch(`/model-configs/${id}/test-stream`, { method: 'POST', signal })
  if (!response.headers.get('Content-Type')?.includes('text/event-stream') || !response.body) throw new Error('模型测试未返回有效的响应流')
  const reader = response.body.getReader(), decoder = new TextDecoder()
  let pending = ''
  try {
    while (true) {
      const { done, value } = await reader.read()
      pending += decoder.decode(value, { stream: !done })
      pending = pending.replace(/\r\n/g, '\n')
      if (pending.length > 65536) throw new Error('模型测试响应过大')
      let boundary: number
      while ((boundary = pending.indexOf('\n\n')) !== -1) {
        const frame = pending.slice(0, boundary); pending = pending.slice(boundary + 2)
        const data = frame.split('\n').filter(/** 只保留 SSE 的 data 行，忽略事件注释与其他帧字段。 */ line => line.startsWith('data:')).map(/** 移除 data 前缀并保留多行正文，拼接后再解析单个 SSE 事件。 */ line => line.slice(5).trimStart()).join('\n')
        if (!data) continue
        const event: ModelTestEvent = JSON.parse(data)
        if (event.type === 'error') throw new Error(event.message)
        onEvent(event)
        if (event.type === 'result') return event.result
      }
      if (done) throw new Error('模型响应在完成前中断，本次测试未成功')
    }
  } finally { await reader.cancel().catch(/** 读取器清理失败不覆盖原始流结果，随后仍会释放读取锁。 */ () => {}); reader.releaseLock() }
}
export const modelTypes: { value: ModelType; label: string }[] = [
  { value: 'chat', label: '对话模型' }, { value: 'embedding', label: '嵌入模型' }, { value: 'rerank', label: '重排序模型' },
]


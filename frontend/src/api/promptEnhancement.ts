// 提交输入草稿进行润色，解析服务端事件流并在生成完成后返回可替换的文本。
import { authorizedFetch } from './client'
import type { ChatMode } from './conversation'
import { textLength } from '../lib/textLength'

/** 读取润色终态；心跳不改写输入，流中断或失败时拒绝返回部分结果。 */
export async function enhancePrompt(body: { model_config_id: string; content: string; max_length: 6000 | 20000; chat_mode: ChatMode },
  signal: AbortSignal): Promise<string> {
  const response = await authorizedFetch('/conversations/enhance-prompt', { method: 'POST', body: JSON.stringify(body), signal })
  if (!response.body || !response.headers.get('content-type')?.includes('text/event-stream')) throw new Error('增强服务未返回有效响应')
  const reader = response.body.getReader(), decoder = new TextDecoder()
  let pending = ''
  try {
    while (true) {
      const { done, value } = await reader.read()
      pending += decoder.decode(value, { stream: !done })
      pending = pending.replace(/\r\n/g, '\n')
      if (pending.length > 1024 * 1024) throw new Error('增强结果过大，原文已保留')
      let boundary: number
      while ((boundary = pending.indexOf('\n\n')) !== -1) {
        const frame = pending.slice(0, boundary); pending = pending.slice(boundary + 2)
        const data = frame.split('\n').filter(/** 只解析 SSE 数据行，忽略心跳注释及其他字段。 */ line => line.startsWith('data:'))
          .map(/** 去除字段前缀并拼接跨行的 JSON 数据。 */ line => line.slice(5).trimStart()).join('\n')
        if (!data) continue
        const event = JSON.parse(data)
        if (event.type === 'error') throw new Error(typeof event.message === 'string' ? event.message : '增强失败，原文已保留')
        if (event.type === 'completed') {
          if (typeof event.content !== 'string' || !event.content.trim() || textLength(event.content) > body.max_length || event.content.includes('\0')) {
            throw new Error('增强结果无效，原文已保留')
          }
          return event.content
        }
      }
      if (done) throw new Error('增强连接在完成前中断，原文已保留，请重试')
    }
  } finally {
    await reader.cancel().catch(/** 清理读取器失败不覆盖真正的取消或上游错误。 */ () => {})
    reader.releaseLock()
  }
}

// 在页面间暂存准备加入个人记忆的消息内容和来源标识，支持清除草稿。
import { defineStore } from 'pinia'
import { ref } from 'vue'

/** useMemoryDraft: 建立个人记忆草稿的 Pinia 状态与操作；只在调用动作时访问服务端。 */
export const useMemoryDraft = defineStore('memoryDraft', () => {
  const draft = ref<{ content: string; message_id: string } | null>(null)
  /** 清空跨页面暂存的记忆草稿，退出或账号切换时避免带入旧消息。 */
  function clear() { draft.value = null }
  return { draft, clear }
})

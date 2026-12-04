// 管理个人会话列表、分页与创建操作，供工作台和历史侧栏共享。
import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { api, type Page } from '../api/client'
import type { ChatMode } from '../api/conversation'

export interface Conversation { project_workspace_id?: string | null; project_workspace_name?: string | null; project_workspace_archived?: boolean; workspace_revision?: number; source_conversation_id?: string; id: string; title: string; updated_at: string; created_at: string; model_config_id: string | null; agent_key: string | null; skill_id?: string | null; chat_mode: ChatMode; knowledge_base_ids?: string[] }
/** useConversations: 建立个人会话历史的 Pinia 状态与操作；只在调用动作时访问服务端。 */
export const useConversations = defineStore('conversations', () => {
  const items = ref<Conversation[]>([])
  const total = ref(0), page = ref(1), loading = ref(false)
  let loadEpoch = 0
  /** hasMore: 比较已加载数量与服务端总数，决定是否还能请求下一页。 */
  const hasMore = computed(() => items.value.length < total.value)
  /** 使用加载代次丢弃过期结果，下一页按会话 ID 合并去重。 */
  async function fetchPage(number: number) {
    const epoch = ++loadEpoch
    loading.value = true
    try {
      const data = await api<Page<Conversation>>(`/conversations?page=${number}`)
      if (epoch !== loadEpoch) return
      items.value = number === 1 ? data.items : [...new Map([...items.value, ...data.items].map(/** 按稳定 ID 建立去重键值对，合并记录时采用同 ID 的最新数据。 */ item => [item.id, item])).values()]
      total.value = data.items.length ? data.total : items.value.length; page.value = number
    } finally { if (epoch === loadEpoch) loading.value = false }
  }
  /** 从第一页重新加载个人历史，适用于新建、归档或标题更新后的同步。 */
  async function load() { await fetchPage(1) }
  /** 清理身份相关状态，并使退出前尚未返回的历史请求失效。 */
  function clear() { loadEpoch++; items.value = []; total.value = 0; page.value = 1; loading.value = false }
  /** 仅在未加载且还有更多历史时请求下一页。 */
  async function loadMore() { if (!loading.value && hasMore.value) await fetchPage(page.value + 1) }
  /** 携带当前模型、技能和 Ask/Plan 选择创建会话，再刷新历史；创建本身不运行模型。 */
  async function create(modelConfigId?: string | null, skillId?: string | null, chatMode: ChatMode = 'ask', knowledgeBaseIds: string[] = [], workspaceId?: string | null, createRequestId?: string) {
    const body = { project_workspace_id: workspaceId, client_request_id: createRequestId ?? crypto.randomUUID(), title: '新会话', chat_mode: chatMode, knowledge_base_ids: knowledgeBaseIds, ...(modelConfigId !== undefined ? { model_config_id: modelConfigId } : {}), ...(skillId ? { skill_id: skillId } : {}) }
    const item = await api<Conversation>('/conversations', { method: 'POST', body: JSON.stringify(body) })
    // 会话已创建。侧栏刷新独立进行，读取历史失败时仍把新 ID 交给编辑器。
    void load().catch(() => {})
    return item
  }
  return { items, load, create, total, loading, hasMore, loadMore, clear }
})

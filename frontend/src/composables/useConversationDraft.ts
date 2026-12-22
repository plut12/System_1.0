// 将会话输入与草稿存储同步，使切换会话或重载后可以恢复编辑内容。
import { watch, type Ref } from 'vue'
import { useAuth } from '../stores/auth'
import type { Attachment } from '../api/conversation'
import { draftKey, draftGeneration, readConversationDraft, writeConversationDraft, type SourceRef } from '../lib/conversationDrafts'

/** 专家页面按会话隔离；交接时明确传入的草稿优先于本地保存的输入。 */
export function useConversationDraft(conversationId: string, text: Ref<string>, attachments: Ref<Attachment[]>, source?: Ref<SourceRef | undefined>) {
  const auth = useAuth(), generation = draftGeneration()
  const key = draftKey(auth.user?.org.id || '', auth.user?.membership_id || '', conversationId)
  if (!text.value && !attachments.value.length && !source?.value) {
    const saved = readConversationDraft(key)
    text.value = saved.text; attachments.value = saved.attachments
    if (source) source.value = saved.source
  }
  let revision = 0
  // 仅保存外部来源的引用和有效期，资料正文留在服务端。
  watch([text, attachments, ...(source ? [source] : [])], () => {
    revision++
    if (auth.can('chat:use')) writeConversationDraft(key, { text: text.value, attachments: attachments.value, source: source?.value }, generation)
  }, { flush: 'sync', deep: true, immediate: true })
  return {
    // 取得提交时的草稿修订号，用于响应返回后的比较。
    revision: () => revision,
    // 仅在提交期间身份和草稿均未改变时消费已发送内容，保留后续编辑。
    consume: (submittedRevision: number, includeAttachments = true) => {
      if (revision !== submittedRevision || generation !== draftGeneration()) return
      text.value = ''
      if (includeAttachments) attachments.value = []
    },
  }
}

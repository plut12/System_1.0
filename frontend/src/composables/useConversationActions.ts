import { h, ref } from 'vue'
import { NInput, useDialog, useMessage } from 'naive-ui'
import { useRoute, useRouter } from 'vue-router'
import { currentAuthGeneration } from '../api/client'
import { useConversations, type Conversation } from '../stores/conversations'
import { useSidebarHistory } from '../stores/sidebarHistory'

export function useConversationActions() {
  const route = useRoute(), router = useRouter()
  const dialog = useDialog(), toast = useMessage()
  const chats = useConversations(), history = useSidebarHistory()

  function refreshHistory() {
    // The layout refreshes all sidebar lists when the conversation list changes.
    void chats.load().catch(() => history.refresh())
  }

  function rename(item: Pick<Conversation, 'id' | 'title'>) {
    const title = ref(item.title)
    const generation = currentAuthGeneration()
    const prompt = dialog.create({
      title: '重命名会话', positiveText: '保存', negativeText: '取消', maskClosable: false,
      content: () => h(NInput, {
        value: title.value, maxlength: 120, autofocus: true, disabled: prompt.loading,
        placeholder: '会话标题', inputProps: { 'aria-label': '会话标题' },
        'onUpdate:value': value => { title.value = value },
      }),
      onPositiveClick: async () => {
        if (prompt.loading) return false
        if (generation !== currentAuthGeneration()) return
        if (!title.value.trim()) { toast.warning('请输入会话标题'); return false }
        prompt.loading = true
        try {
          await chats.rename(item.id, title.value.trim())
          refreshHistory()
        } catch (error) {
          toast.error((error as Error).message)
          return false
        } finally {
          prompt.loading = false
        }
      },
    })
  }

  function archive(item: Pick<Conversation, 'id' | 'title'>) {
    const generation = currentAuthGeneration()
    const prompt = dialog.warning({
      title: '归档这次会话？', positiveText: '归档', negativeText: '取消', maskClosable: false,
      content: `「${item.title}」将从侧栏移除，可在「搜索会话与归档」中恢复。`,
      onPositiveClick: async () => {
        if (prompt.loading) return false
        if (generation !== currentAuthGeneration()) return
        prompt.loading = true
        try {
          await chats.archive(item.id)
          refreshHistory()
          if (route.params.id === item.id) await router.push('/')
        } catch (error) {
          toast.error((error as Error).message)
          return false
        } finally {
          prompt.loading = false
        }
      },
    })
  }

  return { rename, archive }
}

// 管理可预览文档、已打开的标签和当前选项，供会话与预览面板共享状态。
import { computed, ref, shallowRef, watch, type Ref } from 'vue'
import type { Attachment, ChatMessage } from '../api/conversation'
import type { TaskRun } from '../api/tasks'

export interface PreviewDocument {
  key: string
  title: string
  label: string
  file: Attachment
}

/** 文件按运行实际保存顺序排列，不以文件名字典序推断版本。 */
export const isMarkdownFile = (file: Attachment) => /\.(md|markdown)$/i.test(file.name) && file.status === 'ready'

/** 协调完成事件与历史恢复；每个交付物只自动打开一次，尊重手动关闭和版本切换。 */
export function useDocumentPreview(conversationId: Ref<string>, messages: Ref<ChatMessage[]>, includeAgentRuns = false) {
  const documents = ref<PreviewDocument[]>([]), activeKey = ref(''), opened = ref(false)
  const runs = shallowRef<Record<string, TaskRun>>({})
  const manual = shallowRef<Record<string, PreviewDocument>>({})
  const seen = new Set<string>()
  // 按活动标签定位正在预览的文稿。
  const activeDocument = computed(() => documents.value.find(item => item.key === activeKey.value))

  /** 已打开的标签与可添加产物分开；打开相同产物只激活，不创建重复标签。 */
  function show(items: PreviewDocument[], key: string) {
    // 按键找到请求打开的文稿。
    const item = items.find(value => value.key === key)
    if (!item) return
    // 查找文稿在已打开标签中的位置。
    const index = documents.value.findIndex(value => value.key === key)
    if (index < 0) documents.value = [...documents.value, item]
    else /* 按键替换文稿元数据，保留其他标签。 */ documents.value = documents.value.map(value => value.key === key ? item : value)
    activeKey.value = key; opened.value = true
  }

  /** 只收集真实文件元数据，正文、标题和文件名链接都不能替代附件。 */
  function messageDocuments(message: ChatMessage): PreviewDocument[] {
    const run = message.run?.task_run_id ? runs.value[message.run.task_run_id] : undefined
    const candidates = run?.code ? run.state.artifacts : [...(run?.state.artifacts || []), ...(message.attachments || [])]
    const files = [...new Map(candidates
      .filter(isMarkdownFile).map(/* 以文件标识合并候选产物。 */ file => [file.id, file])).values()]
    // 按运行状态与产物位置生成可预览文稿的标题和标签。
    return files.map((file, index) => ({ key: file.id, title: file.name, file,
      label: run?.code ? '正式交付' : run ? run.status === 'completed' && index === files.length - 1 ? '最终报告' : '报告版本' : '文档附件' }))
  }

  /** 产物池只包含助手交付的实际文件；普通回答及用户上传资料均不进入其中。 */
  const availableDocuments = computed(() => {
    const pool = new Map<string, PreviewDocument>()
    for (const message of messages.value) {
      if (message.role !== 'assistant' || (!includeAgentRuns && message.run?.agent_key)) continue
      // 将当前候选文稿补入按键索引。
      messageDocuments(message).forEach(item => pool.set(item.key, item))
    }
    for (const item of Object.values(manual.value)) if (!pool.has(item.key)) pool.set(item.key, item)
    return [...pool.values()]
  })

  /** 添加到标签栏可选择现有产物；该动作不生成文件，也不触发模型调用。 */
  function addDocument(key: string) { show(availableDocuments.value, key) }

  /** 关闭活动标签后选择右侧相邻标签，再回退到左侧；最后一个关闭后保留添加入口。 */
  function closeDocument(key: string) {
    // 定位即将关闭的文稿，供选择相邻标签。
    const index = documents.value.findIndex(item => item.key === key)
    if (index < 0) return
    // 从已打开集合中移除关闭的文稿。
    documents.value = documents.value.filter(item => item.key !== key)
    if (activeKey.value === key) activeKey.value = documents.value[index]?.key || documents.value[index - 1]?.key || ''
  }

  /** 仅最新一轮完成后自动打开，旧任务请求的返回顺序不能覆盖较新回答。 */
  function syncCompleted() {
    // 在助手消息中查找关联文稿。
    const message = [...messages.value].reverse().find(item => item.role === 'assistant')
    if (!message || message.status !== 'complete' || (!includeAgentRuns && message.run?.agent_key)) return
    const runId = message.run?.task_run_id
    if (runId && runs.value[runId]?.status !== 'completed') return
    const items = messageDocuments(message), key = items.at(-1)?.key
    if (!key) return
    const marker = `${message.id}:${key}`
    if (seen.has(marker)) return
    seen.add(marker); show(items, key)
  }

  /** 接收真实任务状态，终态后才把最后一个 Markdown 作为最终报告。 */
  function acceptRun(run: TaskRun) {
    if (run.conversation_id !== conversationId.value) return
    if (run.code) {
      const artifacts = run.status === 'completed' && !run.code.unknown ?
        run.state.artifacts.filter(file => run.state.final_file_ids?.includes(file.id)) : []
      run = { ...run, state: { ...run.state, artifacts } }
    }
    runs.value = { ...runs.value, [run.id]: run }; syncCompleted()
  }

  /** 文件卡片显式打开任意版本；进行中的文件也能查看，但不会冒充最终报告。 */
  function previewFile(file: Attachment) {
    if (!isMarkdownFile(file)) return
    // 找到生成该文件的任务运行，以恢复预览元数据。
    const run = Object.values(runs.value).find(item => item.state.artifacts.some(value => value.id === file.id))
    const files = run?.state.artifacts.filter(isMarkdownFile) || [file]
    // 为该批产物生成可打开的预览条目。
    const items = files.map((value, index) => ({ key: value.id, title: value.name, file: value,
      label: run?.code ? '正式交付' : run ? run.status === 'completed' && index === files.length - 1 ? '最终报告' : '报告版本' : '文档附件' }))
    if (!run) manual.value = { ...manual.value, [file.id]: items[0]! }
    show(items, file.id)
  }

  // 切换会话时关闭预览并清除标签、运行和手动加入的文稿。
  watch(conversationId, () => {
    opened.value = false; documents.value = []; activeKey.value = ''; runs.value = {}; manual.value = {}; seen.clear()
  }, { flush: 'sync' })
  // 正文流式增量无需参与文档判断；真实附件的迟到或就绪状态变化仍可触发同步。
  // 监听消息与附件的关键字段，触发可预览文稿更新。
  watch(() => messages.value.map(item => [item.id, item.status, item.run?.task_run_id,
    item.attachments?.map(/* 仅跟踪影响文件展示的标识、名称和状态。 */ file => [file.id, file.name, file.status])]), syncCompleted, { flush: 'post' })
  return { documents, availableDocuments, activeKey, opened, activeDocument, acceptRun, previewFile, addDocument, closeDocument }
}

// 根据文档状态选择可执行的批量操作，逐项提交请求并记录成功、跳过和失败。
import type { KnowledgeDocument } from '../api/rag'

export type BatchAction = 'reindex' | 'retry' | 'remove'
export type BatchDocument = Pick<KnowledgeDocument, 'id' | 'name' | 'status' | 'file_status'>
export interface BatchResult {
  action: BatchAction
  succeeded: BatchDocument[]
  failed: { document: BatchDocument; message: string }[]
  skipped: BatchDocument[]
  unsubmitted: BatchDocument[]
}

/** 重新索引和重试只提交有效原件，处理中记录由原任务继续；移出可取消在途索引。 */
export function canBatchDocument(action: BatchAction, document: BatchDocument): boolean {
  if (document.status === 'deleted') return false
  if (action === 'remove') return true
  return document.file_status === 'ready' && !['queued', 'running'].includes(document.status)
    && (action !== 'retry' || document.status === 'failed')
}

/** 逐项等待真实接口，保留部分失败；停止或离页后不再提交剩余项。 */
export async function runDocumentBatch(
  action: BatchAction,
  documents: BatchDocument[],
  perform: (document: BatchDocument) => Promise<unknown>,
  progress: (completed: number, total: number) => void,
  shouldContinue: () => boolean,
): Promise<BatchResult> {
  // 按操作所需条件筛选可执行的文档。
  const eligible = documents.filter(document => canBatchDocument(action, document))
  const result: BatchResult = {
    action, succeeded: [], failed: [],
    skipped: documents.filter(/* 单独登记不符合所选操作条件的文档。 */ document => !canBatchDocument(action, document)), unsubmitted: [],
  }
  progress(0, eligible.length)
  for (let index = 0; index < eligible.length; index++) {
    if (!shouldContinue()) { result.unsubmitted = eligible.slice(index); break }
    const document = eligible[index]!
    try { await perform(document); result.succeeded.push(document) }
    catch (error) { result.failed.push({ document, message: error instanceof Error ? error.message : '操作失败，请稍后重试' }) }
    progress(index + 1, eligible.length)
  }
  return result
}

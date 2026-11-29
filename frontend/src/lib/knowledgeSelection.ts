// 计算知识库多选结果并检查选择上限，供选择弹窗判断是否需要提交变更。
export const knowledgeSelectionLimit = 20

/** 批量操作只影响给定结果，筛选外选择保留；超限时整次操作不应用。 */
export function updateKnowledgeSelection(current: string[], targets: string[], checked: boolean): { ids: string[]; error: string } {
  const selected = new Set(current), affected = new Set(targets)
  for (const id of affected) checked ? selected.add(id) : selected.delete(id)
  if (selected.size > knowledgeSelectionLimit) return { ids: [...new Set(current)], error: '最多选择 20 个知识库，请缩小选择范围。' }
  return { ids: [...selected], error: '' }
}

// 按成员集合比较两次知识库选择，忽略原始顺序和重复项。
export function sameKnowledgeSelection(left: string[], right: string[]): boolean {
  const ids = new Set(left), other = new Set(right)
  // 检查选择集合中的每个标识在另一集合中也存在。
  return ids.size === other.size && [...ids].every(id => other.has(id))
}

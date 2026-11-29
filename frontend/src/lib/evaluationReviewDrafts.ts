// 按试次和修订号暂存人工复核草稿，在登录身份或授权范围变化时清除旧数据。
export interface ReviewDraft {
  decision: string
  comment: string
  scores: Record<string, number>
}

/** 复核草稿仅保存在页面内存中，身份或授权版本变化时立即清除。 */
export function createReviewDrafts() {
  let scope = ''
  const entries = new Map<string, { revision: number; value: ReviewDraft }>()
  // 复制评分对象，避免某次表单修改意外影响已保存的复核草稿。
  const clone = (value: ReviewDraft): ReviewDraft => ({ ...value, scores: { ...value.scores } })
  return {
    // 身份或权限范围发生变化时清空全部复核草稿，防止跨账号带入评语。
    setScope(next: string) { if (scope !== next) { scope = next; entries.clear() } },
    // 按试次标识和修订号保存一份独立草稿副本。
    save(id: string, revision: number, value: ReviewDraft) {
      if (scope && id) entries.set(id, { revision, value: clone(value) })
    },
    // 只恢复与当前修订号匹配的草稿，服务端版本变化后移除旧稿。
    get(id: string, revision: number) {
      const saved = entries.get(id)
      if (saved?.revision !== revision) { entries.delete(id); return undefined }
      return clone(saved.value)
    },
    // 移除指定试次的复核草稿，通常在提交成功后调用。
    remove(id: string) { entries.delete(id) },
    // 清空所有临时复核内容，供页面销毁或身份变化时使用。
    clear() { entries.clear(); scope = '' },
  }
}

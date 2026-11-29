// 封装个人能力库的查询、添加和移除请求，供目录页面维护收藏。
import { api, authorizedFetch } from './client'

export type LibraryKind = 'agents' | 'skills'
export interface LibraryItem { kind: LibraryKind; definition_id: string; added_version: number; created_at: string }
/** listLibrary: 分页读取当前成员已添加的专家或技能，个人引用与组织定义分开。 */
export const listLibrary = (signal?: AbortSignal) => api<{ items: LibraryItem[] }>('/capability-library', { signal })
/** addToLibrary: 把指定定义幂等加入个人能力库，不触发安装、召唤或模型执行。 */
export const addToLibrary = (kind: LibraryKind, id: string) => api<LibraryItem>(`/capability-library/${kind}/${encodeURIComponent(id)}`, { method: 'POST' })
/** 删除本人快捷引用，保留目标定义和已有会话。 */
export async function removeFromLibrary(kind: LibraryKind, id: string): Promise<void> {
  await authorizedFetch(`/capability-library/${kind}/${encodeURIComponent(id)}`, { method: 'DELETE' })
}

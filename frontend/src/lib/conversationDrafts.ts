// 按组织、成员和会话保存输入草稿，支持浏览器存储不可用时在内存中继续编辑。
import type { Attachment, ChatSkill, SkillValue } from '../api/conversation'
import type { CapabilityChoice } from '../api/turnCapabilities'

export interface DraftExpert { key: string; name: string; releaseId?: string }
export type EntryScene = 'chat' | 'expert'
export interface InitialExpertSubmission { text: string; attachmentIds: string[] }
export interface SkillArgumentDraft { releaseId: string; values: Record<string, SkillValue> }
export interface ConversationDraft { text: string; attachments: Attachment[]; expert?: DraftExpert; entryScene?: EntryScene; capability?: CapabilityChoice; defaultSkill?: ChatSkill; skillArguments?: SkillArgumentDraft; readAttachments?: boolean; workspace?: { id: string; name: string } }
const prefix = 'haigong:conversation-draft:v1:'
const fallback = new Map<string, ConversationDraft>()
const failedFirstSubmissions = new Map<string, string[]>()
let generation = 0
// 读取草稿清理代次，供仍挂载的编辑器判断自己是否已经失效。
export const draftGeneration = () => generation
// 用组织、成员和会话标识生成独立草稿键，避免跨账号恢复输入。
export function draftKey(org: string, member: string, conversation: string) {
  return org && member ? prefix + JSON.stringify([org, member, conversation || 'new']) : ''
}
// 超长的旧存储条目按字符截取，长度合法的草稿完整保留。
function storedText(value: unknown): string {
  if (typeof value !== 'string') return ''
  if (value.length <= 20_000) return value
  return Array.from(value).slice(0, 20_000).join('')
}
// 校验并规范化从存储读出的草稿字段，过滤损坏或意外的数据。
function normalize(value: unknown): ConversationDraft {
  const row = value as Partial<ConversationDraft> | null
  const expert = row?.expert
  const skill = row?.defaultSkill
  const args = row?.skillArguments
  return {
    ...(row?.entryScene === 'chat' || row?.entryScene === 'expert' ? { entryScene: row.entryScene } : {}),
    ...(typeof expert?.key === 'string' && expert.key && typeof expert.name === 'string' && expert.name
      ? { expert: { key: expert.key, name: expert.name, releaseId: typeof expert.releaseId === 'string' ? expert.releaseId : undefined } }
      : {}),
    ...(typeof row?.workspace?.id === 'string' && typeof row.workspace.name === 'string' ? { workspace: { id: row.workspace.id, name: row.workspace.name } } : {}),
    ...(typeof skill?.id === 'string' && typeof skill.key === 'string' && typeof skill.name === 'string'
      && Number.isSafeInteger(skill.version) && skill.version > 0 && (skill.release_id === undefined || typeof skill.release_id === 'string')
      ? { defaultSkill: skill } : {}),
    ...(typeof args?.releaseId === 'string' && args.values && typeof args.values === 'object' && !Array.isArray(args.values)
      ? { skillArguments: { releaseId: args.releaseId, values: Object.fromEntries(Object.entries(args.values)
        .filter(([, entry]) => typeof entry === 'boolean' || (typeof entry === 'number' && Number.isFinite(entry))
          || (typeof entry === 'string' && entry.length <= 4000)).slice(0, 16)) } } : {}),
    ...(row?.attachments?.length && typeof row.readAttachments === 'boolean' ? { readAttachments: row.readAttachments } : {}),
    ...(row?.capability?.selection && ['skill','expert','tool','review'].includes(row.capability.selection.kind)
        && typeof row.capability.selection.key === 'string' && typeof row.capability.label === 'string'
        ? { capability: row.capability } : {}),
    text: storedText(row?.text),
    attachments: Array.isArray(row?.attachments) ? row.attachments.filter(/* 校验本地草稿附件结构，跳过缺失必要字段的条目。 */ (file): file is Attachment =>
      !!file && typeof file.id === 'string' && typeof file.name === 'string' && typeof file.size_bytes === 'number'
      && Number.isFinite(file.size_bytes) && typeof file.status === 'string').slice(0, 10).map(/* 只持久化恢复附件所需的标识、名称、大小与状态。 */ file => ({
        id: file.id, name: file.name, size_bytes: file.size_bytes, status: file.status,
        ...(typeof file.workspace_source_id === 'string' ? { workspace_source_id:file.workspace_source_id } : {}),
        ...(typeof file.workspace_entry_id === 'string' ? { workspace_entry_id:file.workspace_entry_id } : {}),
        ...(typeof file.workspace_source_name === 'string' ? { workspace_source_name:file.workspace_source_name } : {}),
      })) : [],
  }
}
// 优先恢复匹配身份的草稿，在浏览器存储不可用时使用内存副本。
export function readConversationDraft(key: string): ConversationDraft {
  if (!key) return normalize(null)
  if (fallback.has(key)) return normalize(fallback.get(key))
  try { return normalize(JSON.parse(sessionStorage.getItem(key) || 'null')) } catch { return normalize(null) }
}
/** 草稿仅在当前标签页保存，下载与消息提交仍需通过服务端授权。 */
export function writeConversationDraft(key: string, draft: ConversationDraft, expectedGeneration = generation) {
  if (!key || expectedGeneration !== generation) return
  const clean = normalize(draft)
  fallback.set(key, clean)
  try {
    if (!clean.text && !clean.attachments.length && !clean.expert && clean.entryScene !== 'expert' && !clean.capability && !clean.defaultSkill && !clean.skillArguments && !clean.workspace) sessionStorage.removeItem(key)
    else sessionStorage.setItem(key, JSON.stringify(clean))
  } catch { /* 标签页存储已满或不可用时，仍可在当前页面从内存恢复草稿。 */ }
}

function firstSubmissionKey(org: string, member: string) {
  const scope = draftKey(org, member, '')
  return scope ? scope + ':first-submission-failures' : ''
}

function firstSubmissionFailures(key: string): string[] {
  if (!key) return []
  const cached = failedFirstSubmissions.get(key)
  if (cached) return cached
  try {
    const saved: unknown = JSON.parse(sessionStorage.getItem(key) || '[]')
    return Array.isArray(saved) ? saved.filter((id): id is string => typeof id === 'string' && id !== 'new') : []
  } catch { return [] }
}

// 侧栏索引只保存会话编号，草稿正文仍从该标签页原有的草稿读取。
export function setFirstSubmissionFailed(org: string, member: string, id: string, failed: boolean, expectedGeneration = generation) {
  const key = firstSubmissionKey(org, member)
  if (!key || !id || expectedGeneration !== generation) return
  const ids = firstSubmissionFailures(key)
  if (ids.includes(id) === failed) return
  const remaining = ids.filter(entry => entry !== id)
  const next = failed ? [id, ...remaining] : remaining
  failedFirstSubmissions.set(key, next)
  try {
    if (next.length) sessionStorage.setItem(key, JSON.stringify(next))
    else sessionStorage.removeItem(key)
  } catch { /* 无法写入时仍可在本页恢复。 */ }
}

export function firstSubmissionDrafts(org: string, member: string) {
  return firstSubmissionFailures(firstSubmissionKey(org, member)).flatMap(id => {
    const draft = readConversationDraft(draftKey(org, member, id))
    if (!draft.text.trim() && !draft.attachments.length) return []
    const firstLine = draft.text.trim().split('\n', 1)[0] || draft.attachments[0].name
    return [{ id, label: Array.from(firstLine).slice(0, 64).join('') }]
  })
}

const pendingRequests = new Map<string, { signature: string; id: string }>()
export function existingTaskRequest(key: string, signature: string) {
  if (!key) return undefined
  const entry = key + ':pending-task'
  const cached = pendingRequests.get(entry)
  if (cached?.signature === signature) return cached.id
  try {
    const saved = JSON.parse(sessionStorage.getItem(entry) || 'null')
    if (saved?.signature === signature && typeof saved.id === 'string') return saved.id
  } catch { /* 存储不可用时使用上面的内存副本。 */ }
  return undefined
}
export function pendingRequest(key: string, signature: string, proposedId: string, kind: 'task' | 'note' | 'create' = 'task') {
  if (!key) return proposedId
  const entry = key + ':pending-' + kind
  const cached = pendingRequests.get(entry)
  if (cached?.signature === signature) return cached.id
  let id = proposedId
  try {
    const saved = JSON.parse(sessionStorage.getItem(entry) || 'null')
    if (saved?.signature === signature && typeof saved.id === 'string') id = saved.id
    else sessionStorage.setItem(entry, JSON.stringify({ signature, id }))
  } catch { /* 本标签页仍能复用内存中的请求号。 */ }
  pendingRequests.set(entry, { signature, id })
  return id
}

export function clearPendingRequest(key: string, id: string, kind: 'task' | 'note' | 'create' = 'task') {
  const entry = key + ':pending-' + kind
  if (pendingRequests.get(entry)?.id === id) pendingRequests.delete(entry)
  try {
    if (JSON.parse(sessionStorage.getItem(entry) || 'null')?.id === id) sessionStorage.removeItem(entry)
  } catch { /* 存储不可用时无需清除。 */ }
}
/** 退出或授权变化时先使已挂载的旧编辑器失效，再清理草稿。 */
export function clearConversationDrafts() {
  generation++; fallback.clear(); pendingRequests.clear(); failedFirstSubmissions.clear()
  try {
    for (let index = sessionStorage.length - 1; index >= 0; index--) {
      const key = sessionStorage.key(index)
      if (key?.startsWith(prefix) || key?.startsWith('haigong:workspace-import:')) sessionStorage.removeItem(key)
    }
  } catch { /* 隐私浏览模式下存储接口可能不可用。 */ }
}

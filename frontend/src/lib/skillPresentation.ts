import type { ChatSkill } from '../api/conversation'

const compact = new Intl.NumberFormat('zh-CN', {
  notation: 'compact', maximumFractionDigits: 2, useGrouping: false,
})
const precise = new Intl.NumberFormat('zh-CN')

export function skillCount(value: number, exact = false) {
  if (!Number.isFinite(value) || value < 0) return '—'
  return (exact || value < 10000 ? precise : compact).format(value)
}

export function marketVersion(version?: string | null) {
  const text = version?.trim()
  if (!text) return ''
  return /^\d/.test(text) ? 'v' + text : text
}

export function skillVersion(skill: ChatSkill) {
  return skill.release_no ? '发布 v' + skill.release_no : '修订 v' + skill.version
}

// 列表只省去重复的名称前缀，详情保留来源原文。
export function skillTeaser(name: string, description: string) {
  const original = description.trim()
  const text = original.replace(/^【[^】]{1,16}】\s*/, '')
  if (name && text.startsWith(name)) {
    const rest = text.slice(name.length)
    if (/^\s*[:：]/.test(rest)) return rest.replace(/^\s*[:：]\s*/, '') || original
  }
  return original
}

export function releaseNotes(changelog?: string) {
  const text = changelog?.trim() || ''
  return /^new version[.!]?$/i.test(text) ? '' : text
}

import type { ManagedDefinition } from '../api/definitionCatalog'
import type { AgentFile } from '../api/agentContent'

export const byteLength = (text: string) => new TextEncoder().encode(text).length
export const maxTextBytes = 256 * 1024
export const validKey = (value: string) => /^[a-z][a-z0-9_-]{1,63}$/.test(value.trim())

export function agentForm(row?: ManagedDefinition) {
  return {
    key: row?.key ?? '', name: row?.name ?? '', description: row?.description ?? '',
    instructions: row?.instructions ?? '', is_visible: row?.is_visible ?? true, is_enabled: row?.is_enabled ?? false,
    executor_key: row?.executor_key ?? 'manuscript', executor_version: row?.executor_version ?? 1,
    subtitle: row?.subtitle ?? '', category: row?.category ?? '内容创作', icon: row?.icon ?? 'file-pen',
    tags: [...row?.tags ?? []], examples: [...row?.examples ?? []], abilities: [...row?.abilities ?? []],
    skill_ids: [...row?.skill_ids ?? []],
  }
}

export type AgentForm = ReturnType<typeof agentForm>
export const labels: Record<keyof AgentForm, string> = {
  name: '名称', key: '唯一标识', description: '说明', instructions: '角色指令', subtitle: '简短介绍',
  category: '分类', icon: '图标', tags: '标签', abilities: '能力说明', examples: '示例问题',
  is_visible: '显示状态', is_enabled: '启用状态', executor_key: '执行流程',
  executor_version: '流程版本', skill_ids: '关联 Skill',
}

export function changedFields(form: AgentForm, original: AgentForm) {
  return (Object.keys(labels) as (keyof AgentForm)[]).filter(key =>
    JSON.stringify(form[key]) !== JSON.stringify(original[key]))
}

// 数组按项保留，避免标签中的标点和示例中的换行在打开、保存时改变语义。
export function agentPayload(form: AgentForm, row?: ManagedDefinition, copyKey?: string): Record<string, unknown> {
  const clean = (items: string[]) => items.map(s => s.trim()).filter(Boolean)
  const fields = { ...form, tags: clean(form.tags), examples: clean(form.examples), abilities: clean(form.abilities) }
  if (copyKey) return { ...fields, key: copyKey.trim(), is_enabled: false, is_visible: false }
  if (!row) return fields
  const keys = changedFields(fields, agentForm(row))
  return { expected_version: row.version, key: row.key, ...Object.fromEntries(keys.map(k => [k, fields[k]])) }
}

export function fileKind(file: AgentFile, entryPath: string) {
  if (file.path.endsWith('/plugin.json')) return '插件清单'
  if (file.path === entryPath) return '角色配置'
  if (file.role) return '团队角色'
  if (file.skill) return '技能规程'
  if (file.path.includes('/templates/')) return '交付模板'
  if (file.path.includes('/references/')) return '参考资料'
  return file.text === null ? '附件' : '其他文本'
}

export function shift<T>(items: T[], index: number, offset: number) {
  const next = index + offset
  if (next < 0 || next >= items.length) return
  const [item] = items.splice(index, 1)
  items.splice(next, 0, item)
}

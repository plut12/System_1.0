import type { AgentDefinition, ResearchGuide } from '../api/agents'
import { textLength } from './textLength'

export function taskGuide(agent: AgentDefinition) {
  const guide = agent.research_guide
  if (!guide?.choices.length || agent.key.endsWith('-text')) return
  if (agent.expert_type === 'team' ? !guide.lead : !!guide.lead) return
  return guide
}

const chat = { value: 'chat', label: '对话', request: '仅在对话中回复，无需生成文件。' }
const authorOutputs = [
  chat,
  { value: 'markdown', label: 'Markdown 主稿', request: '请保存一份 Markdown 主稿。' },
  { value: 'word', label: 'Word', request: '请保存 Markdown 主稿，并从该稿导出 Word 文件。' },
  { value: 'pdf', label: 'PDF', request: '请保存 Markdown 主稿，并从该稿导出 PDF 文件。' },
]
const reviewOutputs = [
  chat,
  { value: 'markdown', label: 'Markdown 问题单', request: '请另存 Markdown 问题单，保留作者原稿。' },
]
const fundingOutputs = [
  chat,
  { value: 'markdown', label: 'Markdown 工作材料', request: '请将本轮获准的工作材料另存为 Markdown。' },
]

export function taskOutputs(code: string) {
  if (code === 'R12') return reviewOutputs
  if (['R13', 'R14', 'R15'].includes(code)) return fundingOutputs
  return authorOutputs
}

interface TaskFields {
  choice: string
  output: string
  project: string
  source: string
  range: string
  details?: Record<string, string>
}
export function taskPrompt(guide: ResearchGuide, fields: TaskFields) {
  const choice = guide.choices.find(c => c.name === fields.choice)
  const output = taskOutputs(guide.code).find(o => o.value === fields.output)
  if (!choice || !output) return ''
  const details = (guide.fields ?? []).flatMap(({ key, label }) => {
    const value = fields.details?.[key]?.trim()
    return value ? [label + '　' + value] : []
  })
  return [
    '本次任务　' + choice.name,
    fields.project.trim() && '项目名称　' + fields.project.trim(),
    fields.source.trim() && '材料来源与版本　' + fields.source.trim(),
    fields.range.trim() && '日期或范围　' + fields.range.trim(),
    ...details,
    choice.instruction,
    output.request,
  ].filter(Boolean).join('\n')
}

// 仅追加完整段落，不截断原稿。已有同一段时仍可切回对应专家。
export function appendTask(current: string, prompt: string) {
  const task = prompt.trim()
  const lines = (value: string) => '\n' + value.trim().replace(/\r\n?/g, '\n') + '\n'
  if (!task || lines(current).includes(lines(task))) return current
  const next = current ? current + '\n\n' + task : task
  return textLength(next) <= 6000 ? next : null
}

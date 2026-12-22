import { BookOpen, Bot, ChartColumn, FilePenLine, FlaskConical, Lightbulb, UsersRound } from 'lucide-vue-next'

export const agentIcons = [
  { key: 'file-pen', name: '文稿', icon: FilePenLine },
  { key: 'bot', name: '助手', icon: Bot },
  { key: 'book', name: '知识', icon: BookOpen },
  { key: 'flask', name: '研究', icon: FlaskConical },
  { key: 'chart', name: '分析', icon: ChartColumn },
  { key: 'lightbulb', name: '创意', icon: Lightbulb },
  { key: 'users', name: '团队', icon: UsersRound },
]

export function agentIcon(key?: string, team = false) {
  if (team && (!key || key === 'file-pen')) return UsersRound
  return agentIcons.find(option => option.key === key)?.icon || FilePenLine
}

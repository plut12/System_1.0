import type { TaskRun } from '../api/tasks'

/** 缺失账号、参数或单次确认摘要时，界面只允许刷新或拒绝。 */
export function feishuCliApproval(pending: TaskRun['state']['pending']) {
  const authorization = pending?.authorization
  const scope = authorization?.scope, digest = authorization?.arguments_sha256
  const argv = pending?.arguments?.argv
  const local = scope?.risk === 'schema' || scope?.risk === 'help'
  const highRisk = scope?.risk === 'high-risk-write'
  if (pending?.name !== 'lark_cli' || authorization?.restricted !== true
    || typeof scope?.account_label !== 'string' || !scope.account_label.trim()
    || typeof scope.skill !== 'string' || !scope.skill.trim()
    || (scope.effect !== 'write' && scope.effect !== 'read')
    || (scope.risk !== undefined && scope.risk !== scope.effect && !(highRisk && scope.effect === 'write')
      && !(local && scope.effect === 'read'))
    || !Array.isArray(argv) || argv.length < 2 || !argv.every(value => typeof value === 'string' && value)
    || typeof digest !== 'string' || !/^[a-f0-9]{64}$/.test(digest)) return
  const suffix = local ? (scope.risk === 'schema' && argv[0] === 'event' ? ['--json'] : [])
    : ['--as', 'user', ...(highRisk ? ['--yes'] : [])]
  const command: string[] = ['lark-cli', ...argv, ...suffix]
  const display = command.map((arg, i) => {
    if (/^--[a-z0-9-]+$/.test(arg)) return '\n  ' + arg
    const token = /^[a-zA-Z0-9+_.:-]+$/.test(arg) ? arg : JSON.stringify(arg)
    return (i ? ' ' : '') + token
  }).join('')
  const value = (flag: string) => argv.includes(flag) ? argv[argv.indexOf(flag) + 1] as string : undefined
  let message
  if (scope.effect === 'write' && argv[0] === 'im' && argv[1] === '+messages-send') {
    const user = value('--user-id'), chat = value('--chat-id')
    const recipient = user === 'me' ? '当前账号本人（' + scope.account_label + '）'
      : user ? '用户 ' + user : chat ? '会话 ' + chat : undefined
    const body = value('--markdown') || value('--text') || value('--content')
    if (recipient && body) message = { recipient, body }
  }
  return { account: scope.account_label, skill: scope.resolved_skill || scope.skill, effect: scope.effect,
    highRisk, local, digest, command, display, message }
}

const sources: Record<string, string> = {
  arxiv: 'arXiv · 论文', crossref: 'Crossref · 出版物', github: 'GitHub · 开源项目', wikipedia: 'Wikipedia · 百科',
}

export function feishuSearchApproval(pending: TaskRun['state']['pending']) {
  const auth = pending?.authorization, scope = auth?.scope, args = pending?.arguments
  const digest = pending?.confirmation_digest
  if (pending?.name !== 'web_search' || scope?.kind !== 'feishu_search' || !auth?.restricted ||
      !digest || !/^[a-f0-9]{64}$/.test(digest) || digest !== auth.arguments_sha256 ||
      !pending.allowed_decisions?.includes('allow_once') || !scope.source || !Object.hasOwn(sources, scope.source) ||
      args?.source !== scope.source || typeof args.query !== 'string' || !args.query.trim() ||
      !Number.isInteger(args.limit) || typeof args.limit !== 'number' || args.limit < 1 || args.limit > 8) return
  const dates = scope.date_window
  if (args.days != null || dates != null) {
    if (!Array.isArray(dates) || dates.length !== 2 || dates.some(d => !/^\d{4}-\d{2}-\d{2}$/.test(d))
        || !Number.isInteger(args.days) || dates[0] > dates[1]) return
  }
  return { digest, source: sources[scope.source], query: args.query, limit: args.limit, period: dates?.join(' 至 ') }
}

export function shanghaiDate(now = new Date()) {
  return new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' }).format(now)
}

/** 只在编辑器建议填入已明确指定的链接，选择和读取均需用户操作。 */
export function feishuResource(action: string, draft: string) {
  switch (action) {
    case 'read_calendar':
      return { label: '日程日期（北京时间）', type: 'date', value: shanghaiDate() }
    case 'read_tasks':
      return { label: '我的待办', type: 'hidden', value: 'mine' }
    case 'read_mail':
      return { label: '收件箱第一页的邮件主题，最多 5 条', type: 'hidden', value: 'inbox' }
    case 'read_meeting':
      return { label: '会议 ID', type: 'text', placeholder: '请输入数字会议 ID，请勿填写会议号', value: '' }
    case 'search_contact':
      return { label: '联系人姓名', type: 'text', placeholder: '输入 1 至 50 个字符，最多返回 10 个姓名', value: '' }
    case 'read_drive':
      return { label: '飞书云空间文件夹链接', type: 'url', placeholder: 'https://…feishu.cn/drive/folder/…',
        value: draft.match(/https:\/\/[a-zA-Z0-9-]+\.feishu\.cn\/drive\/folder\/[a-zA-Z0-9]{8,80}\b/)?.[0] ?? '' }
    case 'read_wiki':
      return { label: '飞书知识库页面链接', type: 'url', placeholder: 'https://…feishu.cn/wiki/…',
        value: draft.match(/https:\/\/[a-zA-Z0-9-]+\.feishu\.cn\/wiki\/[a-zA-Z0-9]{8,80}\b/)?.[0] ?? '' }
    case 'read_sheet':
      return { label: '飞书工作表链接', type: 'url', placeholder: 'https://…feishu.cn/sheets/…?sheet=…',
        value: draft.match(/https:\/\/[a-zA-Z0-9-]+\.feishu\.cn\/sheets\/[a-zA-Z0-9]{8,80}\?sheet=[a-zA-Z0-9_-]{1,32}(?![a-zA-Z0-9_-])/)?.[0] ?? '' }
    default:
      return { label: '指定一篇飞书新版文档链接', type: 'url', placeholder: 'https://…feishu.cn/docx/…',
        value: draft.match(/https:\/\/[a-zA-Z0-9-]+\.feishu\.cn\/docx\/[a-zA-Z0-9]{8,80}\b/)?.[0] ?? '' }
  }
}

export function validFeishuResource(action: string, value: string) {
  if (action === 'search_contact') return /\p{L}/u.test(value) && /^[\p{L} ·.'’-]{1,50}$/u.test(value.trim())
  if (action === 'read_meeting') return /^[1-9][0-9]{0,19}$/.test(value)
  if (action === 'read_sheet') return /^https:\/\/[a-zA-Z0-9-]+\.feishu\.cn\/sheets\/[a-zA-Z0-9]{8,80}\?sheet=[a-zA-Z0-9_-]{1,32}$/.test(value)
  return !!value.trim()
}

export function validTableLink(target: string) {
  return target.length <= 2048 && /^https:\/\/[a-zA-Z0-9-]+\.feishu\.cn\/base\/[a-zA-Z0-9]{8,80}\?table=tbl[a-zA-Z0-9]{1,64}(?:&view=[a-zA-Z0-9]{1,64})?$/.test(target)
}

export function validRecord(value: string) {
  try {
    const row = JSON.parse(value)
    if (!row || typeof row !== 'object' || Array.isArray(row)) return false
    const entries = Object.entries(row)
    return entries.length > 0 && entries.length <= 100 && entries.every(([key, cell]) => key.trim()
      && (typeof cell === 'string' || typeof cell === 'boolean' || Number.isFinite(cell)))
  } catch { return false }
}

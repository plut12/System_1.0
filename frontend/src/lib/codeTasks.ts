import type { CodeCheck, CodeScript, CodeVersion, TaskRun } from '../api/tasks'

type Pending = NonNullable<TaskRun['state']['pending']>
export interface CodeScope {
  inputs: { name: string; alias: string; size_bytes: number; sha256: string }[]
  model: string; model_visibility: string; outputs: string[]; network: 'none'
  max_runs: number; max_seconds: number; step_seconds: number; expires_minutes: number; max_outputs: number
  version?: number; sha256?: string; checks?: CodeCheck[]
}
const hash = (value: unknown) => typeof value === 'string' && /^[a-f0-9]{64}$/.test(value)
const text = (value: unknown) => typeof value === 'string' && !!value.trim()
const positive = (value: unknown) => typeof value === 'number' && Number.isSafeInteger(value) && value > 0

export interface CodeCheckDraft { name: string; rows?: number | string; columns?: number | string }
export const isCodeTable = (name: string) => /\.(xlsx|csv)$/.test(name)

/** 保留草稿中的未完成输入。只有经过完整校验的清单才用于提交、重试标识和审批。 */
export function codeDeliveryChecks(value: unknown = [], fromServer = false): { checks: CodeCheck[]; error: string } {
  const invalid = (error: string) => ({ checks: [], error })
  if (!Array.isArray(value) || value.length > 10) return invalid('交付清单最多包含 10 个文件')
  const names = new Set<string>(), checks: CodeCheck[] = []
  for (const [index, raw] of value.entries()) {
    const name = raw?.name, prefix = `第 ${index + 1} 个交付文件`
    if (typeof name !== 'string' || !/^[A-Za-z0-9_-]{1,64}\.(xlsx|csv|txt|md|png)$/.test(name))
      return invalid(prefix + '需填写有效的文件名和小写扩展名')
    if (names.has(name.toLowerCase())) return invalid(prefix + '与已有文件同名，请更换文件名')
    names.add(name.toLowerCase())
    const item: CodeCheck = { name }
    for (const field of ['rows', 'columns'] as const) {
      const input = raw[field]
      if (input == null || (!fromServer && input === '')) continue
      if (!isCodeTable(name)) return invalid('只有 XLSX 和 CSV 文件可以指定行列数')
      const count = !fromServer && typeof input === 'string' && /^\d+$/.test(input) ? Number(input) : input
      const row = field === 'rows'
      if (!Number.isSafeInteger(count) || count < (row ? 0 : 1) || count > (row ? 499999 : 2048))
        return invalid(prefix + (row ? '的数据行数应为 0 至 499999 的整数' : '的列数应为 1 至 2048 的整数'))
      item[field] = count
    }
    checks.push(item)
  }
  return { checks, error: '' }
}

/** 目录与草稿不代表授权。缺失或过期的审批范围只允许刷新或拒绝。 */
export function codeScope(pending: Pending | undefined, run: TaskRun): CodeScope | undefined {
  const args = pending?.arguments
  if (!run.code || run.code.unknown !== false || run.sandbox_reconcile || !pending || !args || !hash(pending.confirmation_digest)
    || args.network !== 'none' || !text(args.model) || !text(args.model_visibility)
    || !Array.isArray(args.inputs) || !args.inputs.length || args.inputs.length > 10
    || !args.inputs.every(file => file && text(file.name) && text(file.alias) && positive(file.size_bytes) && hash(file.sha256))
    || !Array.isArray(args.outputs) || !args.outputs.length || !args.outputs.every(text)
    || ![args.max_outputs, args.max_runs, args.max_seconds, args.step_seconds, args.expires_minutes].every(positive)
    || args.max_runs !== run.code.max_runs || args.max_seconds !== run.code.max_seconds) return
  if (pending.name === 'run_python') {
    const latest = run.code.versions?.at(-1)
    if (run.code.approval !== 'step' || !positive(args.version) || !hash(args.sha256)
      || latest?.version !== args.version || latest?.sha256 !== args.sha256) return
  } else if (pending.name !== 'sandbox_code' || args.version !== undefined || args.sha256 !== undefined) return
  const { checks, error } = codeDeliveryChecks(args.checks, true)
  if (error || checks.length > (args.max_outputs as number)) return
  if (run.code.checks !== undefined) {
    const requested = codeDeliveryChecks(run.code.checks, true)
    if (requested.error || JSON.stringify(checks) !== JSON.stringify(requested.checks)) return
  }
  return { ...args, checks } as unknown as CodeScope
}

/** 仅显示和本条任务公开回执匹配的版本，按 UTF-8 原始字节校验摘要。 */
export async function checkedSource(script: CodeScript, receipt: CodeVersion) {
  if (typeof script.source !== 'string' || !hash(receipt.sha256)
    || script.version !== receipt.version || script.sha256 !== receipt.sha256) throw new Error('脚本版本不匹配，请刷新任务')
  const bytes = new TextEncoder().encode(script.source)
  if (!crypto.subtle) throw new Error('当前连接无法校验脚本，请使用 HTTPS 或本机地址')
  const digest = new Uint8Array(await crypto.subtle.digest('SHA-256', bytes))
  const hex = [...digest].map(n => n.toString(16).padStart(2, '0')).join('')
  if (bytes.length !== receipt.bytes || hex !== receipt.sha256) throw new Error('脚本校验失败，请刷新任务')
  return script.source
}

export interface ChangedLines { kind: 'same' | 'add' | 'remove'; body: string }

/** 在小段中按最长公共子序列标记增删。大段差异按块展示，限制计算与 DOM 数量。 */
export function scriptDiff(previous: string, current: string): ChangedLines[] {
  const before = previous.split('\n'), after = current.split('\n')
  let start = 0, end = 0
  while (start < before.length && before[start] === after[start]) start++
  while (end < Math.min(before.length, after.length) - start && before.at(-1 - end) === after.at(-1 - end)) end++
  const a = before.slice(start, before.length - end), b = after.slice(start, after.length - end)
  const groups: ChangedLines[] = []
  function add(kind: ChangedLines['kind'], lines: string[]) {
    if (!lines.length) return
    const last = groups.at(-1)
    const body = lines.map(line => (kind === 'same' ? '  ' : kind === 'add' ? '+ ' : '− ') + line + '\n').join('')
    if (last?.kind === kind) last.body += body
    else groups.push({ kind, body })
  }
  add('same', before.slice(0, start))
  const cols = b.length + 1, cells = (a.length + 1) * cols
  if (cells > 1_000_000 || a.length + b.length > 4000) {
    add('remove', a)
    add('add', b)
  } else {
    const matrix = new Uint16Array(cells)
    for (let i = a.length - 1; i >= 0; i--) {
      for (let j = b.length - 1; j >= 0; j--) {
        const p = i * cols + j
        matrix[p] = a[i] === b[j] ? 1 + matrix[p + cols + 1] : Math.max(matrix[p + 1], matrix[p + cols])
      }
    }
    let i = 0, j = 0
    while (i < a.length || j < b.length) {
      const p = i * cols + j
      if (a[i] === b[j]) { add('same', [a[i++]]); j++ }
      else if (j === b.length || (i < a.length && matrix[p + cols] >= matrix[p + 1])) add('remove', [a[i++]])
      else add('add', [b[j++]])
    }
  }
  if (end) add('same', before.slice(-end))
  return groups
}

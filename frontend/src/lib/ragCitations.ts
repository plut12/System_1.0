// 识别 Markdown 中允许访问的引用编号，生成可点击标记并收集正文提到的来源。
import type { StateInline } from 'markdown-it'

/** 在Markdown链接规则之后，仅识别当前回答已授权的编号。 */
export function ragCitationRule(state: StateInline, silent: boolean): boolean {
  if (silent || state.linkLevel || state.src[state.pos] !== '[' || state.src[state.pos - 1] === '!') return false
  const match = /^\[(F?)([1-9]\d{0,5})\]/.exec(state.src.slice(state.pos, state.posMax))
  if (!match) return false
  const file = match[1] === 'F', number = Number(match[2])
  const numbers = file ? state.env.fileCitationNumbers : state.env.ragCitationNumbers
  if ((!file && number > 999) || !Array.isArray(numbers) || !numbers.includes(number)) return false
  state.push('rag_citation', 'button', 0).meta = { number, file }
  state.pos += match[0].length
  return true
}

/** 只生成受限数字属性，不接收模型提供的HTML或URL。 */
export function citationMarkup(number: number, file = false): string {
  if (!Number.isInteger(number) || number < 1 || number > (file ? 999999 : 999)) return ''
  const label = file ? '查看附件原文 F' : '查看引用来源 '
  return `<button type="button" class="rag-citation" data-citation-number="${number}" data-source="${file ? 'file' : 'knowledge'}" aria-label="${label}${number}" title="${label}${number}">[${file ? 'F' : ''}${number}]</button>`
}

/** 流式临时标注与当前服务端格式一致，终态使用服务端citations。 */
export function mentionedCitations(content: string): Set<number> {
  // 从匹配的方括号引用中提取数字编号。
  return new Set([...content.matchAll(/(?<!!)\[(\d{1,3})\](?!\()/g)].map(match => Number(match[1])))
}

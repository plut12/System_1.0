// 为 Markdown 渲染器解析行内和块级数学公式，并通过 KaTeX 生成公式内容。
import type { MarkdownIt } from 'markdown-it'
import katex from 'katex'

/** 在 Markdown 转义与强调处理前识别公式，代码与原始 HTML 保持原样。 */
export function markdownMath(md: MarkdownIt) {
  // 查找未被反斜杠转义的闭合定界符，避免提前结束数学表达式。
  function closing(source: string, marker: string, start: number): number {
    let pos = source.indexOf(marker, start)
    while (pos >= 0) {
      let slashes = 0
      for (let i = pos - 1; i >= 0 && source[i] === '\\'; i--) slashes++
      if (slashes % 2 === 0) return pos
      pos = source.indexOf(marker, pos + marker.length)
    }
    return -1
  }
  // 按行内或独立公式渲染数学内容，对无法解析的公式保留可读显示。
  function render(content: string, displayMode: boolean): string {
    try {
      return katex.renderToString(content, { displayMode, trust: false, throwOnError: true,
        strict: 'ignore', output: 'htmlAndMathml', maxExpand: 1000, maxSize: 20 })
    } catch {
      return `<code class="math-fallback" title="公式暂无法排版，显示原文">${md.utils.escapeHtml(content)}</code>`
    }
  }
  // 识别行内数学定界符，仅在匹配完整且符合解析条件时生成标记。
  md.inline.ruler.before('escape', 'math_inline', (state, silent) => {
    const start = state.pos, source = state.src
    const open = source.startsWith('\\(', start) ? '\\(' : source.startsWith('\\[', start) ? '\\['
      : source.startsWith('$$', start) ? '$$' : source[start] === '$' ? '$' : ''
    if (!open) return false
    const close = open === '\\(' ? '\\)' : open === '\\[' ? '\\]' : open
    const end = closing(source, close, start + open.length)
    if (end < 0 || end >= state.posMax) return false
    const content = source.slice(start + open.length, end)
    // 单美元符号遵循 Pandoc 风格的空白和货币符号边界。
    if (!content.trim() || (open === '$' && (/^\s|\s$|\n/.test(content) || /\d/.test(source[end + 1] || '') || source[start - 1] === '$'))) return false
    if (!silent) {
      const token = state.push('math_inline', '', 0)
      token.content = content
      token.meta = { display: open === '$$' || open === '\\[' }
    }
    state.pos = end + close.length
    return true
  })
  // 识别块级数学公式，同时遵守 Markdown 代码缩进与结束边界。
  md.block.ruler.before('fence', 'math_block', (state, start, end, silent) => {
    if (state.sCount[start] - state.blkIndent >= 4) return false
    const first = state.src.slice(state.bMarks[start] + state.tShift[start], state.eMarks[start])
    const open = first.startsWith('$$') ? '$$' : first.startsWith('\\[') ? '\\[' : ''
    if (!open) return false
    const close = open === '$$' ? '$$' : '\\]'
    let content = first.slice(open.length), last = start
    let at = closing(content, close, 0)
    while (at < 0 && last + 1 < end) {
      last++
      if (state.sCount[last] < state.blkIndent && state.src.slice(state.bMarks[last], state.eMarks[last]).trim()) return false
      content += '\n' + state.src.slice(state.bMarks[last] + state.tShift[last], state.eMarks[last])
      at = closing(content, close, 0)
    }
    if (at < 0 || content.slice(at + close.length).trim()) return false
    if (silent) return true
    const token = state.push('math_block', 'div', 0)
    token.block = true
    token.content = content.slice(0, at).trim()
    token.map = [start, last + 1]
    state.line = last + 1
    return true
  }, { alt: ['paragraph', 'reference', 'blockquote', 'list'] })
  // 将行内公式标记渲染为对应的数学排版。
  md.renderer.rules.math_inline = (tokens, index) => `<span class="math-inline">${render(tokens[index].content, !!tokens[index].meta?.display)}</span>`
  // 渲染独立公式块并保留键盘聚焦和横向滚动能力。
  md.renderer.rules.math_block = (tokens, index) => `<div class="math-block" tabindex="0" role="group" aria-label="数学公式，可横向滚动">${render(tokens[index].content, true)}</div>\n`
}

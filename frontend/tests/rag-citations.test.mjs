// 验证只有正文中获准的引用编号可导航，同时保留代码、链接和转义文本的原意。
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { test } from 'node:test'
import MarkdownIt from 'markdown-it'
import ts from 'typescript'

const source = await readFile(new URL('../src/lib/ragCitations.ts', import.meta.url), 'utf8')
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 } })
const { ragCitationRule, citationMarkup, mentionedCitations } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`)
// 按本次允许的引用编号构造 Markdown 渲染器。
function render(content, numbers = []) {
  const md = new MarkdownIt({ html: false, linkify: false, breaks: true }).disable('image')
  md.inline.ruler.after('link', 'rag_citation', ragCitationRule)
  // 把已解析的引用编号交给统一标记生成逻辑。
  md.renderer.rules.rag_citation = (tokens, index) => citationMarkup(Number(tokens[index].meta?.number))
  return md.render(content, { ragCitationNumbers: numbers })
}

// 验证仅获授权的正整数编号可导航，兼容相邻与重复标记。
test('only authorized positive citation numbers become buttons, including adjacent and repeated markers', () => {
  const html = render('参考[1][2]，再看[1]；无来源[99]及[0]。', [1, 2])
  assert.equal((html.match(/class="rag-citation"/g) || []).length, 3)
  assert.match(html, /aria-label="查看引用来源 2"/)
  assert.match(html, /无来源\[99\]/)
  assert.equal(render('原样[1]'), '<p>原样[1]</p>\n')
})

// 验证代码、转义标记和图片不被转换为引用导航。
test('code blocks, inline code, escaped markers, and images never become source navigation', () => {
  const html = render('`[1]`\n\n```text\n[1]\n```\n\n\\[1] ![1](https://external.invalid/image)', [1])
  assert.doesNotMatch(html, /class="rag-citation"/)
  assert.doesNotMatch(html, /<img/)
})

// 验证普通链接及引用式链接保留 Markdown 语义。
test('markdown links and reference links retain their normal semantics', () => {
  const html = render('[1](https://example.com) [标签[2]](https://example.com)\n\n[3]\n\n[3]: https://example.com/ref', [1, 2, 3])
  assert.equal((html.match(/<a /g) || []).length, 3)
  assert.doesNotMatch(html, /class="rag-citation"/)
})

// 验证原始 HTML 保持转义且引用属性仅接受整数。
test('raw HTML stays escaped and markup attributes only accept an integer', () => {
  assert.doesNotMatch(render('<script>window.ragXss=1</script>', [1]), /<script>/)
  assert.equal(citationMarkup('1" onclick="alert(1)'), '')
  assert.equal(citationMarkup(-1), '')
  assert.equal(citationMarkup(1000), '')
})

// 验证授权编号按次渲染隔离，并能在撤权后失效。
test('authorized numbers are scoped to each render and may be revoked', () => {
  assert.match(render('[1]', [1]), /class="rag-citation"/)
  assert.doesNotMatch(render('[1]', []), /class="rag-citation"/)
})

// 验证流式回答中的临时标记遵守服务端编号格式。
test('temporary streaming markers follow the backend numeric format', () => {
  assert.deepEqual([...mentionedCitations('回答[1][2]及[1]，![3](x)和[4](https://example.com)')], [1, 2])
})

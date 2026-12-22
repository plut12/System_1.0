// 验证 Markdown 数学公式边界、非法公式及代码块处理，并检查生成内容的安全性。
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { test } from 'node:test'
import MarkdownIt from 'markdown-it'
import ts from 'typescript'
// 读取指定 TypeScript 库并转译后加载，供渲染测试调用。
async function load(name) {
  const source = await readFile(new URL(`../src/lib/${name}.ts`, import.meta.url), 'utf8')
  const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 } })
  return import(`data:text/javascript;base64,${Buffer.from(outputText.replace("from 'katex'", `from '${import.meta.resolve('katex')}'`)).toString('base64')}`)
}
const { markdownMath } = await load('markdownMath')
const { ragCitationRule, citationMarkup } = await load('ragCitations')
const md = new MarkdownIt({html:false, breaks:true}).disable('image').use(markdownMath)
md.inline.ruler.after('link', 'rag_citation', ragCitationRule)
// 将解析到的引用编号渲染为正文引用标记。
md.renderer.rules.rag_citation = (tokens, i) => citationMarkup(tokens[i].meta.number)
// 在给定授权编号范围内渲染 Markdown 样例。
const render = text => md.render(text, {ragCitationNumbers:[1]})
// 验证各公式定界符可与中文、表格、列表及多行矩阵共存。
test('all delimiters, Chinese adjacency, tables, lists, and multiline matrices', () => {
  for (const value of [String.raw`中文$x^2$中文`, String.raw`中文\(x^2\)中文`, '$$x^2$$', String.raw`\[x^2\]`, '| 参数 |\n| --- |\n| $x$ |', '- $x$']) assert.match(render(value), /class="katex"/)
  assert.match(render('前文\n$$\n\\begin{pmatrix}1 & 2 \\\\ 3 & 4\\end{pmatrix}\n$$\n后文'), /class="math-block"/)
  assert.match(render('$$\nx^2\n$$\n\n后文'), /<p>后文<\/p>/)
})
// 验证代码、转义美元符号及货币表达式保留字面内容。
test('code, escaped dollars and currencies stay literal', () => {
  for (const value of ['`$x$`', '```tex\n$x$\n```', '    $x$', String.raw`\$x\$`, '价格 $20 和 $30', '$ x $']) assert.doesNotMatch(render(value), /class="katex"/)
})
// 验证未闭合的流式公式及无效 LaTeX 不会中断渲染。
test('unclosed streaming input and invalid LaTeX do not break rendering', () => {
  for (const value of ['$x', '$$\nx', String.raw`\(x`, String.raw`\[x`]) assert.doesNotMatch(render(value), /class="katex"/)
  assert.match(render(String.raw`$\frac{1}{$`), /math-fallback/)
  assert.match(render('$x^2$'), /class="katex"/)
})
// 验证数学和 Markdown 渲染会过滤不允许的活动标记。
test('HTML, URLs and math extensions cannot inject active markup', () => {
  const html = render(String.raw`<script>alert(1)</script> $\href{javascript:alert(1)}{x}$ $\htmlClass{evil}{x}$`)
  assert.doesNotMatch(html, /<script|href="javascript:|class="evil"/)
  assert.match(render('$<img src=x onerror=alert(1)>\\invalid$'), /math-fallback/)
})
// 验证只在公式外解释引用和链接。
test('citations and links preserve semantics outside math only', () => {
  const html = render(String.raw`$a[1]$ 参考[1] [链接](https://example.com)`)
  assert.equal((html.match(/class="rag-citation"/g) || []).length, 1)
  assert.match(html, /href="https:\/\/example.com"/)
})

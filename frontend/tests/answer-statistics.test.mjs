// 验证回答字符数按 Unicode 码点计算，并区分未提供的模型用量与实际测得的零值。
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { test } from 'node:test'
import ts from 'typescript'

const source = ts.transpileModule(await readFile(new URL('../src/lib/answerStatistics.ts', import.meta.url), 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.ES2022, target: ts.ScriptTarget.ES2022 },
}).outputText
const { answerStatistics } = await import(`data:text/javascript;base64,${Buffer.from(source).toString('base64')}`)

// 验证回答字符数按保存的 Unicode 原文统计，含表情、空白及 Markdown。
test('answer characters match saved Unicode source, including emoji, whitespace and Markdown', () => {
  const text = '# 答复\n\n中文 ABC，😀𠮷\n- [来源](https://example.org)\n```py\nx = 1\n```'
  const result = answerStatistics(text, 1234)
  assert.equal(result.characters, [...text].length)
  assert.notEqual(result.characters, text.length)
  assert.equal(result.tokens, 1234)
  assert.equal(result.tokensLabel, '1,234 Token')
  assert.equal(answerStatistics('a\u0301').characters, 2)
  assert.equal(answerStatistics('你好\n').characters, 3)
})

// 验证词元用量无效或缺失时显示不可用，不用字符估算替代。
test('missing or invalid model usage stays unavailable and never substitutes a text estimate', () => {
  for (const tokens of [undefined, null, -1, 1.2, NaN, Infinity, '123', true, Number.MAX_SAFE_INTEGER + 1]) {
    const result = answerStatistics('很长的回答'.repeat(300), tokens)
    assert.equal(result.tokens, undefined)
    assert.equal(result.tokensLabel, 'Token 未提供')
  }
})

// 验证零词元是有效计量值，正文字符统计独立计算。
test('zero output tokens is a measured value, and character counts remain independent of usage', () => {
  assert.equal(answerStatistics('思考后的结论', 0).tokensLabel, '0 Token')
  assert.deepEqual(answerStatistics('', 0), { characters: 0, tokens: 0, charactersLabel: '0 字符', tokensLabel: '0 Token' })
  assert.equal(answerStatistics('字'.repeat(1234), 5).charactersLabel, '1,234 字符')
  assert.equal(answerStatistics('a', 100000).tokensLabel, '100,000 Token')
})

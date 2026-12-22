// 验证批量选择知识库时保留隐藏选项、去除重复项并遵守数量上限。
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { test } from 'node:test'
import ts from 'typescript'

const source = await readFile(new URL('../src/lib/knowledgeSelection.ts', import.meta.url), 'utf8')
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 } })
const { updateKnowledgeSelection, sameKnowledgeSelection } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`)

// 验证筛选范围内全选和清空时保留隐藏选择，并保留原数组。
test('selecting and clearing filtered results preserves hidden selections and the original array', () => {
  const original = ['hidden', 'a']
  assert.deepEqual(updateKnowledgeSelection(original, ['a', 'b'], true).ids, ['hidden', 'a', 'b'])
  assert.deepEqual(updateKnowledgeSelection(original, ['a', 'b'], false).ids, ['hidden'])
  assert.deepEqual(original, ['hidden', 'a'])
})

// 验证超过二十项时整批拒绝，但仍可移除已有选择。
test('bulk selection exceeding twenty is rejected atomically and existing selections can still be removed', () => {
  // 按序号构造达到选择上限的标识。
  const original = Array.from({ length: 19 }, (_, i) => String(i))
  const rejected = updateKnowledgeSelection(original, ['new-a', 'new-b'], true)
  assert.deepEqual(rejected.ids, original); assert.match(rejected.error, /20/)
  const full = updateKnowledgeSelection(original, ['new-a'], true)
  assert.equal(full.ids.length, 20); assert.equal(full.error, '')
  assert.equal(updateKnowledgeSelection(full.ids, ['0'], false).ids.length, 19)
})

// 验证重复标识不占额外名额，比较选择集合时忽略顺序。
test('duplicate IDs do not consume the limit and selection comparison ignores ordering', () => {
  assert.deepEqual(updateKnowledgeSelection(['a', 'a'], ['a', 'b', 'b'], true).ids, ['a', 'b'])
  assert.equal(sameKnowledgeSelection(['a', 'b'], ['b', 'a']), true)
  assert.equal(sameKnowledgeSelection(['a'], ['b']), false)
  assert.deepEqual(updateKnowledgeSelection(['unavailable', 'visible'], ['unavailable'], false).ids, ['visible'])
})

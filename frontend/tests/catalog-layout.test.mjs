import assert from 'node:assert/strict'
import { test } from 'node:test'
import { readFile } from 'node:fs/promises'
import ts from 'typescript'

const source = await readFile(new URL('../src/lib/catalogLayout.ts', import.meta.url), 'utf8')
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 },
})
const { projectLayout, hubOptions } = await import('data:text/javascript;base64,' + Buffer.from(outputText).toString('base64'))
const rows = ['a', 'b', 'c', 'unassigned'].map(id => ({ id, name: '同名专家', category: '默认' }))
const block = (id, refs, fields = {}) => ({
  id, surface: 'experts', kind: 'category', title: '标签' + id, scope: 'both',
  items: refs.map(id => ({ id, pinned: false, note: '' })), ...fields,
})
const ids = group => group.entries.map(row => row.id)

test('默认、异常兼容旧目录，已发布空布局保留全部且不回退到默认分类', () => {
  const legacy = row => row.category
  for (const layout of [undefined, { custom: false, blocks: [block('old', ['a'])] }]) {
    const result = projectLayout(layout, 'experts', rows, legacy)
    assert.deepEqual(result.categories.map(item => item.title), ['默认'])
    assert.deepEqual(result.categories[0].entries, rows)
  }
  assert.deepEqual(projectLayout({ custom: true, blocks: [] }, 'experts', rows, legacy).categories, [])
})

test('按可见 ID 投影，排除失效引用和空板块，标签间的置顶、推荐语、顺序相互独立', () => {
  const first = block('1', ['missing', 'a', 'c', 'b', 'a'])
  first.items[3] = { id: 'b', pinned: true, note: '仅对此类推荐' }
  const layout = { custom: true, blocks: [first, block('2', ['c', 'b']), block('3', ['missing']),
    block('4', ['a'], { surface: 'recommended' }), block('5', ['a'], { scope: 'team' })] }
  const result = projectLayout(layout, 'experts', rows, undefined, 'agent')
  assert.deepEqual(result.categories.map(item => [item.id, item.count]), [['1', 3], ['2', 2]])
  assert.deepEqual(ids(result.categories[0]), ['b', 'a', 'c'])
  assert.deepEqual(ids(result.categories[1]), ['c', 'b'])
  assert.equal(result.categories[0].notes.get('b'), '仅对此类推荐')
  assert.equal(result.categories[1].notes.get('b'), '')
  assert.deepEqual(rows.map(row => row.id), ['a', 'b', 'c', 'unassigned'])
  assert.equal(first.items[0].id, 'missing')
})

test('共用分类按专家类型分别投影，场景可跨类型，精选不截断候选池', () => {
  const layout = { custom: true, blocks: [block('both', ['b', 'a']), block('only', ['a'], { scope: 'agent' }),
    block('scene', ['a', 'b'], { kind: 'scene', limit: 1 }), block('feature', ['a', 'b'], { kind: 'feature', limit: 1 })] }
  assert.deepEqual(projectLayout(layout, 'experts', rows.slice(0, 1), undefined, 'agent').categories.map(ids), [['a'], ['a']])
  assert.deepEqual(projectLayout(layout, 'experts', rows.slice(1, 2), undefined, 'team').categories.map(ids), [['b']])
  assert.deepEqual(projectLayout(layout, 'experts', rows).highlights.map(ids), [['a', 'b'], ['a', 'b']])
})

test('专题由后端解析，前端保留尚未查询的类目和专题入口', () => {
  const blocks = [block('upstream', [], { surface: 'hub', kind: 'source', source_key: 'office' }),
    block('picks', [], { surface: 'hub' }), block('other', ['a'], { surface: 'suites' })]
  assert.deepEqual(hubOptions({ custom: true, blocks }).map(item => item.id), ['upstream', 'picks'])
  assert.deepEqual(hubOptions({ custom: false, blocks }), [])
})

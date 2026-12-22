import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { test } from 'node:test'
import ts from 'typescript'

const source = await readFile(new URL('../src/lib/skillPresentation.ts', import.meta.url), 'utf8')
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 },
})
const { skillCount, marketVersion, skillVersion, skillTeaser, releaseNotes } = await import(
  'data:text/javascript;base64,' + Buffer.from(outputText).toString('base64'))

test('community counters retain exact totals and distinguish missing values from zero', () => {
  assert.equal(skillCount(12708244), '1270.82万')
  assert.equal(skillCount(12708244, true), '12,708,244')
  assert.equal(skillCount(9999), '9,999')
  assert.equal(skillCount(10000), '1万')
  assert.equal(skillCount(143000000), '1.43亿')
  assert.equal(skillCount(0), '0')
  for (const value of [null, undefined, NaN, Infinity, -1]) assert.equal(skillCount(value), '—')
})

test('market version is independent from the workspace release and draft revision', () => {
  assert.equal(marketVersion('1.2.4'), 'v1.2.4')
  assert.equal(marketVersion('v1.2.4'), 'v1.2.4')
  assert.equal(marketVersion('stable'), 'stable')
  assert.equal(marketVersion(null), '')
  assert.equal(skillVersion({ version: 7, release_no: 2, source_version: '1.2.4' }), '发布 v2')
  assert.equal(skillVersion({ version: 7 }), '修订 v7')
})

test('teaser only drops an exact title prefix and keeps meaningful text', () => {
  assert.equal(skillTeaser('编程大神.Skill', '【全栈能力】编程大神.Skill：拆解需求。'), '拆解需求。')
  assert.equal(skillTeaser('Excel', ' Excel: 核对表格 '), '核对表格')
  assert.equal(skillTeaser('Excel', 'Excel 表格：核对表格'), 'Excel 表格：核对表格')
  assert.equal(skillTeaser('Excel', 'Excel：'), 'Excel：')
  assert.equal(skillTeaser('Excel', '【使用要求】需要表格'), '【使用要求】需要表格')
  assert.equal(releaseNotes('New version'), '')
  assert.equal(releaseNotes('New version with table support'), 'New version with table support')
})

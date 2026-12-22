import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { test } from 'node:test'
import ts from 'typescript'

const source = await readFile(new URL('../src/lib/agentEditor.ts', import.meta.url), 'utf8')
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.ES2022, target: ts.ScriptTarget.ES2022 },
})
const { agentForm, agentPayload, byteLength, maxTextBytes, validKey, shift, fileKind } =
  await import('data:text/javascript;base64,' + Buffer.from(outputText).toString('base64'))

const row = {
  key: 'idea-miner', name: '创新点挖掘专家', version: 7, is_visible: true, is_enabled: true,
  executor_key: 'workbuddy', executor_version: 1, icon: 'flask', instructions: '长规程'.repeat(10000),
  skill_ids: ['first', 'second'], tags: ['A，B', 'C'], examples: ['第一段\n第二段'],
}

test('智能体编辑副本保留长文、标点、多行条目和未修改的元数据', () => {
  const form = agentForm(row)
  assert.equal(form.instructions, row.instructions)
  form.name = '新名称'
  assert.deepEqual(agentPayload(form, row), { expected_version: 7, key: row.key, name: '新名称' })
  form.examples.push('另一个示例')
  form.instructions += '修改原文'
  shift(form.skill_ids, 1, -1)
  const data = agentPayload(form, row)
  assert.deepEqual(data.skill_ids, ['second', 'first'])
  assert.deepEqual(row.skill_ids, ['first', 'second'])
  assert.deepEqual(row.examples, ['第一段\n第二段'])
  assert.deepEqual(data.examples, ['第一段\n第二段', '另一个示例'])
  assert.equal(data.instructions, row.instructions + '修改原文')
  assert.deepEqual(agentForm(row).tags, ['A，B', 'C'])
})

test('另存为不继承启用和展示状态，原定义及其标识保持不变', () => {
  const data = agentPayload(agentForm(row), row, 'new-idea')
  assert.equal(data.key, 'new-idea')
  assert.equal(row.key, 'idea-miner')
  assert.equal(data.icon, 'flask')
  assert.equal(data.is_visible, false)
  assert.equal(data.is_enabled, false)
  assert.equal(Object.hasOwn(data, 'expected_version'), false)
  assert.equal(validKey('2-test'), false)
  assert.equal(validKey('idea-review_01'), true)
})

test('文件分类与容量校验按包路径和 UTF-8 字节计算', () => {
  assert.equal(byteLength('验证'), 6)
  assert.ok(byteLength('文'.repeat(90000)) > maxTextBytes)
  assert.equal(fileKind({ path: 'agents/a.md', role: 'a' }, 'agents/a.md'), '角色配置')
  assert.equal(fileKind({ path: 'agents/b.md', role: 'b' }, 'agents/a.md'), '团队角色')
  assert.equal(fileKind({ path: 'skills/demo/templates/report.md' }, ''), '交付模板')
  assert.equal(fileKind({ path: '.codebuddy-plugin/plugin.json' }, ''), '插件清单')
  assert.equal(fileKind({ path: 'skills/demo/SKILL.md', skill: 'demo' }, ''), '技能规程')
})

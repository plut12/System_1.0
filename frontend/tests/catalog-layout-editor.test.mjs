import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { test } from 'node:test'
import ts from 'typescript'

async function load(path, transform = text => text) {
  const code = transform(await readFile(new URL('../src/' + path + '.ts', import.meta.url), 'utf8'))
  const module = ts.transpileModule(code, {
    compilerOptions: { module: ts.ModuleKind.ES2022, target: ts.ScriptTarget.ES2022 },
  })
  return import('data:text/javascript;base64,' + Buffer.from(module.outputText).toString('base64'))
}

const { addItems, copy, fits, kinds, layoutChanges, memberships, newBlock, removeItems, ruleMatches, shift, transferProblem } =
  await load('lib/catalogLayoutEditor')
const { availableManagementSections } = await load('navigation/management')
const api = await load('api/catalogLayouts', text => text.replace("import { api } from './client'",
  'function api<T>(path: string, init?: RequestInit) { return {path, method: init?.method, body: init?.body && JSON.parse(init.body)} }'))

const agent = { id: 'a', surface: 'experts', type: 'agent', category: '写作', tags: ['科研'], stage: '' }
const team = { ...agent, id: 't', type: 'team' }
const item = { id: agent.id, pinned: true, note: '按项目目标编写' }

test('仅向具备双管理权限和目录使用权的内置超管显示编排入口', () => {
  const has = (permissions, is_system_admin = true) => availableManagementSections({ permissions, is_system_admin })
    .some(section => section.path === '/admin/catalog-layout')
  const permissions = ['agents:manage', 'skills:manage', 'agents:use']
  assert.equal(has(permissions), true)
  assert.equal(has(permissions, false), false)
  assert.equal(has(['agents:manage', 'skills:use']), false)
  assert.equal(has(['agents:manage', 'skills:manage']), false)
  assert.equal(has(['agents:manage', 'skills:manage', 'skills:use']), true)
})

test('各来源只展示合法板块类型，复制板块使用独立引用并默认隐藏', () => {
  assert.deepEqual(kinds('experts'), ['scene', 'feature', 'category'])
  assert.deepEqual(kinds('hub'), ['source', 'category'])
  for (const place of ['recommended', 'suites', 'apps', 'tools']) assert.deepEqual(kinds(place), ['feature', 'category'])
  const original = newBlock('experts', 'scene', [])
  addItems(original, [item, item])
  assert.equal(original.items.length, 1)
  const duplicate = newBlock('experts', 'scene', [original], original)
  assert.match(duplicate.id, /^[a-f0-9-]{36}$/)
  assert.notEqual(duplicate.id, original.id)
  assert.equal(duplicate.visible, false)
  duplicate.items[0].note = '改写推荐语'
  duplicate.rule.category = '文书'
  assert.equal(original.items[0].note, item.note)
  assert.equal(original.rule.category, '')
})

test('板块调序保留其他来源的位置，归档和重排记录在变更清单中', () => {
  const first = newBlock('recommended', 'category', [])
  const hub = newBlock('hub', 'source', [])
  const last = newBlock('recommended', 'category', [first])
  const layout = { mode: 'custom', blocks: [first, hub, last] }
  const before = copy(layout)
  assert.deepEqual(layoutChanges(before, layout), [])
  shift(layout.blocks, [first, last], last, -1)
  assert.deepEqual(layout.blocks, [last, hub, first])
  first.archived = true
  assert.match(layoutChanges(before, layout).join(), /归档.*调整板块顺序/)
  assert.match(layoutChanges(before, { mode: 'default', blocks: [] }).join(), /恢复系统默认目录/)
})

test('自动收录要求所有条件匹配，移出后自动排除，再手选后不发生引用冲突', () => {
  const source = newBlock('experts', 'category', [])
  assert.equal(ruleMatches(source, agent), false)
  source.rule = { category: ' 写作 ', tag: '科研', stage: '' }
  source.scope = 'agent'
  assert.equal(ruleMatches(source, agent), true)
  assert.equal(ruleMatches(source, { ...agent, tags: [] }), false)
  assert.equal(ruleMatches(source, team), false)
  assert.equal(fits(source, { ...agent, surface: 'suites' }), false)
  assert.deepEqual(memberships([source], agent), [source])
  addItems(source, [item])
  removeItems(source, [agent.id], [agent, team])
  assert.deepEqual(source.excluded_ids, [agent.id])
  assert.deepEqual(memberships([source], agent), [])
  addItems(source, [item])
  assert.deepEqual(source.excluded_ids, [])
  assert.deepEqual(source.items, [item])
  source.archived = true
  assert.deepEqual(memberships([source], agent), [])
})

test('跨板块移动前校验适用范围、重复、失效资源及 SkillHub 数量上限', () => {
  const target = newBlock('experts', 'category', [])
  target.scope = 'team'
  assert.match(transferProblem(target, [item], [agent, team]), /类型范围/)
  target.scope = 'both'
  assert.match(transferProblem(target, [item], []), /失效/)
  assert.equal(transferProblem(target, [item], [agent, team]), '')
  addItems(target, [item])
  assert.match(transferProblem(target, [item], [agent]), /重复项/)
  const hub = newBlock('hub', 'category', [])
  assert.match(transferProblem(hub, Array.from({ length: 25 }, (_, id) => ({ id: String(id) })), []), /容量/)
})

test('保存和发布按模块携带版本基线及请求标识，成员端只读已发布投影', () => {
  const state = { draft_version: 9, base_revision_id: 'prior' }
  const layout = { mode: 'default', blocks: [] }
  assert.equal(api.getMemberLayout('skills').path, '/catalog-layouts/skills')
  assert.deepEqual(api.saveLayoutDraft('tools', state, layout), {
    path: '/admin/catalog-layouts/tools/draft', method: 'PUT',
    body: { expected_version: 9, base_revision_id: 'prior', layout },
  })
  assert.deepEqual(api.previewLayout('skills', layout).body, { layout })
  assert.deepEqual(api.publishLayout('agents', state, 'digest', 'request', '测试').body, {
    expected_version: 9, base_revision_id: 'prior', expected_digest: 'digest', request_id: 'request', reason: '测试',
  })
  assert.match(api.getLayoutRevisions('skills', 3).path, /revisions\?page=3&limit=20$/)
})

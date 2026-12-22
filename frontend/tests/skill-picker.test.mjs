import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { test } from 'node:test'
import ts from 'typescript'

const source = await readFile(new URL('../src/api/turnCapabilities.ts', import.meta.url), 'utf8')
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 },
})
const { matchesSkill, sameSkill, skillChoice, skillUnavailableReason } = await import(
  'data:text/javascript;base64,' + Buffer.from(outputText).toString('base64'))
const skill = {
  id: 'search', key: 'multi-search-engine', name: '多引擎搜索', description: '搜索 arXiv 论文和公开资料',
  version: 3, release_id: 'release-a', release_no: 2, chat_available: true,
}

test('skill search matches display name, technical key and purpose without adding catalog text to a choice', () => {
  for (const query of ['', '  ', '引擎', ' MULTI-search ', 'ArXiv 论文']) assert.ok(matchesSkill(skill, query), query)
  assert.equal(matchesSkill(skill, '制图'), false)
  const choice = skillChoice(skill)
  assert.ok(!('description' in choice))
  assert.deepEqual(choice.selection, {
    kind: 'skill', key: skill.key, definition_id: skill.id, version: 3, release_id: 'release-a',
  })
})

test('a selected skill matches the exact definition, version and release, excluding expert operations', () => {
  const { selection } = skillChoice(skill)
  assert.ok(sameSkill(selection, skill))
  assert.equal(sameSkill(undefined, skill), false)
  for (const change of [{ kind: 'tool' }, { parent_id: 'agent' }, { definition_id: 'other' },
    { version: 2 }, { release_id: 'release-b' }, { release_id: undefined }]) {
    assert.equal(sameSkill({ ...selection, ...change }, skill), false)
  }
  const unversioned = { ...skill, release_id: undefined, release_no: undefined }
  assert.ok(sameSkill(skillChoice(unversioned).selection, unversioned))
})

test('only guided skills require agent access and a server rejection takes precedence', () => {
  const guided = { ...skill, runtime: { mode: 'tool_guided' } }
  assert.equal(skillUnavailableReason(skill, false), '')
  assert.equal(skillUnavailableReason(guided, true), '')
  assert.match(skillUnavailableReason(guided, false), /智能体使用权限/)
  assert.equal(skillChoice(guided, false).reason, skillUnavailableReason(guided, false))
  const revoked = { ...guided, chat_available: false, chat_unavailable_reason: '所选技能版本已撤回' }
  assert.equal(skillUnavailableReason(revoked, false), revoked.chat_unavailable_reason)
  assert.ok(skillUnavailableReason({ ...revoked, chat_unavailable_reason: null }, true))
})

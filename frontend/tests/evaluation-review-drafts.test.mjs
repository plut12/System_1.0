// 验证人工复核草稿按试次独立保存，并在修订号或当前身份变化时失效。
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { test } from 'node:test'
import ts from 'typescript'

const source = await readFile(new URL('../src/lib/evaluationReviewDrafts.ts', import.meta.url), 'utf8')
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 } })
const { createReviewDrafts } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`)

// 验证每个试验的评审草稿独立保存，旧评审修订失效。
test('review drafts keep independent copies for each trial and invalidate stale review revisions', () => {
  const drafts = createReviewDrafts()
  drafts.setScope('org:member:1')
  const form = { decision: 'fail', comment: '第一份材料存在遗漏', scores: { accuracy: 2 } }
  drafts.save('one', 0, form)
  form.scores.accuracy = 5
  drafts.save('two', 0, { ...form, comment: '第二份材料' })
  assert.equal(drafts.get('one', 0).scores.accuracy, 2)
  const restored = drafts.get('one', 0)
  restored.comment = '修改副本'
  assert.equal(drafts.get('one', 0).comment, '第一份材料存在遗漏')
  assert.equal(drafts.get('one', 1), undefined, 'server review update must invalidate an old draft')
  assert.equal(drafts.get('two', 0).comment, '第二份材料')
  drafts.remove('two')
  assert.equal(drafts.get('two', 0), undefined)
})

// 验证退出、切换成员或授权变化会清除评审草稿。
test('logout, identity changes and authorization changes remove review drafts', () => {
  const drafts = createReviewDrafts(), form = { decision: 'pass', comment: '私有复核', scores: {} }
  drafts.save('trial', 0, form)
  assert.equal(drafts.get('trial', 0), undefined)
  for (const next of ['org:member:2', 'org:another:2', 'another-org:member:2', '']) {
    drafts.setScope('org:member:1'); drafts.save('trial', 0, form)
    drafts.setScope(next)
    assert.equal(drafts.get('trial', 0), undefined)
  }
  drafts.setScope('org:member:1'); drafts.save('trial', 0, form); drafts.clear()
  assert.equal(drafts.get('trial', 0), undefined)
})

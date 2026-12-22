// 验证旧授权响应无法覆盖同一成员的新版本，且不同组织和成员独立处理。
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { test } from 'node:test'
import ts from 'typescript'
const source = await readFile(new URL('../src/lib/identity.ts', import.meta.url), 'utf8')
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 } })
const { mergeIdentity } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`)
// 构造带授权版本及组织成员身份的用户资料。
const user = (version, extra = {}) => ({ id: 'account', membership_id: 'member', org: { id: 'org' }, authz_version: version, permissions: ['chat:use'], ...extra })
// 验证迟到的旧授权信息不能覆盖更新的身份。
test('late old authorization cannot overwrite newer identity', () => {
  const current = user(9, { permissions: [] })
  assert.equal(mergeIdentity(current, user(8)), current)
  assert.deepEqual(mergeIdentity(current, user(10)), user(10))
})
// 验证不同组织或成员之间不会直接比较授权版本。
test('versions from different members and organizations are never compared', () => {
  const old = user(99)
  for (const incoming of [user(1, { id: 'other' }), user(1, { membership_id: 'other' }), user(1, { org: { id: 'other' } })]) {
    assert.equal(mergeIdentity(old, incoming), incoming)
  }
  assert.deepEqual(mergeIdentity(null, user(1)), user(1))
})

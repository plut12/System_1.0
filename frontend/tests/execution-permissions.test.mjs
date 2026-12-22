// 验证执行权限与账号及会话绑定，检查待保存状态、版本校验和历史模式标签。
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { test } from 'node:test'
import ts from 'typescript'

const fake = `export const currentAuthGeneration = () => globalThis.permissionTestGeneration || 0;
export const api = async (...args) => { globalThis.permissionTestCall = args; return {}; };`
const stub = `data:text/javascript;base64,${Buffer.from(fake).toString('base64')}`
const source = (await readFile(new URL('../src/api/executionPermissions.ts', import.meta.url), 'utf8')).replace("'./client'", JSON.stringify(stub))
const compiled = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 } }).outputText
const { permissionFields, rememberPermission, permissionPending, savePermission, permissionLabel } =
  await import(`data:text/javascript;base64,${Buffer.from(compiled).toString('base64')}`)

// 验证权限修订同时绑定登录代次和具体会话。
test('revision is bound to the account generation and exact conversation', () => {
  globalThis.permissionTestGeneration = 1
  rememberPermission('a', { permission_revision: 7 })
  assert.deepEqual(permissionFields('a'), { expected_permission_revision: 7 })
  assert.deepEqual(permissionFields('b'), {})
  globalThis.permissionTestGeneration = 2
  assert.deepEqual(permissionFields('a'), {})
  assert.deepEqual(permissionFields(), {})
})
// 验证页面权限尚未确定时所有启动运行的入口都不能提交。
test('all run API callers are blocked while the visible permission is unresolved', () => {
  permissionPending('a', true)
  // 检查缺少有效权限状态的请求会同步失败。
  assert.throws(() => permissionFields('a'), /请等待权限设置完成/)
  rememberPermission('a', { permission_revision: 8 })
  // 检查权限仍未解析时重复取值也会失败。
  assert.throws(() => permissionFields('a'), /请等待权限设置完成/)
  permissionPending('a', false)
  assert.deepEqual(permissionFields('a'), { expected_permission_revision: 8 })
})
// 验证模式切换要求版本比较和显式确认，历史展示取自运行快照。
test('mode changes use CAS and an explicit acknowledgment; historical labels use snapshots', async () => {
  await savePermission('a', { permission_revision: 8 }, true)
  assert.deepEqual(JSON.parse(globalThis.permissionTestCall[1].body), {
    permission_mode: 'full_access', expected_permission_revision: 8, acknowledged: true,
  })
  assert.equal(permissionLabel({ mode: 'default' }), '默认权限')
  assert.equal(permissionLabel({ mode: 'full_access' }), '完全访问（当前授权范围）')
  assert.equal(permissionLabel(), '沿用原任务权限')
})

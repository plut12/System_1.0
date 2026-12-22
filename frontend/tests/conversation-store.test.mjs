// 验证清除个人会话历史时会重置分页，并阻止未完成的请求重新写入旧数据。
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { test } from 'node:test'
import { createPinia, setActivePinia } from 'pinia'
import ts from 'typescript'

// 验证清除个人历史后使在途列表与分页请求失效。
test('clearing personal history invalidates in-flight requests and pagination', async t => {
  // 使用真实 Pinia/Vue store，只替换 HTTP 边界。
  const source = await readFile(new URL('../src/stores/conversations.ts', import.meta.url), 'utf8')
  const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 } })
  const moduleURL = source => `data:text/javascript;base64,${Buffer.from(source).toString('base64')}`
  const boundary = moduleURL('export const api = (...args) => globalThis.__conversationRequest(...args); export const currentAuthGeneration = () => 0')
  const code = outputText.replace("from 'vue'", `from '${import.meta.resolve('vue')}'`)
    .replace("from 'pinia'", `from '${import.meta.resolve('pinia')}'`)
    .replace("from '../api/client'", `from '${boundary}'`)
    .replace("from '../api/agents'", `from '${moduleURL('export const prepareExpert = async () => ({})')}'`)
    .replace("from '../lib/conversationDrafts'", `from '${moduleURL('export const pendingRequest = () => {}')}'`)
  const { useConversations } = await import(`data:text/javascript;base64,${Buffer.from(code).toString('base64')}`)
  setActivePinia(createPinia())
  const store = useConversations()
  let complete
  // 用延迟请求控制列表响应的返回顺序。
  globalThis.__conversationRequest = () => new Promise(resolve => { complete = resolve })
  // 删除注入的会话请求替身。
  t.after(() => { delete globalThis.__conversationRequest })
  store.items = [{ id: 'old-account', title: 'Private title' }]
  store.total = 100
  const pending = store.load()
  assert.equal(store.loading, true)
  store.clear()
  complete({ items: [{ id: 'late-private-conversation' }], total: 100, page: 1 })
  await pending
  assert.deepEqual(store.items, [])
  assert.equal(store.total, 0)
  assert.equal(store.hasMore, false)
  assert.equal(store.loading, false)
})

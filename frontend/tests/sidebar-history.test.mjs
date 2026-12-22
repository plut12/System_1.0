import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'
import { createPinia, setActivePinia } from 'pinia'
import ts from 'typescript'

const moduleUrl = code => 'data:text/javascript;base64,' + Buffer.from(code).toString('base64')
const source = await readFile(new URL('../src/stores/sidebarHistory.ts', import.meta.url), 'utf8')
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 } })
const code = outputText.replace("from 'vue'", `from '${import.meta.resolve('vue')}'`)
  .replace("from 'pinia'", `from '${import.meta.resolve('pinia')}'`)
  .replace("from '../api/client'", `from '${moduleUrl('export const api = path => globalThis.sidebarTestRequest(path)')}'`)
  .replace("from '../api/workspaces'", `from '${moduleUrl('export const queryString = params => new URLSearchParams(params).toString()')}'`)
const { createHistoryList, useSidebarHistory } = await import(moduleUrl(code))
const rows = (count, prefix = 'task') => Array.from({ length: count }, (_, i) => ({ id: prefix + i }))
const response = (data, offset, size) => ({ items: data.slice(offset, offset + size), total: data.length, page: 1, page_size: size })

test('history starts at five, appends twenty per click past fifty and collapses to the original five', async () => {
  const data = rows(58), requests = []
  const list = createHistoryList(async (offset, size) => {
    requests.push([offset, size]); return response(data, offset, size)
  })
  await list.refresh()
  for (const expected of [25, 45, 58]) { await list.more(); assert.equal(list.items.length, expected) }
  assert.deepEqual(list.items, data)
  await list.more()
  list.collapse()
  assert.deepEqual(list.items, data.slice(0, 5))
  assert.equal(list.total, 58)
  assert.deepEqual(requests, [[0, 5], [5, 20], [25, 20], [45, 20]])
})

test('a changed offset boundary refreshes the visible prefix, including when rows disappear', async () => {
  let data = rows(46)
  const list = createHistoryList(async (offset, size) => response(data, offset, size))
  await list.refresh()
  data.unshift(data.pop())
  await list.more()
  assert.deepEqual(list.items, data.slice(0, 25))
  data = data.slice(-3)
  await list.more()
  assert.deepEqual(list.items, data)
  assert.equal(list.total, 3)
})

test('archiving a previewed row before expansion also recovers the previously unseen sixth row', async () => {
  const data = rows(32)
  const list = createHistoryList(async (offset, size) => response(data, offset, size))
  await list.refresh()
  data.splice(2, 1)
  await list.more()
  assert.deepEqual(list.items, data.slice(0, 25))
  assert.equal(list.total, 31)
})

test('on request failure rows can be retried, and invalidated loads cannot restore hidden items', async () => {
  const data = rows(29)
  let fetch = async (offset, size) => response(data, offset, size)
  const list = createHistoryList((offset, size) => fetch(offset, size))
  await list.refresh()
  fetch = async () => { throw new Error('网络中断') }
  await list.more()
  assert.equal(list.error, '网络中断'); assert.deepEqual(list.items, data.slice(0, 5))
  const attempts = []
  fetch = async (offset, size) => { attempts.push([offset, size]); return response(data, offset, size) }
  await list.retry()
  assert.deepEqual(attempts, [[5, 20]])
  assert.equal(list.error, ''); assert.deepEqual(list.items, data.slice(0, 25))
  let release
  fetch = () => new Promise(resolve => { release = resolve })
  const more = list.more()
  list.clear(); release(response(data, 5, 20)); await more
  assert.deepEqual(list.items, []); assert.equal(list.ready, false)
})

test('personal preview, project list and independent folder previews retain their own limits and identity', async t => {
  setActivePinia(createPinia())
  const spaces = rows(27, 'project').map(row => ({ ...row, conversation_count: 27 }))
  globalThis.sidebarTestRequest = async path => {
    const { pathname, searchParams: p } = new URL(path, 'http://example.test')
    const data = pathname === '/workspaces' ? spaces : p.get('standalone') === 'true' ? rows(50) : rows(27, p.get('project_workspace_id'))
    return response(data, Number(p.get('offset')), Number(p.get('page_size')))
  }
  t.after(() => { delete globalThis.sidebarTestRequest })
  const history = useSidebarHistory()
  history.configure('member-a')
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(history.tasks.total, 50); assert.equal(history.spaces.total, 27)
  assert.equal(history.branches.size, 5)
  const first = history.branches.get('project0'), second = history.branches.get('project1')
  await first.more(); await history.moreSpaces()
  assert.equal(first.items.length, 25); assert.equal(second.items.length, 5)
  assert.equal(history.spaces.items.length, 25); assert.equal(history.branches.size, 5)
  history.toggle('project10'); await new Promise(resolve => setImmediate(resolve))
  assert.equal(history.branches.get('project10').items[0].id, 'project100')
  history.collapseSpaces()
  assert.equal(history.spaces.items.length, 5); assert.equal(history.branches.has('project10'), false)
  history.configure('')
  assert.deepEqual(history.visibleChatIds, []); assert.equal(history.branches.size, 0)
})

test('expand all loads every workspace page, preserves open windows and limits first-page reads', async t => {
  setActivePinia(createPinia())
  const spaces = rows(112, 'space').map((row, index) => ({ ...row, conversation_count: index % 6 ? 30 : 0 }))
  const pages = [], reads = []
  let active = 0, peak = 0
  globalThis.sidebarTestRequest = async path => {
    const { pathname, searchParams: p } = new URL(path, 'http://example.test')
    const offset = Number(p.get('offset')), size = Number(p.get('page_size'))
    if (pathname === '/workspaces') {
      pages.push([offset, size])
      return response(spaces, offset, size)
    }
    if (p.has('standalone')) return response(rows(30), offset, size)
    const id = p.get('project_workspace_id')
    reads.push([id, offset, size])
    peak = Math.max(peak, ++active)
    await new Promise(resolve => setImmediate(resolve))
    active--
    return response(rows(30, id + '-'), offset, size)
  }
  t.after(() => { delete globalThis.sidebarTestRequest })
  const history = useSidebarHistory()
  history.configure('member-a')
  await new Promise(resolve => setImmediate(resolve))
  await new Promise(resolve => setImmediate(resolve))
  const existing = history.branches.get('space1')
  await existing.more()
  await history.tasks.more()
  history.tasksExpanded = false
  history.spacesExpanded = false
  const expanding = history.toggleAllSpaces()
  assert.equal(history.expandingAll, true)
  await history.toggleAllSpaces()
  await expanding
  assert.equal(history.expandingAll, false)
  assert.equal(history.spacesExpanded, true)
  assert.equal(history.allSpacesExpanded, true)
  assert.deepEqual(pages, [[0, 5], [5, 100], [105, 100]])
  assert.equal(history.branches.size, 112)
  assert.equal(history.branches.get('space1'), existing)
  assert.equal(existing.items.length, 25)
  assert.equal(history.branches.get('space0').ready, true)
  assert.equal(history.branches.get('space111').items.length, 5)
  assert.ok(peak > 1 && peak <= 4)
  assert.deepEqual(reads.filter(([, offset]) => !offset).map(([id]) => id).sort(),
    spaces.filter(s => s.conversation_count).map(s => s.id).sort())

  history.toggle('space111')
  assert.equal(history.allSpacesExpanded, false)
  const before = reads.length
  await history.toggleAllSpaces()
  assert.equal(history.allSpacesExpanded, true)
  assert.deepEqual(reads.slice(before), [['space111', 0, 5]])
  await history.toggleAllSpaces()
  assert.equal(history.allSpacesExpanded, false)
  assert.equal(history.branches.size, 0)
  assert.equal(existing.items.length, 0)
  assert.equal(history.spacesExpanded, true)
  assert.equal(history.spaces.items.length, 112)
  assert.equal(history.tasksExpanded, false)
  assert.deepEqual(history.tasks.items, rows(25))
  history.toggle('space1')
  await new Promise(resolve => setImmediate(resolve))
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(history.branches.get('space1').items.length, 5)
})

test('scope changes discard pending workspace pages and queued child requests', async t => {
  setActivePinia(createPinia())
  const deferred = []
  let owner = 'a'
  const spaces = () => rows(25, owner).map((row, index) => ({ ...row, conversation_count: index < 5 ? 0 : 1 }))
  globalThis.sidebarTestRequest = async path => {
    const { pathname, searchParams: p } = new URL(path, 'http://example.test')
    const offset = Number(p.get('offset')), size = Number(p.get('page_size'))
    if (p.has('standalone')) return response([], 0, size)
    if (pathname === '/workspaces') {
      const result = response(spaces(), offset, size)
      if (offset && owner === 'a') await new Promise(resolve => deferred.push(resolve))
      return result
    }
    const id = p.get('project_workspace_id')
    await new Promise(resolve => deferred.push(resolve))
    return response([{ id: id + '-chat' }], 0, size)
  }
  t.after(() => { delete globalThis.sidebarTestRequest })
  const history = useSidebarHistory()
  history.configure(owner)
  await new Promise(resolve => setImmediate(resolve))
  const previous = history.toggleAllSpaces()
  assert.equal(deferred.length, 1)
  history.configure(owner = 'b')
  await new Promise(resolve => setImmediate(resolve))
  const next = history.toggleAllSpaces()
  await new Promise(resolve => setImmediate(resolve))
  deferred.shift()()
  await previous
  assert.equal(history.expandingAll, true)
  assert.equal(deferred.length, 4)
  history.configure(owner = 'c')
  for (const release of deferred.splice(0)) release()
  await next
  assert.equal(history.expandingAll, false)
  assert.equal(deferred.length, 0)
  assert.deepEqual(history.spaces.items, spaces().slice(0, 5))
  assert.equal(history.branches.size, 0)
  assert.deepEqual(history.visibleChatIds, [])
})

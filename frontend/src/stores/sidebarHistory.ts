import { computed, shallowReactive } from 'vue'
import { defineStore } from 'pinia'
import { api, type Page } from '../api/client'
import { queryString, type Workspace } from '../api/workspaces'
import type { Conversation } from './conversations'

const PREVIEW_SIZE = 5
const MORE_SIZE = 20

export function createHistoryList<T extends { id: string }>(fetchPage: (offset: number, size: number) => Promise<Page<T>>) {
  const state = shallowReactive({ items: [] as T[], total: 0, loading: false, ready: false, error: '' })
  let epoch = 0
  let retryAppend = false

  async function read(limit: number, append: boolean) {
    const request = ++epoch
    const requestedAppend = append
    state.loading = true
    state.error = ''
    retryAppend = false
    try {
      let rows = append ? [...state.items] : []
      let offset = rows.length
      let total: number
      do {
        const page = await fetchPage(offset, Math.min(100, limit - rows.length))
        if (request !== epoch) return
        total = page.total
        // A newly inserted or reordered row may shift an offset between clicks.
        // Rebuild this visible window once when the boundary overlaps.
        const seen = new Set(rows.map(row => row.id))
        if (append && (page.total !== state.total || page.items.some(row => seen.has(row.id)))) {
          append = false
          rows = []
          offset = 0
          continue
        }
        for (const row of page.items) {
          if (!seen.has(row.id)) rows.push(row)
          seen.add(row.id)
        }
        offset += page.items.length
        if (!page.items.length) break
      } while (rows.length < limit && offset < total)
      state.items = rows
      state.total = total
      state.ready = true
    } catch (cause) {
      if (request === epoch) {
        state.error = (cause as Error).message || '历史记录读取失败'
        retryAppend = requestedAppend
      }
    } finally {
      if (request === epoch) state.loading = false
    }
  }
  return Object.assign(state, {
    refresh: () => read(Math.max(PREVIEW_SIZE, state.items.length), false),
    async more() {
      if (!state.loading && state.items.length < state.total) await read(state.items.length + MORE_SIZE, true)
    },
    async retry() {
      if (!state.loading && state.error) {
        await read(Math.max(PREVIEW_SIZE, state.items.length + (retryAppend ? MORE_SIZE : 0)), retryAppend)
      }
    },
    collapse() {
      epoch++
      state.loading = false
      state.error = ''
      retryAppend = false
      state.items = state.items.slice(0, PREVIEW_SIZE)
    },
    clear() {
      epoch++
      retryAppend = false
      Object.assign(state, { items: [], total: 0, loading: false, ready: false, error: '' })
    },
  })
}

function conversations(projectId?: string) {
  return createHistoryList<Conversation>((offset, page_size) => api('/conversations?' + queryString({
    offset, page_size, ...(projectId ? { project_workspace_id: projectId } : { standalone: true }),
  })))
}

export const useSidebarHistory = defineStore('sidebar-history', () => {
  const tasks = conversations()
  const spaces = createHistoryList<Workspace>((offset, page_size) => api('/workspaces?' + queryString({ offset, page_size })))
  const branches = shallowReactive(new Map<string, ReturnType<typeof conversations>>())
  const choices = new Map<string, boolean>()
  let scope = '', revision = 0
  const visibleChatIds = computed(() => [
    ...tasks.items.map(c => c.id), ...[...branches.values()].flatMap(branch => branch.items.map(c => c.id)),
  ])

  function alignBranches(reload = false) {
    const visible = new Set(spaces.items.map(s => s.id))
    for (const [id, branch] of branches) {
      if (!visible.has(id) || choices.get(id) === false) {
        branch.clear()
        branches.delete(id)
      }
    }
    spaces.items.forEach((space, index) => {
      const branch = branches.get(space.id)
      if (branch) {
        if (reload) void branch.refresh()
      } else if (choices.get(space.id) ?? (index < PREVIEW_SIZE && !!space.conversation_count)) {
        const next = conversations(space.id)
        branches.set(space.id, next)
        void next.refresh()
      }
    })
  }
  async function refresh() {
    if (!scope) return
    const request = ++revision
    await Promise.all([tasks.refresh(), spaces.refresh()])
    if (request === revision) alignBranches(true)
  }
  function configure(nextScope: string) {
    if (scope === nextScope) return
    scope = nextScope
    revision++
    tasks.clear()
    spaces.clear()
    for (const branch of branches.values()) branch.clear()
    branches.clear()
    choices.clear()
    void refresh()
  }
  function toggle(id: string) {
    choices.set(id, !branches.has(id))
    alignBranches()
  }
  async function moreSpaces() { await spaces.more(); alignBranches() }
  async function retrySpaces() { await spaces.retry(); alignBranches(true) }
  function collapseSpaces() { spaces.collapse(); alignBranches() }
  return { tasks, spaces, branches, refresh, configure, toggle, moreSpaces, retrySpaces, collapseSpaces, visibleChatIds }
})

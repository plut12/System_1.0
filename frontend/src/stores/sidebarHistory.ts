import { computed, ref, shallowReactive } from 'vue'
import { defineStore } from 'pinia'
import { api, type Page } from '../api/client'
import { queryString, type Workspace } from '../api/workspaces'
import type { Conversation } from './conversations'

const PREVIEW_SIZE = 5
const MORE_SIZE = 20
const BRANCH_CONCURRENCY = 4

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
    async loadAll() {
      if (!state.loading && state.items.length < state.total) await read(Infinity, true)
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
  const tasksExpanded = ref(true)
  const spacesExpanded = ref(true)
  const expandingAll = ref(false)
  const allSpacesExpanded = computed(() => spacesExpanded.value && spaces.total > 0
    && spaces.items.length === spaces.total && spaces.items.every(space => branches.has(space.id)))
  const choices = new Map<string, boolean>()
  let scope = '', revision = 0
  let pending = Array<Promise<void>>(BRANCH_CONCURRENCY).fill(Promise.resolve())
  let nextSlot = 0
  const visibleChatIds = computed(() => [
    ...tasks.items.map(c => c.id), ...[...branches.values()].flatMap(branch => branch.items.map(c => c.id)),
  ])

  async function alignBranches(reload = false) {
    const request = revision
    const visible = new Set(spaces.items.map(s => s.id))
    for (const [id, branch] of branches) {
      if (!visible.has(id) || choices.get(id) === false) {
        branch.clear()
        branches.delete(id)
      }
    }
    spaces.items.forEach((space, index) => {
      const current = branches.get(space.id)
      if (current && !reload) return
      if (!current && !(choices.get(space.id) ?? (index < PREVIEW_SIZE && !!space.conversation_count))) return
      const branch = current ?? conversations(space.id)
      if (!current) branches.set(space.id, branch)
      if (space.conversation_count === 0) {
        branch.clear()
        branch.ready = true
        return
      }
      // Share the same request limit across expansion, refresh and individual clicks.
      const slot = nextSlot++ % BRANCH_CONCURRENCY
      pending[slot] = pending[slot].then(() => {
        if (request === revision && branches.get(space.id) === branch) return branch.refresh()
      })
    })
    await Promise.all(pending)
  }
  async function refresh() {
    if (!scope) return
    const request = ++revision
    expandingAll.value = false
    await Promise.all([tasks.refresh(), spaces.refresh()])
    if (request === revision) await alignBranches(true)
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
    pending = Array<Promise<void>>(BRANCH_CONCURRENCY).fill(Promise.resolve())
    expandingAll.value = false
    tasksExpanded.value = true
    spacesExpanded.value = true
    void refresh()
  }
  function toggle(id: string) {
    choices.set(id, !branches.has(id))
    void alignBranches()
  }
  async function toggleAllSpaces() {
    if (!scope || !spaces.total || spaces.loading || expandingAll.value) return
    if (allSpacesExpanded.value) {
      for (const space of spaces.items) choices.set(space.id, false)
      void alignBranches()
      return
    }
    spacesExpanded.value = true
    expandingAll.value = true
    const request = revision
    try {
      await spaces.loadAll()
      if (request !== revision || spaces.error || spaces.items.length < spaces.total) return
      for (const space of spaces.items) choices.set(space.id, true)
      await alignBranches()
    } finally {
      if (request === revision) expandingAll.value = false
    }
  }
  async function moreSpaces() { await spaces.more(); await alignBranches() }
  async function retrySpaces() { await spaces.retry(); await alignBranches(true) }
  function collapseSpaces() { spaces.collapse(); void alignBranches() }
  return {
    tasks, spaces, branches, tasksExpanded, spacesExpanded, refresh, configure, toggle,
    allSpacesExpanded, expandingAll, toggleAllSpaces, moreSpaces, retrySpaces, collapseSpaces, visibleChatIds,
  }
})

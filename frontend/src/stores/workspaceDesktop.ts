import { computed, ref, shallowRef, watch } from 'vue'
import { defineStore } from 'pinia'
import { getWorkspaceDesktop, getWorkspaceFolder, openWorkspaceFolder, pickWorkspaceFolder } from '../api/workspaces'
import { directoryOwner, workspaceDirectory } from '../lib/browserDirectories'
import { useAuth } from './auth'

export const useWorkspaceDesktop = defineStore('workspaceDesktop', () => {
  const auth = useAuth()
  const available = ref(false), basePath = ref<string>()
  const checking = ref(false)
  const pending = shallowRef<AbortSignal>()
  const opening = computed(() => !!pending.value)
  const owner = computed(() => auth.can('chat:use') && auth.can('files:read') ? directoryOwner(auth.user) : '')
  watch([owner, () => auth.viewEpoch], async ([identity], _, onCleanup) => {
    available.value = false
    basePath.value = undefined
    pending.value = undefined
    checking.value = !!identity
    if (!identity) return
    const controller = new AbortController()
    onCleanup(() => controller.abort())
    try {
      const result = await getWorkspaceDesktop(controller.signal)
      if (!controller.signal.aborted) {
        available.value = result.available === true
        basePath.value = result.available ? result.base_path ?? undefined : undefined
      }
    } catch {
      // Web-only installations and temporarily unavailable desktops retain the web manager.
    } finally {
      if (!controller.signal.aborted) checking.value = false
    }
  }, { immediate: true, flush: 'sync' })

  async function path(id: string) {
    if (!available.value) return
    const identity = owner.value
    const folder = await getWorkspaceFolder(id)
    if (identity === owner.value && available.value && folder.status === 'bound') return folder.path
  }

  async function withDesktop<T>(signal: AbortSignal, run: (ensureCurrent: () => void) => Promise<T>) {
    if (!available.value || pending.value || signal.aborted) return
    pending.value = signal
    const identity = owner.value
    const ensureCurrent = () => {
      if (signal.aborted || pending.value !== signal || owner.value !== identity || !available.value) {
        throw new DOMException('工作空间已改变', 'AbortError')
      }
    }
    try {
      const result = await run(ensureCurrent)
      ensureCurrent()
      return result
    } finally {
      if (pending.value === signal) pending.value = undefined
    }
  }
  function open(id: string, action: 'choose' | 'create' | undefined, signal: AbortSignal) {
    return withDesktop(signal, async ensureCurrent => {
      // A registered space must open even if its old browser handle is stale or IndexedDB is blocked.
      if (!action) {
        const result = await openWorkspaceFolder(id, undefined, undefined, signal)
        ensureCurrent()
        if (result.status !== 'needs_binding' || result.source !== 'unknown') return result
        const handle = await workspaceDirectory(owner.value, id).catch(() => undefined)
        return handle ? { ...result, source: 'browser' as const } : result
      }
      // Only an explicit link can use the legacy folder name to guide the system picker.
      const handle = await workspaceDirectory(owner.value, id).catch(() => undefined)
      ensureCurrent()
      return openWorkspaceFolder(id, handle?.name, action, signal)
    })
  }
  function pick(signal: AbortSignal) {
    return withDesktop(signal, () => pickWorkspaceFolder(crypto.randomUUID(), signal))
  }
  return { available, checking, basePath, opening, path, open, pick }
})

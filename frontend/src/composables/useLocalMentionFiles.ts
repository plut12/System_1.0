import { computed, onScopeDispose, ref, shallowRef, toRaw, watch } from 'vue'
import { api, ApiError, authorizedFetch } from '../api/client'
import type { Attachment } from '../api/conversation'
import { getWorkspaceFolder, queryString } from '../api/workspaces'
import { localFiles, requestLocalFile, type LocalFile } from '../api/workspaceConnector'
import { directoryOwner, referenceDirectoryFile, workspaceDirectory, type DirectoryHandle } from '../lib/browserDirectories'
import { useAuth } from '../stores/auth'
import { useWorkspaceDesktop } from '../stores/workspaceDesktop'

export interface LocalMentionFile {
  key: string
  name: string
  relative_path: string
  workspace_entry_id?: string
  source: 'browser' | 'connector' | 'native'
}

interface NativeFile { relative_path: string; version: string }
type Candidate = LocalMentionFile & (
  { source: 'browser'; handle: FileSystemFileHandle } | { source: 'connector'; node: LocalFile }
  | { source: 'native'; version: string }
)

interface Options {
  spaceId: () => string | undefined
  spaceName: () => string | undefined
  open: () => boolean
  query: () => string
  archived: () => boolean
}

// Directory enumeration reads names. A file's bytes are opened only after selection.
async function* searchDirectory(root: DirectoryHandle, query: string, ensureCurrent: () => void) {
  const folders = [{ directory: root, prefix: '' }]
  while (folders.length) {
    const { directory, prefix } = folders.pop()!
    for await (const child of directory.values()) {
      ensureCurrent()
      const path = prefix + child.name
      if (child.kind === 'directory') folders.push({ directory: child, prefix: path + '/' })
      else if (path.toLowerCase().includes(query)) {
        yield { key: 'browser:' + path, name: child.name, relative_path: path, source: 'browser', handle: child } satisfies Candidate
      }
    }
  }
}

export function useLocalMentionFiles(options: Options) {
  const auth = useAuth()
  const desktop = useWorkspaceDesktop()
  const canImport = computed(() => auth.can('files:write') && !options.archived())
  const items = shallowRef<Candidate[]>([])
  const loading = ref(false), resolving = ref(false), error = ref('')
  const resolvingLabel = ref('')
  const hasMore = ref(false)
  let iterator: ReturnType<typeof searchDirectory> | undefined
  let connectorPage = 0, moreConnector = true, epoch = 0
  let nativePage = 0, moreNative = false
  let nativeRequest: AbortController | undefined
  let debounce: ReturnType<typeof setTimeout> | undefined

  function check(current: number) {
    if (current !== epoch) throw new DOMException('文件选择已改变', 'AbortError')
  }

  function invalidate() {
    epoch++
    clearTimeout(debounce)
    void iterator?.return(undefined).catch(() => {})
    iterator = undefined
    connectorPage = 0
    moreConnector = true
    nativePage = 0
    moreNative = false
    nativeRequest?.abort()
    items.value = []
    hasMore.value = resolving.value = loading.value = false
    error.value = ''
  }

  async function directoryPage(current: number, initial: boolean) {
    if (!canImport.value) return
    if (initial) {
      const id = options.spaceId()!
      const handle = await workspaceDirectory(directoryOwner(auth.user), id).catch(() => undefined)
      check(current)
      // After migrating a browser-only space, Explorer and @ must use the same directory.
      const folder = handle && desktop.available ? await getWorkspaceFolder(id) : undefined
      check(current)
      if (handle && (!folder || folder.status === 'unbound')) {
        const permission = await handle.queryPermission({ mode: 'read' })
        check(current)
        if (permission !== 'granted') return
        iterator = searchDirectory(handle, options.query().trim().toLowerCase(), () => check(current))
      } else {
        moreNative = desktop.available && (!folder || (folder.status === 'bound' && folder.source !== 'connector'))
      }
    }
    if (moreNative) {
      nativeRequest = new AbortController()
      const search = queryString({ q: options.query().trim(), page: nativePage + 1, page_size: 20 })
      const result = await api<{items: NativeFile[]; has_more: boolean}>(
        '/workspaces/' + options.spaceId() + '/native-files?' + search, { signal: nativeRequest.signal })
      check(current)
      items.value = [...items.value, ...result.items.map(node => ({ ...node, key: 'native:' + node.relative_path,
        name: node.relative_path.split('/').pop()!, source: 'native' as const }))]
      nativePage++
      moreNative = result.has_more
      return
    }
    if (!iterator) return
    const rows: Candidate[] = []
    while (rows.length < 20) {
      const next = await iterator.next()
      check(current)
      if (next.done) { iterator = undefined; break }
      rows.push(next.value)
    }
    items.value = [...items.value, ...rows]
  }

  async function devicePage(current: number) {
    if (!moreConnector) return
    const result = await localFiles(options.spaceId()!, options.query().trim(), connectorPage + 1)
    check(current)
    const rows = result.items.filter(node => node.file_id || canImport.value).map(node => ({
      key: 'connector:' + node.id, name: node.relative_path.split('/').pop()!,
      relative_path: node.relative_path, workspace_entry_id: node.entry_id ?? undefined, source: 'connector' as const, node,
    }))
    items.value = [...items.value, ...rows]
    connectorPage = result.page
    moreConnector = connectorPage * result.page_size < result.total
  }

  async function load(current: number, initial: boolean) {
    const results = await Promise.allSettled([directoryPage(current, initial).catch(e => {
      // A saved directory may have moved or lost its grant between checking and listing it.
      if ((e instanceof DOMException && ['NotAllowedError', 'NotFoundError', 'SecurityError'].includes(e.name))
          || (e instanceof ApiError && e.code === 'LOCAL_FOLDER_CHANGED')) {
        if (current === epoch) { iterator = undefined; moreNative = false }
        return
      }
      throw e
    }), devicePage(current)])
    if (current !== epoch) return
    const failure = results.find(result => result.status === 'rejected')
    error.value = failure ? '本地文件列表暂时无法加载。' : ''
    loading.value = false
    hasMore.value = !!iterator || moreConnector || moreNative
  }

  function retry() {
    invalidate()
    if (!options.open() || !options.spaceId() || !auth.can('files:read') || !auth.can('chat:use')) return
    const current = epoch
    loading.value = true
    debounce = setTimeout(() => void load(current, true), 100)
  }
  watch([options.open, options.spaceId, options.query, () => directoryOwner(auth.user), () => auth.viewEpoch,
    canImport, () => desktop.available, () => auth.can('files:read') && auth.can('chat:use')], retry, { immediate: true, flush: 'sync' })
  onScopeDispose(invalidate)

  function loadMore() {
    if (loading.value || !hasMore.value) return
    loading.value = true
    void load(epoch, false)
  }
  async function resolve(item: LocalMentionFile): Promise<Attachment> {
    const current = epoch
    const row = items.value.find(candidate => candidate === toRaw(item))
    const id = options.spaceId()
    if (!id || !row || resolving.value) throw new DOMException('请重新选择文件', 'AbortError')
    resolving.value = true
    resolvingLabel.value = '正在读取所选文件，按 Esc 可取消引用。'
    try {
      let file: Attachment
      if (row.source !== 'connector') {
        let original: File
        if (row.source === 'browser') original = await row.handle.getFile()
        else {
          nativeRequest = new AbortController()
          const response = await authorizedFetch('/workspaces/' + id + '/native-files/read', {
            method: 'POST', body: JSON.stringify({ relative_path: row.relative_path, version: row.version }), signal: nativeRequest.signal,
          })
          original = new File([await response.blob()], row.name)
        }
        check(current)
        file = await referenceDirectoryFile(id, row.relative_path, original, () => check(current))
      } else {
        let result = await requestLocalFile(id, row.node)
        check(current)
        while (result.status === 'pending') {
          resolvingLabel.value = '正在等待目录连接器同步。设备离线时，请在该设备上启动连接器。按 Esc 可取消引用。'
          await new Promise(done => setTimeout(done, 1500))
          check(current)
          result = await requestLocalFile(id, row.node)
          check(current)
        }
        if (result.status !== 'synced' || !result.entry_id || !result.file || result.file.id !== result.file_id) {
          throw new Error('未能取得所选版本，请刷新本地目录后重试。')
        }
        file = { ...result.file, workspace_entry_id: result.entry_id }
      }
      check(current)
      return { ...file, workspace_source_id: id, workspace_source_name: options.spaceName() }
    } finally {
      if (current === epoch) resolving.value = false
    }
  }
  return { items, loading, error, hasMore, loadMore, resolve, resolving, resolvingLabel, retry }
}

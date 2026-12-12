import { api, ApiError, formatBytes } from '../api/client'
import type { Attachment } from '../api/conversation'
import { createSpace, type Workspace } from '../api/workspaces'

export interface DirectoryHandle extends FileSystemDirectoryHandle {
  values(): AsyncIterable<DirectoryHandle | FileSystemFileHandle>
  queryPermission(options: { mode: 'read' }): Promise<PermissionState>
  requestPermission(options: { mode: 'read' }): Promise<PermissionState>
}

interface DirectoryBinding {
  owner: string
  requestId: string
  name: string
  handle: DirectoryHandle
  spaceId?: string
}

export function directoryPicker() {
  const host = window as Window & {
    showDirectoryPicker?: (options: { mode: 'read'; id: string }) => Promise<DirectoryHandle>
  }
  return window.isSecureContext ? host.showDirectoryPicker?.bind(host) : undefined
}

export function directoryOwner(user?: { org: { id: string }; membership_id: string } | null) {
  return user ? JSON.stringify([user.org.id, user.membership_id]) : ''
}

function database(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open('haigong-workspace-directories', 1)
    request.onupgradeneeded = () => {
      const bindings = request.result.createObjectStore('bindings', { keyPath: 'requestId' })
      bindings.createIndex('owner', 'owner')
      bindings.createIndex('workspace', ['owner', 'spaceId'], { unique: true })
    }
    request.onerror = () => reject(request.error)
    request.onsuccess = () => resolve(request.result)
  })
}

async function bindings<T>(mode: IDBTransactionMode, operation: (store: IDBObjectStore) => IDBRequest<T>) {
  const db = await database()
  try {
    return await new Promise<T>((resolve, reject) => {
      const transaction = db.transaction('bindings', mode)
      const request = operation(transaction.objectStore('bindings'))
      transaction.oncomplete = () => resolve(request.result)
      transaction.onabort = () => reject(transaction.error || request.error || new Error('无法保存目录授权'))
    })
  } finally {
    db.close()
  }
}

export async function workspaceDirectory(owner: string, spaceId: string): Promise<DirectoryHandle | undefined> {
  if (!owner || !window.indexedDB) return
  const row: DirectoryBinding | undefined = await bindings('readonly', store => store.index('workspace').get([owner, spaceId]))
  return row?.handle
}

/** Persist the handle and creation request before the POST so retries recover the same workspace. */
export async function openDirectorySpace(owner: string, handle: DirectoryHandle, ensureCurrent: () => void) {
  async function resolve() {
    const rows: DirectoryBinding[] = await bindings('readonly', store => store.index('owner').getAll(owner))
    let row: DirectoryBinding | undefined
    for (const candidate of rows) {
      if (await handle.isSameEntry(candidate.handle)) {
        row = candidate
        break
      }
    }
    ensureCurrent()
    if (row?.spaceId) return api<Workspace>('/workspaces/' + row.spaceId)
    if (!row) {
      const name = handle.name.replace(/[\\/:*?"<>|\u0000-\u001f]/g, '_').trim().replace(/\.+$/, '') || '本地目录'
      row = { owner, requestId: crypto.randomUUID(), name: Array.from(name).slice(0, 240).join(''), handle }
      await bindings('readwrite', store => store.put(row))
    }
    ensureCurrent()
    let space: Workspace
    try {
      space = await createSpace(row.name, row.requestId, 'browser')
    } catch (e) {
      if (!(e instanceof ApiError) || e.code !== 'WORKSPACE_NAME_EXISTS') throw e
      // A matching label can belong to a different folder or an unrelated hosted workspace.
      row.name = Array.from(row.name).slice(0, 240).join('') + ' · ' + row.requestId.slice(0, 8)
      await bindings('readwrite', store => store.put(row))
      ensureCurrent()
      space = await createSpace(row.name, row.requestId, 'browser')
    }
    await bindings('readwrite', store => store.put({ ...row, spaceId: space.id }))
    return space
  }
  return navigator.locks ? navigator.locks.request('haigong-directory:' + owner, resolve) : resolve()
}

interface FileBatch {
  id: string
  items: { status: string; entry_id: string | null; file_id: string | null; error_code: string | null }[]
}

const hex = (bytes: ArrayBuffer) => Array.from(new Uint8Array(bytes), byte => byte.toString(16).padStart(2, '0')).join('')

/** The existing import protocol makes reads of the same file version retryable across sessions. */
export async function referenceDirectoryFile(spaceId: string, path: string, file: File, ensureCurrent: () => void): Promise<Attachment> {
  const limits = await api<{ formats: string[]; max_upload_bytes: number }>('/workspaces/import-options')
  if (!limits.formats.includes(file.name.slice(file.name.lastIndexOf('.')).toLowerCase())) throw new Error('此文件格式暂不支持引用')
  if (!file.size || file.size > limits.max_upload_bytes) throw new Error('请选择非空且不超过 ' + formatBytes(limits.max_upload_bytes) + ' 的文件')
  ensureCurrent()
  const sha = hex(await crypto.subtle.digest('SHA-256', await file.arrayBuffer()))
  const root = '/workspaces/' + spaceId + '/imports'
  async function batch(relativePath: string) {
    const key = new TextEncoder().encode(JSON.stringify([spaceId, relativePath, sha]))
    const digest = hex(await crypto.subtle.digest('SHA-256', key))
    const uuid = [digest.slice(0, 8), digest.slice(8, 12), '8' + digest.slice(13, 16), '8' + digest.slice(17, 20), digest.slice(20, 32)].join('-')
    ensureCurrent()
    let result = await api<FileBatch>(root + '?reference=true', { method: 'POST', body: JSON.stringify({
      client_request_id: uuid, items: [{ item_id: uuid, relative_path: relativePath, size_bytes: file.size, sha256: sha }],
    }) })
    if (['pending', 'failed'].includes(result.items[0].status)) {
      ensureCurrent()
      const body = new FormData()
      body.append('file', file, file.name)
      result = await api<FileBatch>(root + '/' + result.id + '/items/' + uuid, { method: 'PUT', body })
    }
    return result.items[0]
  }
  let item
  try {
    item = await batch(path)
  } catch (e) {
    if (!(e instanceof ApiError) || e.code !== 'WORKSPACE_ENTRY_EXISTS') throw e
  }
  if (!item || item.status === 'conflict') item = await batch('版本 ' + sha.slice(0, 12) + '/' + path)
  if (item.status !== 'completed' || !item.file_id || !item.entry_id) throw new Error('无法引用该文件版本，请检查空间中的同名条目')
  return { id: item.file_id, workspace_entry_id: item.entry_id, name: file.name, size_bytes: file.size, status: 'ready' }
}

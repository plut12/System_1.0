// 上传能力包进行预览，并携带已确认的命名空间和哈希提交导入请求。
import { api } from './client'

export interface PackageIdentity {
  id?: string; name: string; version: string; namespace: string; sha256: string; kind: string
  file_count: number; archive_bytes?: number
  existing?: { id: string; [key: string]: unknown } | null; conflict?: boolean
}
export interface PackageAgent {
  id?: string; source_name: string; key: string; name: string; description: string
  is_entry: boolean; skill_keys: string[]
}
export interface PackageSkill {
  id?: string; source_name: string; key: string; name: string; description: string
  resource_count?: number
}
export interface CapabilityPackagePreview {
  package: PackageIdentity; agents: PackageAgent[]; skills: PackageSkill[]
  warnings: string[]; blockers: string[]; supported: boolean
}
export interface CapabilityPackageImport {
  package: Omit<PackageIdentity, 'file_count'> & { filename?: string; created_at?: string }
  agents: { id: string; key: string; name: string; source_name: string; is_enabled: boolean; is_visible: boolean }[]
  skills: { id: string; key: string; name: string; source_name: string; is_enabled: boolean }[]
  warnings: string[]; blockers: string[]; reused: boolean
}

// 以多段表单上传归档，并附上命名空间及预览校验参数，供预览与正式导入复用。
function upload(file: File, namespace: string) {
  const body = new FormData()
  body.append('file', file)
  if (namespace.trim()) body.append('namespace', namespace.trim())
  return body
}

/** 只解析原始归档，预览不会创建定义或启动专家。 */
export function previewCapabilityPackage(file: File, namespace = '', signal?: AbortSignal) {
  return api<CapabilityPackagePreview>('/admin/capability-packages/preview', {
    method: 'POST', body: upload(file, namespace), signal,
  })
}

/** 绑定预览所见的原包摘要；服务端仍重新解析和验证。 */
export function importCapabilityPackage(file: File, preview: CapabilityPackagePreview, enable: boolean, signal?: AbortSignal) {
  if (!preview.package.sha256 || !preview.package.namespace) throw new Error('请先完成导入预览')
  const body = upload(file, preview.package.namespace)
  body.append('expected_sha256', preview.package.sha256)
  body.append('enable', String(enable))
  return api<CapabilityPackageImport>('/admin/capability-packages', { method: 'POST', body, signal })
}

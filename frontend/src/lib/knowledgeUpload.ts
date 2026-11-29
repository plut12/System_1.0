// 筛选文件和文件夹中的可用文档，依次上传原件并提交知识库入库请求。
export const documentExtensions = ['.pdf', '.docx', '.xlsx', '.pptx', '.txt', '.md', '.csv', '.png', '.jpg', '.jpeg']
export interface UploadFileInfo { name: string; size: number; webkitRelativePath?: string }
export interface UploadSkip<T> { file: T; reason: string }
export interface UploadedOriginal { id: string; name: string }
export interface UploadResult<T> {
  queued: number; reused: number
  failed: { file: T; message: string; original?: UploadedOriginal }[]
  unsubmitted: T[]
}

/** 相对路径仅供用户辨认子目录中的同名文件，不作为服务端存储路径。 */
export function uploadFilePath(file: UploadFileInfo): string { return file.webkitRelativePath || file.name }

/** 目录选择不依赖accept过滤；逐项验证格式、空文件及单件大小。 */
export function planKnowledgeUpload<T extends UploadFileInfo>(files: T[], maxBytes: number, extensions = documentExtensions) {
  // 统一扩展名大小写以匹配可上传格式。
  const supported = new Set(extensions.map(value => value.toLowerCase()))
  const accepted: T[] = [], skipped: UploadSkip<T>[] = []
  for (const file of files) {
    const suffix = /\.[^.]+$/.exec(file.name)?.[0]?.toLowerCase()
    const reason = !suffix || !supported.has(suffix) ? '不支持的文件格式' : file.size === 0 ? '空文件' : file.size > maxBytes ? '超过单文件大小上限' : ''
    if (reason) skipped.push({ file, reason }); else accepted.push(file)
  }
  return { accepted, skipped }
}

/** 逐文件上传原件并提交真实入库，局部失败继续；上下文失效后不再发新请求。 */
export async function runKnowledgeUpload<T extends UploadFileInfo>(files: T[], options: {
  upload: (file: T) => Promise<UploadedOriginal>
  enqueue: (original: UploadedOriginal) => Promise<{ queued_count?: number; reused_count?: number }>
  progress: (completed: number, total: number, path: string) => void
  shouldContinue: () => boolean
  canEnqueue: () => boolean
  stopOnError: (error: unknown) => boolean
}): Promise<UploadResult<T>> {
  const result: UploadResult<T> = { queued: 0, reused: 0, failed: [], unsubmitted: [] }
  for (let index = 0; index < files.length; index++) {
    if (!options.shouldContinue()) { result.unsubmitted = files.slice(index); break }
    const file = files[index]!
    let original: UploadedOriginal | undefined
    options.progress(index, files.length, uploadFilePath(file))
    try {
      original = await options.upload(file)
      if (!options.canEnqueue()) {
        result.failed.push({ file, original, message: '原件已保存在文件空间，尚未提交入库，可稍后从文件空间加入。' })
        result.unsubmitted = files.slice(index + 1)
        break
      }
      const receipt = await options.enqueue(original)
      result.queued += receipt.queued_count ?? 1
      result.reused += receipt.reused_count ?? 0
    } catch (error) {
      const message = error instanceof Error ? error.message : '上传未完成，请稍后重试'
      result.failed.push({ file, original, message: original ? `原件已保存在文件空间，入库失败：${message}。可从文件空间加入重试。` : message })
      if (options.stopOnError(error)) { result.unsubmitted = files.slice(index + 1); break }
    }
    options.progress(index + 1, files.length, uploadFilePath(file))
  }
  return result
}

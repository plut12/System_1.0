// 验证文件夹上传的路径与格式筛选、部分失败、停止和权限变化处理。
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { test } from 'node:test'
import ts from 'typescript'

const source = await readFile(new URL('../src/lib/knowledgeUpload.ts', import.meta.url), 'utf8')
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 } })
const { planKnowledgeUpload, uploadFilePath, runKnowledgeUpload } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`)
// 构造具有名称、大小及目录相对路径的上传文件。
const file = (name, size = 10, path = '') => ({ name, size, webkitRelativePath: path })
// 提供成功上传、入队和持续处理的默认行为，允许单项覆盖。
const hooks = extra => ({ upload: async file => ({ id: file.name, name: file.name }), enqueue: async () => ({ queued_count: 1, reused_count: 0 }), progress: () => {}, shouldContinue: () => true, canEnqueue: () => true, stopOnError: () => false, ...extra })

// 验证递归文件夹识别格式时忽略大小写，并分别报告不支持、空文件及超限原因。
test('folder planning accepts nested case-insensitive documents and reports unsupported empty and oversized files', () => {
  const valid = file('规范.PDF', 20, '资料/子目录/规范.PDF')
  const result = planKnowledgeUpload([valid, file('readme.exe'), file('空白.txt', 0), file('超大.pdf', 101)], 100)
  assert.deepEqual(result.accepted, [valid])
  // 提取每个跳过条目的原因以核对分类。
  assert.deepEqual(result.skipped.map(item => item.reason), ['不支持的文件格式', '空文件', '超过单文件大小上限'])
  assert.equal(uploadFilePath(valid), '资料/子目录/规范.PDF')
  assert.equal(uploadFilePath(file('单独.txt')), '单独.txt')
})

// 验证不同子目录下的同名文件均保留给服务端按内容去重。
test('same basenames in different subfolders are retained for server content deduplication', () => {
  const files = [file('规范.txt', 10, '资料/甲/规范.txt'), file('规范.txt', 10, '资料/乙/规范.txt')]
  assert.equal(planKnowledgeUpload(files, 100).accepted.length, 2)
})

// 验证入队失败仍保留原件，后续文件及可复用内容继续处理。
test('one admission failure preserves the saved original and does not prevent later files or reused content', async () => {
  const calls = []
  const result = await runKnowledgeUpload([file('a.txt'), file('b.txt'), file('c.txt')], hooks({
    // 让指定原件入队失败，记录其余文件的实际处理顺序。
    enqueue: async original => { calls.push(original.id); if (original.id === 'b.txt') throw new Error('索引暂不可用'); return original.id === 'c.txt' ? { queued_count: 0, reused_count: 1 } : { queued_count: 1, reused_count: 0 } },
  }))
  assert.deepEqual(calls, ['a.txt', 'b.txt', 'c.txt'])
  assert.equal(result.queued, 1); assert.equal(result.reused, 1)
  assert.equal(result.failed[0].original.id, 'b.txt')
  assert.match(result.failed[0].message, /原件已保存在文件空间/)
})

// 验证停止操作会完成当前文件，之后不再上传其他文件。
test('stopping finishes the current file then prevents subsequent uploads', async () => {
  let active = true
  const uploads = [], admissions = []
  const result = await runKnowledgeUpload([file('a.txt'), file('b.txt')], hooks({
    // 记录已上传文件并在当前上传期间发出停止信号。
    upload: async file => { uploads.push(file.name); active = false; return { id: file.name, name: file.name } },
    // 记录已保存原件的入队操作。
    enqueue: async original => { admissions.push(original.id); return { queued_count: 1 } }, /* 在当前文件完成后按停止标志决定是否继续。 */ shouldContinue: () => active,
  }))
  assert.deepEqual(uploads, ['a.txt']); assert.deepEqual(admissions, ['a.txt'])
  // 提取剩余文件名以核对尚未上传的条目。
  assert.deepEqual(result.unsubmitted.map(file => file.name), ['b.txt'])
})

// 验证原件上传后离开页面或失权时不会继续提交入库。
test('leaving or losing permission after original upload does not submit an index request', async () => {
  let valid = true, admissions = 0
  const result = await runKnowledgeUpload([file('a.txt'), file('b.txt')], hooks({
    // 上传成功时改变有效范围，模拟原件保存后失去权限。
    upload: async file => { valid = false; return { id: file.name, name: file.name } },
    // 读取最新有效状态，控制能否继续入队。
    canEnqueue: () => valid, /* 统计入队尝试以核对失效后未发送请求。 */ enqueue: async () => { admissions++; return {} },
  }))
  assert.equal(admissions, 0); assert.equal(result.failed[0].original.id, 'a.txt')
  assert.equal(result.unsubmitted.length, 1)
})

// 验证队列或授权的阻断错误会停止后续提交。
test('fatal queue or authorization failures stop the remaining submissions', async () => {
  // 在入队时模拟队列已满。
  const result = await runKnowledgeUpload([file('a.txt'), file('b.txt')], hooks({ enqueue: async () => { throw new Error('队列已满') }, stopOnError: () => true }))
  assert.equal(result.failed.length, 1); assert.equal(result.unsubmitted.length, 1)
})

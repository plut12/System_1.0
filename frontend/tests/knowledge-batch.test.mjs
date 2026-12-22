// 验证知识文档批量操作的资格筛选、顺序执行、部分失败和中途停止。
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { test } from 'node:test'
import ts from 'typescript'

const source = await readFile(new URL('../src/lib/knowledgeBatch.ts', import.meta.url), 'utf8')
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 } })
const { canBatchDocument, runDocumentBatch } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`)
// 构造带文档状态和原文件状态的批量操作样本。
const row = (id, status = 'ready', file_status = 'ready') => ({ id, name: `${id}.pdf`, status, file_status })

// 验证重建跳过活跃作业及不可用原件，重试只接受失败文档。
test('reindex skips active jobs and unavailable originals while retry only accepts failed documents', () => {
  const documents = [row('ready'), row('failed', 'failed'), row('running', 'running'), row('queued', 'queued'), row('lost', 'failed', 'deleted')]
  // 筛出符合重建条件的测试文档。
  assert.deepEqual(documents.filter(document => canBatchDocument('reindex', document)).map(document => document.id), ['ready', 'failed'])
  // 筛出符合重试条件的测试文档。
  assert.deepEqual(documents.filter(document => canBatchDocument('retry', document)).map(document => document.id), ['failed'])
  assert.equal(canBatchDocument('remove', documents[2]), true)
  assert.equal(canBatchDocument('remove', documents[4]), true)
  assert.equal(canBatchDocument('remove', row('gone', 'deleted')), false)
})

// 验证单项移除失败不会掩盖成功结果，也不影响后续条目。
test('one failed request does not hide successful removals or prevent later items from being attempted', async () => {
  const calls = [], progress = []
  // 记录移除顺序，并仅对指定文档模拟权限变化。
  const result = await runDocumentBatch('remove', [row('a'), row('b'), row('c')], async document => {
    calls.push(document.id)
    if (document.id === 'b') throw new Error('原件权限已变化')
  }, /* 收集逐项完成进度以核对成功与失败后的计数。 */ (done, total) => progress.push([done, total]), /* 允许单项失败后继续处理后续文档。 */ () => true)
  assert.deepEqual(calls, ['a', 'b', 'c'])
  // 取得结果中的文档标识以对照实际移除清单。
  assert.deepEqual(result.succeeded.map(document => document.id), ['a', 'c'])
  assert.equal(result.failed[0].document.id, 'b')
  assert.equal(result.failed[0].message, '原件权限已变化')
  assert.deepEqual(progress, [[0, 3], [1, 3], [2, 3], [3, 3]])
})

// 验证批量请求串行发送，在途请求结束后停止并保留剩余项。
test('submissions are sequential and stopping during an outstanding request preserves the remaining items', async () => {
  let resolveFirst, running = true
  const calls = []
  // 记录首个请求并保持待定，让测试在它完成前通知停止。
  const pending = runDocumentBatch('remove', [row('a'), row('b')], document => {
    calls.push(document.id)
    // 保存首个请求的放行函数。
    return new Promise(resolve => { resolveFirst = resolve })
  }, /* 此场景只观察请求次序，无需单独记录进度。 */ () => {}, /* 根据测试控制的运行状态决定是否继续提交。 */ () => running)
  assert.deepEqual(calls, ['a'])
  running = false; resolveFirst()
  const result = await pending
  assert.deepEqual(calls, ['a'])
  // 提取已处理文档标识。
  assert.deepEqual(result.succeeded.map(document => document.id), ['a'])
  // 提取尚未处理文档标识。
  assert.deepEqual(result.unsubmitted.map(document => document.id), ['b'])
})

// 验证跳过的文档也有结果，且不发送请求或虚增执行进度。
test('skipped items are reported without sending requests or inflating progress', async () => {
  const calls = [], progress = []
  // 记录实际发出的文档操作。
  const result = await runDocumentBatch('retry', [row('good'), row('bad', 'failed'), row('active', 'running')], async document => calls.push(document.id), (done, total) => progress.push([done, total]), () => true)
  assert.deepEqual(calls, ['bad'])
  assert.equal(result.skipped.length, 2)
  assert.deepEqual(progress, [[0, 1], [1, 1]])
})

// 验证操作开始前若失权或离开页面，则不发送写请求。
test('permission loss or departure before starting sends no mutation requests', async () => {
  let calls = 0
  // 统计是否有意外发出的写请求。
  const result = await runDocumentBatch('remove', [row('a'), row('b')], async () => calls++, () => {}, () => false)
  assert.equal(calls, 0)
  assert.equal(result.unsubmitted.length, 2)
  assert.equal(result.succeeded.length, 0)
})

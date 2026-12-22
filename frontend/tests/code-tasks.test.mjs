import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { readFile } from 'node:fs/promises'
import { test } from 'node:test'
import ts from 'typescript'
import { parse, compileScript } from '@vue/compiler-sfc'
import { createSSRApp, ref } from 'vue'
import { renderToString } from 'vue/server-renderer'

async function source(path) {
  return readFile(new URL('../src/' + path, import.meta.url), 'utf8')
}
function moduleURL(text) {
  const { outputText } = ts.transpileModule(text, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 } })
  const module = outputText.replace(/from ['"]vue['"]/g, "from '" + import.meta.resolve('vue') + "'")
  return 'data:text/javascript;base64,' + Buffer.from(module).toString('base64')
}
const load = text => import(moduleURL(text))
const codeTasks = moduleURL(await source('lib/codeTasks.ts'))
const { checkedSource, scriptDiff, codeDeliveryChecks } = await import(codeTasks)
const { toolChoice, codeInputError } = await load(await source('api/turnCapabilities.ts'))

test('the picker never grants code via the CSV capability and requires explicit catalog availability', () => {
  assert.equal(toolChoice({ key: 'csv_statistics', direct_available: true }).codeMode, undefined)
  assert.ok(toolChoice({ key: 'sandbox_code', direct_available: true }).reason)
  const choice = toolChoice({ key: 'sandbox_code', available: true })
  assert.equal(choice.codeMode, 'requested')
  assert.equal(choice.reason, undefined)
})

test('the code input check covers empty, pending, project, size and format boundaries', () => {
  const input = (name, mb = 1) => ({ name, status: 'ready', size_bytes: mb * 1024 ** 2 })
  assert.equal(codeInputError([input('甲.CSV', 20), input('乙.XLSX', 20), input('丙.txt', 5), input('丁.MD', 5)]), '')
  assert.equal(codeInputError(Array(10).fill(input('a.md'))), '')
  for (const invalid of [[], [input('a.txt', 0)], [input('a.xls')], [input('a.csv', 21)], Array(11).fill(input('a.txt')),
    Array(3).fill(input('a.xlsx', 17)), [{ ...input('a.csv'), status: 'pending' }], [{ ...input('a.csv'), workspace_source_id: 'A' }]]) {
    assert.ok(codeInputError(invalid))
  }
})

test('file acceptance checks preserve zero, exclude empty dimensions and reject malformed or ambiguous contracts', () => {
  assert.deepEqual(codeDeliveryChecks(), { checks: [], error: '' })
  const checks = [{ name: 's.csv', rows: 0, columns: 1 }, { name: 't.xlsx', rows: 499999, columns: 2048 },
    { name: 'report.md' }, { name: 'A_b-1.png' }, { name: 'data.txt' }]
  assert.deepEqual(codeDeliveryChecks(checks), { checks, error: '' })
  assert.deepEqual(codeDeliveryChecks([{ name: 's.csv', rows: '0', columns: '' }]).checks, [{ name: 's.csv', rows: 0 }])
  assert.ok(codeDeliveryChecks([{ name: 's.csv', rows: '1' }], true).error)
  assert.ok(codeDeliveryChecks([{ name: 's.csv' }, { name: 'S.csv' }]).error)
  const ten = Array.from({ length: 10 }, (_, i) => ({ name: 'f' + i + '.csv' }))
  assert.equal(codeDeliveryChecks(ten).error, '')
  assert.ok(codeDeliveryChecks([...ten, { name: 'extra.md' }]).error)
  for (const name of ['', '../x.csv', 'x.xls', 'x.CSV', '结果.csv', 'a '.repeat(4) + '.md', 'a'.repeat(65) + '.csv']) {
    assert.ok(codeDeliveryChecks([{ name }]).error, name)
  }
  for (const invalid of [{ rows: -1 }, { rows: 500000 }, { rows: '1.2' }, { rows: false }, { rows: '1e3' },
    { columns: 0 }, { columns: 2049 }, { name: 'x.png', rows: 1 }, { name: 'x.md', columns: 5 }]) {
    assert.ok(codeDeliveryChecks([{ name: 'summary.xlsx', ...invalid }]).error, JSON.stringify(invalid))
  }
})

test('the optional editor shows only applicable fields for each required file', async () => {
  const filename = 'CodeDeliveryChecks.vue'
  const parsed = parse(await source('components/' + filename), { filename })
  const script = compileScript(parsed.descriptor, { id: 'delivery-editor', inlineTemplate: true }).content
  const { default: Editor } = await load(script.replace("from '../lib/codeTasks'", "from '" + codeTasks + "'"))
  const render = modelValue => renderToString(createSSRApp(Editor, { modelValue, disabled: false }))
  const empty = await render([])
  assert.ok(empty.includes('可选') && !empty.includes('<input'))
  const html = await render([{ name: 'summary.xlsx', rows: 0, columns: 1 }, { name: 'chart.png' }])
  assert.equal(html.match(/<input /g)?.length, 4)
  for (const field of ['summary.xlsx', 'chart.png', '不含首行表头', 'value="0"', 'value="1"']) assert.ok(html.includes(field), field)
})

test('the script viewer verifies the exact UTF-8 bytes, version number and task digest, including trailing whitespace', async () => {
  const original = 'print("海试")\r\n'
  const sha256 = createHash('sha256').update(original).digest('hex')
  const receipt = { version: 2, sha256, bytes: Buffer.byteLength(original) }
  const script = { version: 2, sha256, source: original }
  assert.equal(await checkedSource(script, receipt), original)
  for (const change of [{ source: original.trim() }, { source: original.replace('海', '试') }, { version: 3 }, { sha256: 'a'.repeat(64) }]) {
    await assert.rejects(checkedSource({ ...script, ...change }, receipt))
  }
  await assert.rejects(checkedSource(script, { ...receipt, bytes: original.length }))
})

test('line diff preserves unchanged lines and limits work for large, disjoint versions', () => {
  assert.deepEqual(scriptDiff('A\nB\nC', 'A\nD\nC'), [
    { kind: 'same', body: '  A\n' }, { kind: 'remove', body: '− B\n' },
    { kind: 'add', body: '+ D\n' }, { kind: 'same', body: '  C\n' },
  ])
  assert.deepEqual(scriptDiff('A\nB', 'A\nB'), [{ kind: 'same', body: '  A\n  B\n' }])
  const large = scriptDiff('A\n'.repeat(5000), 'B\n'.repeat(5000))
  assert.deepEqual(large.map(group => group.kind), ['remove', 'add', 'same'])
})

test('approval renders read-only files, model visibility, delivery bounds, execution budget and exact script with escaped names', async () => {
  const filename = 'CodeApprovalScope.vue'
  const parsed = parse(await source('components/' + filename), { filename })
  const { default: Approval } = await load(compileScript(parsed.descriptor, { id: 'code-scope', inlineTemplate: true }).content)
  const scope = { inputs: [{ name: '<img>.csv', alias: 'input_1.csv', size_bytes: 8, sha256: 'b'.repeat(64) }],
    model: 'test-model', model_visibility: '仅结构与受限摘要', network: 'none', outputs: ['XLSX', 'PNG'], max_outputs: 5,
    max_runs: 8, max_seconds: 240, step_seconds: 60, expires_minutes: 15, version: 2, sha256: 'a'.repeat(64), internal: 'private-marker' }
  const html = await renderToString(createSSRApp(Approval, { scope }))
  for (const expected of ['&lt;img&gt;.csv', 'input_1.csv', 'test-model', '仅结构与受限摘要', '无网络', '5 份', 'XLSX、PNG', '8 次', '60 秒', '240 秒', '15 分钟', 'v2', scope.sha256]) {
    assert.ok(html.includes(expected), expected)
  }
  assert.ok(!html.includes('private-marker') && !html.includes('<img>'))
  const checks = [{ name: 'summary.xlsx', rows: 0, columns: 2 }, { name: 'chart.png' }]
  const limited = await renderToString(createSSRApp(Approval, { scope: { ...scope, checks } }))
  for (const expected of ['summary.xlsx', '0 行数据（不含表头）', '2 列', 'chart.png', '不能多交或漏交']) {
    assert.ok(limited.includes(expected), expected)
  }
})

test('script content is fetched on demand, discarded on close and never shown when a version fails verification', async () => {
  const raw = (await source('components/CodeRunPanel.vue')).match(/<script setup lang="ts">([\s\S]*?)<\/script>/)[1]
  const panel = await load(raw
    .replace("computed, onUnmounted, ref, watch", "computed, ref, watch")
    .replace(/import .* from '\.\.\/api\/.*'/g, '')
    .replace(/import .* from '\.\.\/lib\/codeTasks'/,
      'let getCodeScript, checkedSource, scriptDiff; export function setReaders(...args) { [getCodeScript, checkedSource, scriptDiff] = args }')
    .replace(/const props = defineProps<[^\n]+/, "const props = { runId: 'sample', code: { versions: [] } }")
    .replace('onUnmounted(close)', '')
    + '\nexport { inspect, close, lines, busy, error }')
  const reads = []
  panel.setReaders((id, version, signal) => new Promise(resolve => reads.push({ id, version, signal, resolve })), checkedSource, scriptDiff)
  const receipt = (version, text) => ({ version, sha256: createHash('sha256').update(text).digest('hex'), bytes: Buffer.byteLength(text) })
  const v1 = receipt(1, 'A'), v2 = receipt(2, 'B')
  assert.equal(reads.length, 0)
  const late = panel.inspect(v1)
  assert.equal(panel.busy.value, true)
  panel.close()
  assert.equal(reads[0].signal.aborted, true)
  reads[0].resolve({ ...v1, source: 'A' })
  await late
  assert.deepEqual(panel.lines.value, [])
  const comparison = panel.inspect(v2, v1)
  assert.deepEqual(reads.slice(1).map(item => [item.id, item.version]), [['sample', 2], ['sample', 1]])
  reads[1].resolve({ ...v2, source: 'B' })
  reads[2].resolve({ ...v1, source: 'A' })
  await comparison
  assert.deepEqual(panel.lines.value, scriptDiff('A', 'B'))
  const tampered = panel.inspect(v2)
  reads[3].resolve({ ...v2, source: 'C' })
  await tampered
  assert.deepEqual(panel.lines.value, [])
  assert.match(panel.error.value, /校验/)
})

test('document preview only indexes confirmed code results and labels every final document as a delivery', async () => {
  const { useDocumentPreview } = await load(await source('composables/useDocumentPreview.ts'))
  const artifacts = ['draft', 'first', 'second'].map(id => ({ id, name: id + '.md', status: 'ready' }))
  const messages = ref([{ id: 'task', role: 'assistant', run: { task_run_id: 'task' }, status: 'complete', attachments: [] }])
  const ui = useDocumentPreview(ref('chat'), messages)
  const run = { id: 'task', conversation_id: 'chat', code: { unknown: false },
    state: { artifacts, final_file_ids: ['first', 'second'] } }
  ui.acceptRun({ ...run, status: 'running' })
  assert.deepEqual(ui.availableDocuments.value, [])
  ui.acceptRun({ ...run, status: 'completed', code: { unknown: true } })
  assert.deepEqual(ui.availableDocuments.value, [])
  ui.acceptRun({ ...run, status: 'completed' })
  assert.deepEqual(ui.availableDocuments.value.map(item => [item.key, item.label]), [['first', '正式交付'], ['second', '正式交付']])
})

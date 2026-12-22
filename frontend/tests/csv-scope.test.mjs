import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { test } from 'node:test'
import ts from 'typescript'
import { parse, compileScript } from '@vue/compiler-sfc'
import { createSSRApp } from 'vue'
import { renderToString } from 'vue/server-renderer'

async function load(source) {
  const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 } })
  const module = outputText.replace(/from ['"]vue['"]/g, `from '${import.meta.resolve('vue')}'`)
  return import(`data:text/javascript;base64,${Buffer.from(module).toString('base64')}`)
}

test('CSV selector defaults to server delivery and treats absent catalog flags as disabled', async () => {
  const { toolChoice } = await load(await readFile(new URL('../src/api/turnCapabilities.ts', import.meta.url), 'utf8'))
  const csv = { key: 'csv_statistics', direct_available: true }
  assert.deepEqual(toolChoice(csv).selection, { kind: 'tool', key: csv.key, delivery_mode: 'server_only' })
  assert.deepEqual(toolChoice(csv).csvScope, { projects: false, devices: false })
  assert.deepEqual(toolChoice({ ...csv, sandbox_allow_projects: true, sandbox_allow_devices: true }).csvScope,
    { projects: true, devices: true })
  assert.deepEqual(toolChoice({ key: 'read_file' }).selection, { kind: 'tool', key: 'read_file' })
})

test('CSV approval displays only the supplied public scope and distinguishes server and device destinations', async () => {
  const source = await readFile(new URL('../src/components/CsvApprovalScope.vue', import.meta.url), 'utf8')
  const parsed = parse(source, { filename: 'CsvApprovalScope.vue' })
  const { default: Approval } = await load(compileScript(parsed.descriptor, { id: 'csv-scope', inlineTemplate: true }).content)
  const args = { tool_version: 2, source_kind: 'workspace_entry', name: '测点.csv', size_bytes: 512,
    sha256: 'a'.repeat(64), project_name: '海试项目', output_name: '统计摘要.csv', network: 'none',
    timeout_seconds: 45, cpu_cores: 0.5, memory_mib: 256, pids: 32, device_name: '测量站', _secret: 'private-marker' }
  const card = delivery_mode => renderToString(createSSRApp(Approval, { args: { ...args, delivery_mode } }))
  const device = await card('create_only')
  for (const value of ['项目文件', '测点.csv', '512', 'aaaaaaaaaaaa…', '海试项目', '统计摘要.csv', '测量站', '同名时另存', '无网络', '45 秒', '0.5 核', '32 个进程'])
    assert.ok(device.includes(value), value)
  assert.ok(!device.includes(args.sha256) && !device.includes('private-marker'))
  const server = await card('server_only')
  assert.ok(server.includes('仅服务器') && !server.includes('测量站'))
})

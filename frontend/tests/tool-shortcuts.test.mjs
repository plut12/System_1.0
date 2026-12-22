import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import ts from 'typescript'

const code = await readFile(new URL('../src/lib/toolShortcuts.ts', import.meta.url), 'utf8')
const { outputText } = ts.transpileModule(code, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 } })
const { toolGroups, exportableReply, transferableReply } = await import('data:text/javascript;base64,' + Buffer.from(outputText).toString('base64'))
const tool = (key, name) => ({ key, name, description: '', output_formats: [], direct_available: true, direct_supported: true })

test('Shortcuts group direct formats without exposing internal actions or substituting an unavailable search hit', () => {
  const rows = [tool('export-docx', 'Word 文档导出'), { ...tool('export-pdf', 'PDF 文档导出'), direct_available: false },
    tool('save_markdown', 'Markdown 交付'), tool('csv_statistics', 'CSV 统计'), tool('load_skill', '加载技能规程'),
    { ...tool('read_file', '资料文件读取'), direct_supported: false }]
  assert.equal(toolGroups(rows).length, 2)
  assert.equal(toolGroups(rows, 'PDF')[0].first.key, 'export-pdf')
  assert.equal(toolGroups(rows, '报告')[0].actions.length, 3)
  assert.equal(toolGroups(rows, '缺失值')[0].first.key, 'csv_statistics')
  assert.equal(toolGroups(rows, '技能规程').length, 0)
  assert.equal(toolGroups(rows, '资料文件读取').length, 0)
})

test('Only completed, readable, non-evidence replies are direct export candidates', () => {
  const reply = { role: 'assistant', status: 'complete', content: '样例' }
  assert.ok(exportableReply(reply))
  for (const patch of [{ role: 'user' }, { status: 'streaming' }, { content: ' ' },
    { run: { rag: { evidence_count: 2 } } }, { run: { rag: { citations: [{}] } } },
    { run: { integration: { id: 'one' } } }, { run: { knowledge_unavailable: true } }, { run: { file_unavailable: true } }])
    assert.equal(exportableReply({ ...reply, ...patch }), false)
})

test('External actions are offered on ordinary replies and explicit integration results only', () => {
  const reply = { role: 'assistant', status: 'complete', content: '样例' }
  assert.equal(transferableReply(reply), true)
  assert.equal(transferableReply({ ...reply, run: { task_run_id: 'one', integration: { id: 'a' } } }), true)
  assert.equal(transferableReply({ ...reply, run: { task_run_id: 'one', integration: { id: 'a', mode: 'live' } } }), false)
  for (const run of [{ file_unavailable: true }, { knowledge_unavailable: true }, { task_run_id: 'internal' },
    { file_sources: {} }, { rag: { evidence_count: 0 } }, { agent_run_id: 'expert' }, { academic_project_id: 'paper' }])
    assert.equal(transferableReply({ ...reply, run }), false)
  assert.equal(transferableReply({ ...reply, attachments: [{}] }), false)
})

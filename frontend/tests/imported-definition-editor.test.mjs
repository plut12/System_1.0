// 验证仅修改导入定义的元数据时，编辑器完整保留原始长指令。
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { test } from 'node:test'
import ts from 'typescript'

// 将测试源码封装为可导入的独立模块。
const url = source => `data:text/javascript;base64,${Buffer.from(source).toString('base64')}`

// 验证只修改元数据时，导入定义的长指令仍完整保存。
test('editing imported long instructions preserves the complete source when only metadata changes', async t => {
  const saves = []
  // 记录实际提交的定义字段，以核对原始指令。
  globalThis.__definitionSave = (...args) => { saves.push(args); return Promise.resolve({}) }
  // 清除本用例注入的定义保存接口。
  t.after(() => { delete globalThis.__definitionSave })
  const sfc = await readFile(new URL('../src/views/AgentSkillManagementView.vue', import.meta.url), 'utf8')
  const source = sfc.match(/<script setup lang="ts">([\s\S]*?)<\/script>/)[1]
    + '\nexport const controls = { edit, save, rows, form, kind, longInstructions, editorError }'
  const boundary = url(`export const listDefinitions = async () => ({items: [],total: 0})
    export const saveDefinition = (...args) => globalThis.__definitionSave(...args)
    export const configureControlledSearch = () => { throw Error('修改元数据不应调用搜索适配器') }`)
  const vue = url(`export { computed,ref,watch } from '${import.meta.resolve('vue')}'; export const onMounted = () => {}`)
  const router = url('export const useRoute = () => ({query: {tab: "skills"}})')
  const naive = url('export const useMessage = () => ({success: () => {}})')
  const client = url('export const api = async () => ({items: []})')
  const auth = url('export const useAuth = () => ({can: () => true})')
  const code = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 } }).outputText
    .replace("from 'vue'", `from '${vue}'`).replace("from 'vue-router'", `from '${router}'`)
    .replace("from 'naive-ui'", `from '${naive}'`).replace("from '../api/definitionCatalog'", `from '${boundary}'`)
    .replace("from '../api/client'", `from '${client}'`)
    .replace("from '../stores/auth'", `from '${auth}'`)
  const { controls: ui } = await import(url(code))
  const instructions = '完整来源规程'.repeat(2500)
  const row = { id: 'source-skill', key: 'wb-long-skill', name: '原名', description: '源包技能', instructions,
    version: 3, stage: 'custom', is_enabled: false, is_visible: true, is_builtin: false }
  ui.rows.value = [row]
  ui.edit(row)
  assert.equal(ui.longInstructions.value, true)
  assert.equal(ui.form.value.instructions, instructions, 'loaded instructions are never truncated')
  ui.form.value.name = '调整后的名称'
  await ui.save()
  assert.equal(ui.editorError.value, '')
  assert.equal(saves.length, 1)
  assert.equal(saves[0][0], 'skills')
  assert.equal(saves[0][1].name, '调整后的名称')
  assert.equal(saves[0][1].expected_version, 3)
  assert.equal(Object.hasOwn(saves[0][1], 'instructions'), false, 'unchanged source does not pass through the manual edit limit')
  assert.equal(row.instructions, instructions)
  const shortRow = { ...row, instructions: '短规程' }
  ui.rows.value = [shortRow]
  ui.edit(shortRow)
  assert.equal(ui.longInstructions.value, false)
  ui.form.value.instructions = '修订的短规程'
  await ui.save()
  assert.equal(saves[1][1].instructions, '修订的短规程', 'actual manual edits still reach the API')
})

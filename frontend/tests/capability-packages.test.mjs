// 验证能力包预览与导入请求的表单、哈希和取消信号，并检查预览失效后的保存行为。
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { test } from 'node:test'
import ts from 'typescript'
import { nextTick, reactive } from 'vue'

// 将模块源码转为可独立导入的数据地址。
const moduleUrl = source => `data:text/javascript;base64,${Buffer.from(source).toString('base64')}`
// 将测试使用的 TypeScript 模块转为 ES 模块。
const transpile = source => ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 } }).outputText
// 构造带命名空间和内容哈希的能力包预检结果。
const preview = (namespace = 'paper') => ({ package: { name: '论文写作专家', version: '1.0.0', namespace, sha256: 'a'.repeat(64), kind: 'expert', file_count: 4 }, agents: [], skills: [], warnings: [], blockers: [], supported: true })

// 验证导入上传使用分段表单、绑定预检范围与哈希并传递取消信号。
test('package API uses multipart, binds the preview namespace/hash and preserves abort signals', async t => {
  const requests = []
  // 收集模拟 API 调用的参数，供核对请求内容。
  globalThis.__packageApi = (...args) => { requests.push(args); return Promise.resolve({}) }
  // 测试结束后移除模拟的包接口。
  t.after(() => { delete globalThis.__packageApi })
  const source = await readFile(new URL('../src/api/capabilityPackages.ts', import.meta.url), 'utf8')
  const boundary = moduleUrl('export const api = (...args) => globalThis.__packageApi(...args)')
  const api = await import(moduleUrl(transpile(source).replace("from './client'", `from '${boundary}'`)))
  const file = new File(['fixture archive'], 'paper.zip'), signal = new AbortController().signal
  await api.previewCapabilityPackage(file, '  paper  ', signal)
  assert.equal(requests[0][0], '/admin/capability-packages/preview')
  const request = requests[0][1]
  assert.ok(request.body instanceof FormData)
  assert.equal(request.body.get('namespace'), 'paper')
  assert.equal(request.body.get('file').name, 'paper.zip')
  assert.equal(request.headers, undefined, 'browser generates the multipart boundary')
  assert.equal(request.signal, signal)
  await api.importCapabilityPackage(file, preview('preview-bound-name'), false, signal)
  assert.equal(requests[1][0], '/admin/capability-packages')
  assert.equal(requests[1][1].body.get('namespace'), 'preview-bound-name')
  assert.equal(requests[1][1].body.get('expected_sha256'), 'a'.repeat(64))
  assert.equal(requests[1][1].body.get('enable'), 'false')
  // 验证缺少有效预检信息时导入入口直接拒绝。
  assert.throws(() => api.importCapabilityPackage(file, { package: {} }, true), /先完成导入预览/)
  assert.equal(requests.length, 2, 'invalid preview never reaches HTTP')
})

// 验证弹窗舍弃过期预检，输入变化后需重新预检且只在显式保存时写入。
test('import modal isolates stale previews, invalidates changed inputs and only persists on explicit save', async t => {
  const calls = [], saves = [], emitted = [], props = reactive({ show: true })
  globalThis.__packageModalProps = props
  // 记录弹窗向父组件发出的事件。
  globalThis.__packageModalEmit = (...args) => emitted.push(args)
  // 暂缓每次预检，以便按任意顺序交付结果。
  globalThis.__packagePreview = (file, namespace, signal) => new Promise(resolve => calls.push({ file, namespace, signal, resolve }))
  // 记录导入请求并返回可供弹窗处理的成功结果。
  globalThis.__packageImport = (...args) => { saves.push(args); return Promise.resolve({ package: {}, agents: [], skills: [], warnings: [], blockers: [], reused: false }) }
  // 删除当前场景注入的弹窗属性及模拟接口。
  t.after(() => { for (const key of ['__packageModalProps', '__packageModalEmit', '__packagePreview', '__packageImport']) delete globalThis[key] })
  const sfc = await readFile(new URL('../src/components/WorkBuddyImportModal.vue', import.meta.url), 'utf8')
  const source = sfc.match(/<script setup lang="ts">([\s\S]*?)<\/script>/)[1]
    .replace(/defineProps<[^\n]+>\(\)/, 'globalThis.__packageModalProps')
    .replace(/defineEmits<[^\n]+>\(\)/, 'globalThis.__packageModalEmit')
    .replace('onUnmounted(() => { epoch++; controller?.abort() })', '')
    + '\nexport const controls = { file, namespace, preview, enable, error, inspecting, selectFile, setNamespace, inspect, save, close }'
  const boundary = moduleUrl('export const previewCapabilityPackage = (...args) => globalThis.__packagePreview(...args); export const importCapabilityPackage = (...args) => globalThis.__packageImport(...args)')
  const code = transpile(source).replace("from 'vue'", `from '${import.meta.resolve('vue')}'`)
    .replace("from '../api/capabilityPackages'", `from '${boundary}'`)
  const { controls: ui } = await import(moduleUrl(code))
  // 模拟用户选择指定名称的文件。
  const select = name => ui.selectFile({ target: { files: [new File(['bytes'], name)] } })
  select('first.zip')
  const first = ui.inspect()
  await ui.inspect()
  assert.equal(calls.length, 1, 'double preview clicks do not duplicate requests')
  select('second.zip')
  assert.equal(calls[0].signal.aborted, true)
  const second = ui.inspect()
  calls[0].resolve(preview('stale'))
  await first
  assert.equal(ui.preview.value, null, 'a late result cannot restore the previous file preview')
  calls[1].resolve(preview('second'))
  await second
  assert.equal(ui.preview.value.package.namespace, 'second')
  assert.equal(saves.length, 0, 'preview never imports or runs anything')
  ui.setNamespace('new-space')
  assert.equal(ui.preview.value, null)
  await ui.save()
  assert.equal(saves.length, 0)
  const third = ui.inspect()
  const blocked = preview('new-space'); blocked.blockers = ['尚未适配的连接器']; blocked.supported = false
  calls[2].resolve(blocked)
  await third
  assert.equal(ui.enable.value, false, 'unmapped required capabilities cannot be enabled')
  await ui.save()
  assert.equal(saves.length, 1)
  assert.equal(saves[0][2], false, 'blocked packages may be stored as disabled definitions')
  assert.deepEqual(saves[0][1], blocked)
  assert.equal(emitted[0][0], 'imported')
  assert.deepEqual(emitted[1], ['update:show', false])
  ui.preview.value = { ...preview(), package: { ...preview().package, conflict: true } }
  await ui.save()
  assert.equal(saves.length, 1, 'namespace conflicts cannot be submitted')
  ui.setNamespace('closing')
  const closing = ui.inspect()
  props.show = false
  await nextTick()
  assert.equal(calls[3].signal.aborted, true)
  calls[3].resolve(preview('too-late'))
  await closing
  assert.equal(ui.preview.value, null)
  assert.equal(ui.file.value, null)
})

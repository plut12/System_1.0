// 模拟语音识别会话，验证光标插入、输入长度、错误恢复和过期回调处理。
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { test } from 'node:test'
import { effectScope, nextTick, ref } from 'vue'
import ts from 'typescript'

const source = ts.transpileModule(await readFile(new URL('../src/composables/useSpeechInput.ts', import.meta.url), 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.ES2022, target: ts.ScriptTarget.ES2022 },
}).outputText.replace("from 'vue'", `from '${import.meta.resolve('vue')}'`)
const { useSpeechInput } = await import(`data:text/javascript;base64,${Buffer.from(source).toString('base64')}`)

// 建立可模拟识别事件、选区及字数限制的语音输入环境。
function fixture(t, { text = '原有草稿', selection, limit = 20000, unsupported = false } = {}) {
  const sessions = []
  class Recognition {
    // 登记新识别会话，便于测试向特定会话发送迟到事件。
    constructor() { sessions.push(this) }
    // 模拟识别启动并派发启动事件。
    start() { this.onstart?.() }
    // 记录正常停止请求。
    stop() { this.stopped = true }
    // 记录强制取消请求。
    abort() { this.aborted = true }
    // 把测试转写结果转换成浏览器事件并交给识别回调。
    result(rows) { /* 为每个转写片段保留内容及是否最终结果的标志。 */ this.onresult?.({ results: rows.map(([transcript, isFinal]) => ({ 0: { transcript }, isFinal })) }) }
  }
  globalThis.window = { isSecureContext: true, ...(!unsupported ? { webkitSpeechRecognition: Recognition } : {}) }
  const draft = ref(text), scopeKey = ref('chat-a'), disabled = ref(false)
  const scope = effectScope(), positions = []
  // 在受控响应式作用域内连接草稿、权限状态与语音输入逻辑。
  const speech = scope.run(() => useSpeechInput({ draft: () => draft.value, scopeKey: () => scopeKey.value,
    // 模拟业务操作对语音输入的禁用状态。
    disabled: () => disabled.value, /* 提供当前草稿的最大长度。 */ maxLength: () => limit, /* 提供识别文字应插入的选区。 */ selection: () => selection,
    // 保存写回草稿和光标位置，供核对文本插入。
    update: (value, cursor) => { draft.value = value; positions.push(cursor) },
  }))
  // 停止响应式作用域并移除模拟浏览器对象。
  t.after(() => { scope.stop(); delete globalThis.window })
  // 允许测试主动释放识别所依赖的作用域。
  return { speech, draft, scopeKey, disabled, sessions, positions, dispose: () => scope.stop() }
}

// 验证中文临时转写与最终结果分离，累计结果不会在光标处重复插入。
test('Chinese interim results stay separate; cumulative finals insert at the cursor without duplicates', async t => {
  const f = fixture(t, { text: '前后', selection: { start: 1, end: 1 } })
  f.speech.start()
  const session = f.sessions[0]
  assert.equal(session.lang, 'zh-CN')
  assert.equal(f.speech.state.value, 'listening')
  session.result([['临时', false]])
  assert.equal(f.draft.value, '前后')
  assert.equal(f.speech.interim.value, '临时')
  session.result([['中文', true], ['内容', false]])
  await nextTick()
  session.result([['中文', true], ['内容', true]])
  assert.equal(f.draft.value, '前中文内容后')
  assert.equal(f.positions.at(-1), 5)
  f.speech.stop()
  session.result([['中文', true], ['内容。', true]])
  session.onend()
  assert.equal(f.draft.value, '前中文内容。后')
  assert.equal(f.speech.active.value, false)
})

// 验证识别文字替换选区并遵守已有文本与 Unicode 长度约束。
test('selected text is replaced and maxlength respects existing text and Unicode', t => {
  const f = fixture(t, { text: '前替换后', selection: { start: 1, end: 3 }, limit: 5 })
  f.speech.start()
  f.sessions[0].result([['中😀文', true]])
  assert.equal(f.draft.value, '前中😀后')
  assert.equal(f.draft.value.length, 5)
  assert.match(f.speech.error.value, /字数上限/)
  assert.equal(f.sessions[0].aborted, true)
})

// 验证手动编辑、会话切换、开始忙碌及卸载都会废弃迟到回调。
test('manual edits, conversation switches, busy transitions and disposal invalidate late callbacks', t => {
  for (const action of ['edit', 'scope', 'busy', 'dispose']) {
    const f = fixture(t)
    f.speech.start()
    const session = f.sessions[0], late = session.onresult
    if (action === 'edit') f.draft.value = '手动修改'
    if (action === 'scope') f.scopeKey.value = 'chat-b'
    if (action === 'busy') f.disabled.value = true
    if (action === 'dispose') f.dispose()
    late({ results: [{ 0: { transcript: '过期结果' }, isFinal: true }] })
    assert.equal(f.draft.value, action === 'edit' ? '手动修改' : '原有草稿')
    assert.equal(session.aborted, true)
    assert.equal(f.speech.active.value, false)
  }
})

// 验证权限、设备、网络或未识别到语音时保留草稿且可重试。
test('permission, device, network and no-speech errors preserve the draft and allow retry', t => {
  const f = fixture(t)
  for (const code of ['not-allowed', 'audio-capture', 'network', 'no-speech', 'service-not-allowed']) {
    f.speech.start()
    f.sessions.at(-1).onerror({ error: code })
    assert.equal(f.draft.value, '原有草稿')
    assert.equal(f.speech.active.value, false)
    assert.ok(f.speech.error.value)
  }
  f.speech.start()
  assert.equal(f.speech.error.value, '')
})

// 验证浏览器不支持、安全条件不足、草稿已满或禁用时均不启动录音。
test('unsupported and insecure browsers, full drafts and blocked state do not start capture', t => {
  const f = fixture(t, { unsupported: true })
  f.speech.start()
  assert.match(f.speech.error.value, /不支持/)
  assert.equal(f.speech.active.value, false)
  const g = fixture(t, { limit: 4 })
  g.speech.start()
  assert.match(g.speech.error.value, /字数上限/)
  assert.equal(g.sessions.length, 0)
  g.draft.value = '短'
  window.isSecureContext = false
  g.speech.start()
  assert.match(g.speech.error.value, /HTTPS/)
  window.isSecureContext = true
  g.disabled.value = true
  g.speech.start()
  assert.equal(g.sessions.length, 0)
})

// 验证释放真实响应式作用域会中止识别并清理资源。
test('actual scope disposal aborts recognition and clears resources', t => {
  const f = fixture(t)
  f.speech.start()
  f.dispose()
  assert.equal(f.sessions[0].aborted, true)
  assert.equal(f.sessions[0].onresult, null)
})

// 验证启动超时或浏览器同步抛错时释放录音且保留草稿。
test('startup timeout and synchronous browser failures release capture without changing the draft', t => {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const f = fixture(t)
  // 模拟识别器启动后没有返回任何事件。
  window.webkitSpeechRecognition.prototype.start = function () {}
  f.speech.start()
  assert.equal(f.speech.state.value, 'starting')
  t.mock.timers.tick(20000)
  assert.equal(f.speech.active.value, false)
  assert.equal(f.sessions[0].aborted, true)
  assert.match(f.speech.error.value, /启动超时/)
  // 模拟设备在启动阶段同步抛出异常。
  window.webkitSpeechRecognition.prototype.start = function () { throw new Error('device unavailable') }
  f.speech.start()
  assert.equal(f.speech.active.value, false)
  assert.match(f.speech.error.value, /无法启动/)
  assert.equal(f.draft.value, '原有草稿')
})

// 验证达到两分钟上限时正常停止，缺少结束事件也不会一直锁住发送。
test('two-minute limit stops gracefully, and a missing onend cannot leave sending blocked', t => {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const f = fixture(t)
  f.speech.start()
  f.sessions[0].result([['已识别文字', true]])
  t.mock.timers.tick(120000)
  assert.equal(f.speech.state.value, 'stopping')
  assert.equal(f.sessions[0].stopped, true)
  t.mock.timers.tick(4000)
  assert.equal(f.speech.active.value, false)
  assert.equal(f.draft.value, '原有草稿已识别文字')
  f.speech.start()
  assert.equal(f.speech.state.value, 'listening')
  assert.equal(f.speech.error.value, '')
})

// 验证长度上限落在辅助平面字符中间时舍弃整个字符。
test('an astral character cut by maxlength is omitted as a whole', t => {
  const f = fixture(t, { text: '前后', selection: { start: 1, end: 1 }, limit: 4 })
  f.speech.start()
  f.sessions[0].result([['中😀', true]])
  assert.equal(f.draft.value, '前中后')
  assert.equal(f.speech.active.value, false)
})

// 验证旧会话迟到的识别事件不能覆盖新一轮输入。
test('late events from an older session cannot overwrite a new recognition attempt', t => {
  const f = fixture(t)
  f.speech.start()
  const oldResult = f.sessions[0].onresult, oldEnd = f.sessions[0].onend
  f.speech.cancel()
  f.speech.start()
  oldResult({ results: [{ 0: { transcript: '旧会话' }, isFinal: true }] })
  oldEnd()
  assert.equal(f.speech.state.value, 'listening')
  assert.equal(f.draft.value, '原有草稿')
  f.sessions[1].result([['新语音', true]])
  assert.equal(f.draft.value, '原有草稿新语音')
})

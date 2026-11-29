// 管理浏览器语音识别会话，将最终识别文本插入草稿并处理取消和设备错误。
import { computed, onScopeDispose, ref, watch } from 'vue'

interface SpeechResult { isFinal: boolean; readonly [index: number]: { transcript: string } }
interface SpeechResults { readonly length: number; readonly [index: number]: SpeechResult }
interface SpeechRecognizer {
  lang: string; continuous: boolean; interimResults: boolean
  onstart: (() => void) | null
  onresult: ((event: { results: SpeechResults }) => void) | null
  onerror: ((event: { error: string }) => void) | null
  onend: (() => void) | null
  start(): void; stop(): void; abort(): void
}
type SpeechConstructor = new () => SpeechRecognizer
type SpeechWindow = Window & { SpeechRecognition?: SpeechConstructor; webkitSpeechRecognition?: SpeechConstructor }

// 检测浏览器提供的标准或兼容语音识别构造器。
function recognitionConstructor() {
  if (typeof window === 'undefined') return undefined
  const browser = window as SpeechWindow
  return browser.SpeechRecognition || browser.webkitSpeechRecognition
}

const errorMessages: Record<string, string> = {
  'not-allowed': '无法使用麦克风，请在浏览器的网站设置中允许麦克风权限后重试。',
  'service-not-allowed': '浏览器未允许语音识别，请检查网站权限或使用新版 Chrome / Edge。',
  'audio-capture': '未检测到可用麦克风，请检查设备连接及系统麦克风权限。',
  'network': '语音识别服务连接失败，请检查网络后重试。',
  'no-speech': '没有听到语音，请靠近麦克风后重试。',
  'language-not-supported': '当前浏览器的语音服务不支持中文识别。',
}

/** 识别结果仅写入当前草稿；临时结果单独展示，旧会话回调和手动编辑不会被覆盖。 */
export function useSpeechInput(options: {
  draft: () => string; scopeKey: () => string; disabled: () => boolean; maxLength: () => number
  selection: () => { start: number; end: number } | undefined
  update: (value: string, cursor: number) => void
}) {
  const supported = ref(!!recognitionConstructor())
  const state = ref<'idle' | 'starting' | 'listening' | 'stopping'>('idle')
  const interim = ref(''), error = ref('')
  // 除空闲外的识别状态均视为语音操作进行中。
  const active = computed(() => state.value !== 'idle')
  let recognizer: SpeechRecognizer | undefined, timer: ReturnType<typeof setTimeout> | undefined
  let published = '', received = false

  // 清除当前语音操作的超时定时器，避免旧计时器打断新一轮录入。
  function clearTimer() { if (timer !== undefined) clearTimeout(timer); timer = undefined }
  // 释放当前识别器和监听资源，使后续会话可以重新启动录音。
  function release(abort = false) {
    const previous = recognizer
    recognizer = undefined
    clearTimer(); state.value = 'idle'; interim.value = ''
    if (previous) {
      previous.onstart = previous.onresult = previous.onerror = previous.onend = null
      if (abort) { try { previous.abort() } catch { /* 浏览器可能已经关闭结束的识别会话。 */ } }
    }
  }
  // 使本次识别的回调失效并取消采集，保留已提交到草稿的文字。
  function cancel() { release(true) }
  // 请求识别器结束当前采集；若浏览器未发送结束事件，由超时逻辑恢复输入状态。
  function stop() {
    if (!recognizer || state.value === 'stopping') return
    state.value = 'stopping'; clearTimer()
    // 部分浏览器服务可能不触发 onend，需主动解除输入框的占用状态。
    // 停止识别超时后取消会话，并提示已确认文字保留在草稿。
    timer = setTimeout(() => { error.value = '语音输入已结束，已识别的文字保留在草稿中。'; cancel() }, 4000)
    try { recognizer.stop() } catch { cancel() }
  }
  // 检查浏览器能力和输入状态后启动识别，区分临时与最终结果，只将有效文本插入限定范围内的草稿。
  function start() {
    if (options.disabled() || active.value) return
    error.value = ''
    const Constructor = recognitionConstructor()
    supported.value = !!Constructor
    if (!Constructor) { error.value = '当前浏览器不支持语音输入，请使用新版 Chrome / Edge。'; return }
    if (window.isSecureContext === false) { error.value = '语音输入需要 HTTPS 或 localhost，请通过安全地址访问。'; return }
    const draft = options.draft(), selection = options.selection()
    const startAt = Math.max(0, Math.min(selection?.start ?? draft.length, draft.length))
    const endAt = Math.max(startAt, Math.min(selection?.end ?? startAt, draft.length))
    const prefix = draft.slice(0, startAt), suffix = draft.slice(endAt)
    const available = options.maxLength() - prefix.length - suffix.length
    if (available <= 0) { error.value = '草稿已达到字数上限，请删减内容后再使用语音输入。'; return }
    published = draft; received = false
    const scope = options.scopeKey()
    try {
      const session = new Constructor()
      recognizer = session; state.value = 'starting'
      session.lang = 'zh-CN'; session.continuous = true; session.interimResults = true
      // 用本次采集的身份标记检查回调是否仍有效，忽略已取消会话的迟到事件。
      const current = () => recognizer === session && scope === options.scopeKey() && !options.disabled()
      // 忽略旧会话的启动事件，避免停止中的识别被重新置为监听。
      session.onstart = () => {
        if (!current()) return
        if (state.value === 'stopping') return
        clearTimer(); state.value = 'listening'
        timer = setTimeout(stop, 120000)
      }
      // 只处理当前识别会话，将确定文本与临时结果分开更新。
      session.onresult = event => {
        if (!current()) return
        let finalText = '', pending = ''
        for (let index = 0; index < event.results.length; index++) {
          const result = event.results[index]
          if (result) {
            if (result.isFinal) finalText += result[0]?.transcript || ''
            else pending += result[0]?.transcript || ''
          }
        }
        // 按 maxlength 截断时保留完整的 Unicode 辅助平面字符。
        const text = finalText.slice(0, available).replace(/[\uD800-\uDBFF]$/, '')
        interim.value = pending
        if (text) {
          received = true
          const next = prefix + text + suffix
          if (next !== published) { published = next; options.update(next, prefix.length + text.length) }
        }
        if (finalText.length >= available) { error.value = '草稿已达到字数上限，语音输入已停止。'; cancel() }
      }
      // 仅为当前会话展示识别故障，主动取消不产生错误提示。
      session.onerror = event => {
        if (!current()) return
        if (event.error !== 'aborted') error.value = errorMessages[event.error] || '语音识别暂不可用，请稍后重试。'
        cancel()
      }
      // 当前会话结束时释放识别器，无文本且无其他错误时提示重试。
      session.onend = () => {
        if (!current()) return
        if (!received && !error.value) error.value = '没有识别到文字，请重试。'
        release()
      }
      // 麦克风未按时启动时取消等待，并提示检查浏览器权限。
      timer = setTimeout(() => { error.value = '麦克风启动超时，请检查浏览器权限后重试。'; cancel() }, 20000)
      session.start()
    } catch { error.value = '无法启动语音输入，请检查麦克风和浏览器权限后重试。'; cancel() }
  }
  // 按当前识别状态在开始与停止之间切换，避免重复启动。
  function toggle() { if (active.value) stop(); else start() }
  // 识别期间若草稿被用户另行修改则取消，避免覆盖新输入。
  watch(options.draft, value => { if (active.value && value !== published) cancel() }, { flush: 'sync' })
  // 范围或可操作状态变化时结束识别并清除旧提示。
  watch(() => [options.scopeKey(), options.disabled()], () => { cancel(); error.value = '' }, { flush: 'sync' })
  onScopeDispose(cancel)
  return { supported, state, active, interim, error, start, stop, cancel, toggle }
}

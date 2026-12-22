<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { formatTime } from '../api/client'
import { getCodeScript, type CodeTask, type CodeVersion } from '../api/tasks'
import { checkedSource, scriptDiff, type ChangedLines } from '../lib/codeTasks'

const props = defineProps<{ runId: string; code: CodeTask; pendingVersion?: number }>()
const approvals = { pending: '尚未授权', task: '本任务内自动执行', step: '逐次确认' }
const versions = computed(() => [...props.code.versions].sort((a, b) => b.version - a.version))
const shown = ref<{ receipt: CodeVersion; previous?: CodeVersion }>()
const busy = ref(false), error = ref(''), lines = ref<ChangedLines[]>([])
let request: AbortController | undefined

// 源码仅在用户展开时读取，关闭或切换任务时立即丢弃，避免迟到响应写入其他任务。
function close() {
  request?.abort()
  request = undefined
  shown.value = undefined
  busy.value = false
  lines.value = []
  error.value = ''
}
watch(() => props.runId, close)
watch(versions, items => {
  const current = shown.value
  if (current && [current.receipt, current.previous].some(receipt => receipt &&
    !items.some(item => item.version === receipt.version && item.sha256 === receipt.sha256 && item.bytes === receipt.bytes))) close()
})
onUnmounted(close)
async function inspect(receipt: CodeVersion, previous?: CodeVersion) {
  close()
  const { signal } = request = new AbortController()
  shown.value = { receipt, previous }
  busy.value = true
  const read = async (item: CodeVersion) => checkedSource(await getCodeScript(props.runId, item.version, signal), item)
  try {
    const [source, before] = await Promise.all([read(receipt), previous ? read(previous) : undefined])
    if (!signal.aborted) lines.value = before === undefined ? [{ kind: 'same', body: source }] : scriptDiff(before, source)
  } catch {
    if (!signal.aborted) error.value = globalThis.crypto?.subtle ? '无法读取或校验此版本。请刷新任务并检查查看权限。' : '当前连接无法校验脚本，请使用 HTTPS 或本机地址。'
  } finally {
    if (!signal.aborted) busy.value = false
  }
}
</script>

<template>
  <section class="code-run" aria-label="沙箱编程进度">
    <div class="metrics">
      <strong>沙箱编程</strong>
      <span>{{ code.mode === 'propose' ? '模型建议' : '用户指定' }} · {{ approvals[code.approval] }}</span>
      <span>已执行 {{ code.runs }} / {{ code.max_runs }} 次</span>
      <span>已用 {{ (code.elapsed_ms / 1000).toFixed(1) }} / {{ code.max_seconds }} 秒</span>
      <span v-if="code.expires_at">授权到期 {{ formatTime(code.expires_at) }}</span>
    </div>
    <p v-if="code.unknown" class="warning" role="alert">上次执行结果待核查。核查完成前不能重新执行或交付文件。</p>
    <p v-else-if="code.error === 'CODE_EXPECTATION_MISMATCH'" class="warning" role="status">上次结果的文件名、文件数量或表格行列数不符合交付清单，尚未交付。</p>
    <p v-else-if="code.error" class="warning" role="status">最近一次执行未通过<template v-if="/^[A-Z0-9_]{1,80}$/.test(code.error)"> · {{ code.error }}</template></p>
    <details v-if="code.checks?.length && code.approval !== 'pending' && !pendingVersion">
      <summary>查看交付要求 · {{ code.checks.length }} 份文件</summary>
      <div v-for="file in code.checks" :key="file.name">
        <code>{{ file.name }}</code><span v-if="file.rows != null"> · {{ file.rows }} 行数据（不含表头）</span><span v-if="file.columns != null"> · {{ file.columns }} 列</span>
      </div>
    </details>
    <div v-for="(item, i) in versions" :key="item.version" class="version">
      <span>v{{ item.version }}<strong v-if="item.version === pendingVersion"> · 待确认</strong></span>
      <code :title="item.sha256">{{ item.sha256.slice(0, 12) }}…</code>
      <span class="add">+{{ item.added }}</span><span class="remove">−{{ item.removed }}</span>
      <button type="button" @click="inspect(item)">查看脚本 v{{ item.version }}</button>
      <button v-if="versions[i+1]" type="button" @click="inspect(item, versions[i+1])">对比 v{{ versions[i+1].version }}</button>
    </div>
    <section v-if="shown" class="viewer" aria-label="脚本内容">
      <div class="metrics">
        <strong v-if="shown.previous">v{{ shown.previous.version }} → v{{ shown.receipt.version }} 的改动</strong>
        <strong v-else>Python 脚本 v{{ shown.receipt.version }} · {{ shown.receipt.bytes }} 字节</strong>
        <button type="button" @click="close">收起脚本</button>
      </div>
      <p v-if="busy" role="status">正在校验脚本…</p>
      <p v-else-if="error" class="warning" role="alert">{{ error }}</p>
      <template v-else>
        <small>SHA-256 已核对 · {{ shown.receipt.sha256 }}</small>
        <pre tabindex="0" dir="ltr"><code><span v-for="(line, i) in lines" :key="i" :class="line.kind">{{ line.body }}</span></code></pre>
      </template>
    </section>
  </section>
</template>

<style scoped>
.code-run{margin:12px 0;font-size:12px;color:var(--text-secondary);line-height:1.7;overflow-wrap:anywhere}
.metrics,.version{display:flex;gap:6px 12px;align-items:center;flex-wrap:wrap}
.metrics strong{font-size:13px;color:var(--text-primary)}.version{border-top:1px solid var(--border-soft);padding-top:6px;margin-top:6px}
summary{cursor:pointer;width:fit-content;color:var(--accent);margin:6px 0}
.version code,.viewer small{color:var(--text-muted);font-size:11px}
.add{color:var(--success)}.remove,.warning{color:var(--danger)}
button{cursor:pointer;font:inherit;padding:4px 8px;background:var(--surface);border:1px solid var(--border);border-radius:6px;color:var(--text-secondary)}
button:hover,button:focus-visible{border-color:var(--accent);color:var(--accent)}
.viewer{margin-top:8px;padding:12px;background:var(--surface-sunken);border-radius:8px}.viewer .metrics{justify-content:space-between}
.viewer pre{white-space:pre;tab-size:4;max-height:360px;overflow:auto;border:1px solid var(--border-soft);background:var(--surface);padding:10px;margin:8px 0 0;color:var(--text-primary)}
.viewer .add{background:var(--success-soft)}.viewer .remove{background:var(--danger-soft)}
@media(pointer:coarse){button{min-height:44px}}
</style>

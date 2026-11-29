<!-- 根据专家运行的终态和失败信息展示恢复操作，在需要重新执行时请求确认。 -->
<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { NButton, NModal } from 'naive-ui'
import type { ManuscriptRun } from '../api/agents'

const props = defineProps<{ run: ManuscriptRun; disabled: boolean; restartDisabled?: boolean; modelName?: string; requestText?: string; retryLabel?: string }>()
const emit = defineEmits<{ retry: []; restart: [] }>()
const confirmOpen = ref(false)
// 只有失败或取消的运行才进入恢复操作判断。
const terminal = computed(() => ['failed', 'cancelled'].includes(props.run.status))
// 从允许公开的诊断字段中提取可展示的数值及中文名称。
const counters = computed(() => {
  const info = props.run.error_diagnostics || {}
  const labels: Record<string, string> = { received_bytes: '累计传输字节', line_bytes: '最大单行字节', event_bytes: '最大事件字节',
    content_characters: '有效正文字符', reasoning_characters: '思考内容字符', received_packets: '已接收事件数', max_output_tokens: '本阶段最大输出 tokens' }
  const limitLabels: Record<string, string> = { transport_bytes: '累计传输字节上限', line_bytes: '单行字节上限',
    event_bytes: '单事件字节上限', content_characters: '有效正文字符上限' }
  const limitLabel = typeof info.limit_kind === 'string' ? limitLabels[info.limit_kind] : undefined
  return [...(limitLabel && typeof info.limit === 'number' ? [{ key: 'limit', label: limitLabel, value: info.limit }] : []),
    ...Object.entries(labels).flatMap(/* 仅为实际返回的数值构建诊断项，避免将缺失值显示成零。 */ ([key, label]) => typeof info[key] === 'number' ? [{ key, label, value: info[key] as number }] : [])]
})
// 切换运行后收起前一个运行的确认框。
watch(() => props.run.run_id, () => { confirmOpen.value = false })
// 确认需要重新执行后向父组件传递重启意图，避免直接复用旧检查点。
function restart() {
  if (props.disabled || props.restartDisabled || !props.run.restart_required) return
  confirmOpen.value = false; emit('restart')
}
</script>
<template>
  <div v-if="terminal" class="agent-recovery-actions">
    <p v-if="run.error_message" class="agent-error inline-error" role="alert">{{ run.error_message }}</p>
    <details v-if="counters.length" class="agent-response-diagnostics"><summary>响应限制诊断</summary><dl><template v-for="item in counters" :key="item.key"><dt>{{ item.label }}</dt><dd>{{ item.value.toLocaleString() }}</dd></template></dl></details>
    <p v-if="run.retry_blocked_reason" class="agent-recovery-explanation">{{ run.retry_blocked_reason }}</p>
    <NButton v-if="run.can_retry !== false" size="small" :disabled="disabled" @click="emit('retry')">{{ retryLabel || '继续未完成步骤' }}</NButton>
    <NButton v-else-if="run.restart_required" size="small" :disabled="disabled || restartDisabled" @click="confirmOpen = true">按当前配置新建执行</NButton>
    <NModal v-model:show="confirmOpen" :mask-closable="!disabled">
      <div class="agent-restart-dialog" role="dialog" aria-modal="true" aria-labelledby="agent-restart-title">
        <h2 id="agent-restart-title">按当前配置新建执行</h2>
        <p>将使用当前模型，沿用原任务要求和已保存资料重新生成。原任务与已有结果保留，输入框中未发送的内容保持不变。</p>
        <p>本次模型：<strong>{{ modelName || '尚未选择可用模型' }}</strong></p>
        <div v-if="requestText" class="agent-restart-request"><span>原任务要求</span><p>{{ requestText }}</p></div>
        <p v-else>请先加载原始请求，或在输入框发起新的写作任务。</p>
        <footer><NButton :disabled="disabled" @click="confirmOpen = false">取消</NButton><NButton type="primary" :disabled="disabled || restartDisabled" @click="restart">确认新建执行</NButton></footer>
      </div>
    </NModal>
  </div>
</template>
<style>
.agent-recovery-actions{margin:12px 0 16px;min-width:0}.agent-recovery-explanation{color:var(--text-muted);font-size:12px;line-height:1.8;margin:8px 0}
.agent-response-diagnostics{font-size:12px;color:var(--text-secondary);margin:10px 0}.agent-response-diagnostics>summary{cursor:pointer;color:var(--text-muted)}.agent-response-diagnostics dl{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:6px 16px;max-width:440px;padding:12px;background:var(--surface-sunken);border:1px solid var(--border-soft);border-radius:8px}.agent-response-diagnostics dt,.agent-response-diagnostics dd{margin:0;font-variant-numeric:tabular-nums}
.agent-restart-dialog{box-sizing:border-box;width:520px;max-width:calc(100vw - 28px);max-height:calc(100dvh - 40px);overflow:auto;padding:22px;border:1px solid var(--border);border-radius:14px;background:var(--surface);color:var(--text-secondary);box-shadow:0 16px 60px #173b6426}.agent-restart-dialog h2{margin:0 0 12px;font-size:17px;color:var(--text-primary)}.agent-restart-dialog p{font-size:13px;line-height:1.8;overflow-wrap:anywhere}.agent-restart-dialog footer{display:flex;justify-content:flex-end;gap:10px;margin-top:20px}.agent-restart-request{padding:12px;border-radius:8px;background:var(--surface-sunken);font-size:12px}.agent-restart-request>p{max-height:180px;overflow:auto;margin:8px 0 0;white-space:pre-wrap}
</style>

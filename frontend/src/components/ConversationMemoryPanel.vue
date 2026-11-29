<!-- 在当前会话中展示记忆使用情况，并提供调整和重置会话记忆的操作。 -->
<script setup lang="ts">
import { ref } from 'vue'
import { Brain } from 'lucide-vue-next'
import { NButton, NPopover, NSpin, NSwitch, useDialog, useMessage } from 'naive-ui'
import { api } from '../api/client'
import { useAuth } from '../stores/auth'
const props = defineProps<{ conversationId: string; busy: boolean }>()
const auth = useAuth(), toast = useMessage(), dialog = useDialog(), loading = ref(false)
const opened = ref(false)
const data = ref<{ status: string; version: number; summary_text: string; long_term_enabled: boolean; reset_at: string | null } | null>(null)
/** 按当前会话读取摘要及开关，保留加载失败状态供重试。 */
async function load(show: boolean) {
  if (!show) return
  loading.value = true
  try { data.value = await api(`/conversations/${props.conversationId}/memory`) }
  catch (e) { toast.error((e as Error).message) }
  finally { loading.value = false }
}
/** 保存本会话长期记忆开关，只有服务端成功后采用返回的新状态。 */
async function change(value: boolean) {
  try { await api(`/conversations/${props.conversationId}/memory`, { method: 'PATCH', body: JSON.stringify({ long_term_enabled: value }) }); if (data.value) data.value.long_term_enabled = value }
  catch (e) { toast.error((e as Error).message) }
}
/** 打开上下文重置确认，说明历史仍保留但不再进入后续模型上下文。 */
function reset() {
  dialog.warning({ title: '清空当前上下文？', content: '下一条问题起不再带入此前消息和摘要。聊天记录仍保留，个人长期记忆开关单独控制。', positiveText: '清空上下文', negativeText: '取消', onPositiveClick: /** 用户确认后更新会话重置边界并重新读取摘要状态。 */ async () => {
    try { await api(`/conversations/${props.conversationId}/memory/reset`, { method: 'POST' }); await load(true); toast.success('当前上下文已清空') }
    catch (e) { toast.error((e as Error).message); return false }
  } })
}
/** 为本会话请求后台摘要刷新，界面等待真实任务状态而不伪造已更新内容。 */
async function refresh() {
  try { await api(`/conversations/${props.conversationId}/memory/refresh`, { method: 'POST' }); toast.success('摘要更新任务已提交'); await load(true) }
  catch (e) { toast.error((e as Error).message) }
}
</script>
<template><NPopover v-model:show="opened" trigger="click" placement="bottom-end" :width="300" :show-arrow="false" @update:show="load"><template #trigger><button type="button" class="icon-button" aria-label="会话记忆" title="会话记忆" aria-haspopup="dialog" :aria-expanded="opened" @keydown.esc.stop="opened = false"><Brain :size="17" /></button></template><div class="conversation-memory-panel" role="dialog" aria-label="会话记忆设置" @keydown.esc.stop="opened = false"><strong>会话记忆</strong><NSpin :show="loading"><template v-if="data"><p>{{ data.summary_text ? `已保存会话摘要 · 版本 ${data.version}` : data.status === 'pending' ? '较早内容摘要更新中' : data.status === 'failed' ? '摘要暂未生成，继续使用近期原文' : '保留近期完整问答' }}</p><details v-if="data.summary_text"><summary>查看摘要</summary><p>{{ data.summary_text }}</p></details><label v-if="auth.can('memory:use')"><span>允许使用个人长期记忆</span><NSwitch :value="data.long_term_enabled" :disabled="busy" aria-label="本会话使用长期记忆" @update:value="change" /></label><small v-if="auth.can('memory:use')">还需在个人记忆管理中开启总开关。</small><NButton :disabled="busy" block text size="small" @click="refresh">更新较早内容摘要</NButton><NButton :disabled="busy" block secondary size="small" @click="reset">清空当前上下文</NButton><RouterLink v-if="auth.can('memory:manage_self')" to="/memory">管理个人记忆</RouterLink></template></NSpin></div></NPopover></template>

<!-- 加载系统健康状态，显示各项服务依赖是否可用，供管理员排查异常。 -->
<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { NButton, NSpin, NTag } from 'naive-ui'
import { Database, Layers, HardDrive, Network, RefreshCw, CheckCircle2, CircleDashed } from 'lucide-vue-next'
import { api } from '../api/client'
const data = ref<{ dependencies: Record<string, string>; version: string; features?: Record<string, boolean>; queues?: Record<string, {queued: number; running: number; oldest_queued_seconds: number | null}>; capability_health?: Record<string, string>; request_metrics?: {queued: number; capacity: number; dropped: number; failed: number}; worker_heartbeats?: Record<string, boolean> } | null>(null), loading = ref(false), error = ref('')
const dependencies = [
  { key: 'postgresql', name: 'PostgreSQL', role: '业务数据与权限事实', icon: Database },
  { key: 'redis', name: 'Redis', role: '权限缓存、限流与运行协调', icon: Layers },
  { key: 'minio', name: 'MinIO', role: '项目文件私有存储', icon: HardDrive },
  { key: 'milvus', name: 'Milvus', role: '知识库与个人记忆检索索引', icon: Network },
]
/** healthy: 只有全部依赖都明确健康时报告整体健康，空载状态不当成成功。 */
const healthy = computed(() => dependencies.every(dep => data.value?.dependencies[dep.key] === 'healthy'))
/** 读取基础设施实时检查结果，失败时展示错误而非维持虚假全绿状态。 */
async function load() {
  if (loading.value) return
  loading.value = true
  error.value = ''
  data.value = null
  try {
    data.value = await api('/system/health')
  } catch (e) {
    error.value = `本次检查失败，当前状态未知。${(e as Error).message}`
  } finally {
    loading.value = false
  }
}
onMounted(load)
</script>
<template><section class="content-page"><div class="page-heading"><div><h2>系统状态</h2><p>检查基础服务连接与当前版本的能力范围。</p></div><NButton :loading="loading" @click="load"><template #icon><RefreshCw :size="16" /></template>重新检查</NButton></div><p v-if="error" class="inline-error" role="alert">{{ error }}</p><NSpin :show="loading"><template v-if="data"><div class="system-banner" :class="{ degraded: !healthy }"><CheckCircle2 :size="24" /><div><strong>{{ healthy ? '基础服务连接正常' : '部分依赖暂时不可用' }}</strong><p>{{ healthy ? '基础存储可连接；模型和后台处理状态请分别检查。' : '检查下方服务状态；向量服务故障不会阻断登录和个人会话。' }}</p></div><span>v{{ data.version }}</span></div><div class="dependency-grid"><article v-for="dep in dependencies" :key="dep.key"><component :is="dep.icon" :size="26" /><NTag size="small" :bordered="false" :type="data.dependencies[dep.key] === 'healthy' ? 'success' : 'error'">{{ data.dependencies[dep.key] === 'healthy' ? '连接正常' : '不可用' }}</NTag><h2>{{ dep.name }}</h2><p>{{ dep.role }}</p></article></div><section v-if="data.worker_heartbeats" class="data-panel capability-panel"><h2>后台处理服务</h2><div v-for="(name, key) in { 'memory-worker': '记忆处理', 'agent-worker': '专家与规划任务', 'rag-worker': '知识库入库', 'evaluation-worker': '专家评测' }" :key="key" class="capability-row"><component :is="data.worker_heartbeats[key] ? CheckCircle2 : CircleDashed" :size="20" :class="{ ready: data.worker_heartbeats[key] }" /><div><strong>{{ name }}</strong><p>{{ data.worker_heartbeats[key] ? '健康心跳正常' : '未收到健康心跳，任务可能等待处理' }}</p></div><NTag :type="data.worker_heartbeats[key] ? 'success' : 'warning'" size="small" :bordered="false">{{ data.worker_heartbeats[key] ? '在线' : '离线' }}</NTag></div></section><section v-if="data.queues" class="data-panel capability-panel"><h2>任务队列</h2><p>仅统计当前账号可见的任务，等待人工确认的任务不计入消费者排队数量。</p><div v-for="(name, key) in { manuscript: '文稿与学术写作', plan: '规划执行', knowledge: '知识库入库', memory: '记忆处理', evaluation: '专家评测' }" :key="key" class="capability-row"><div><strong>{{ name }}</strong><p>等待 {{ data.queues[key]?.queued || 0 }} 项，执行 {{ data.queues[key]?.running || 0 }} 项<span v-if="data.queues[key]?.oldest_queued_seconds != null">；最早等待 {{ data.queues[key]?.oldest_queued_seconds }} 秒</span></p></div></div></section><section v-if="data.capability_health" class="data-panel capability-panel"><h2>业务能力状态</h2><div v-for="(name, key) in {chat: '普通问答', retrieval: '知识检索', indexing: '知识库入库', agent: '专家与规划', evaluation: '专家评测'}" :key="key" class="capability-row"><strong>{{ name }}</strong><span>{{ ({ready: '基础依赖就绪', degraded: '降级运行', unavailable: '暂不可用', not_configured: '未配置模型', not_probed: '已配置，模型调用待验证'} as Record<string, string>)[data.capability_health[key] || ''] || '未知' }}</span></div></section><section v-if="data.request_metrics" class="data-panel capability-panel"><h2>请求指标写入</h2><p>待写入 {{ data.request_metrics.queued }} / {{ data.request_metrics.capacity }}；已丢弃 {{ data.request_metrics.dropped }}，写入失败 {{ data.request_metrics.failed }}。重要操作审计单独保存。</p></section><section class="data-panel capability-panel"><h2>模块建设进度</h2><div v-for="item in [{name: '身份、权限与审计', ready: true, text: '账号、组织角色、数据隔离与日志已可用'}, {name: '会话与文件管理', ready: true, text: '会话保存、私有文件上传与下载已可用'}, {name: '模型与流式输出', ready: !!data.features?.model, text: '已接入模型库、真实SSE、取消与运行持久化'}, {name: 'RAG 知识检索', ready: !!data.features?.rag, text: '已接入解析/OCR、混合检索、重排、版本与实际引用'}, {name: 'Agent 任务执行', ready: !!data.features?.agent, text: '已接入文稿、自规划、持久步骤、停止与重试'}]" :key="item.name" class="capability-row"><component :is="item.ready ? CheckCircle2 : CircleDashed" :size="20" :class="{ ready: item.ready }" /><div><strong>{{ item.name }}</strong><p>{{ item.text }}</p></div><span>{{ item.ready ? '已实现' : '未接入' }}</span></div></section></template></NSpin></section></template>

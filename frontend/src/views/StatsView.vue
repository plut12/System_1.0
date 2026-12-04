<!-- 加载并展示系统使用统计，以汇总指标和请求数据呈现工作台使用情况。 -->
<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import NumberFlow from '@number-flow/vue'
import { NButton, NSpin } from 'naive-ui'
import { Users, MessageSquare, Files, HardDrive, RefreshCw, Activity } from 'lucide-vue-next'
import { api, formatBytes, formatTime } from '../api/client'
interface Stats { users: number; conversations: number; files: number; storage_bytes: number; requests_7d: number; error_rate: number; avg_latency_ms: number; trend: { day: string; requests: number }[]; as_of: string }
const data = ref<Stats | null>(null), loading = ref(false), error = ref('')
const numberFormat = { useGrouping: false, maximumFractionDigits: 20 }
const numberTiming = { duration: 320, easing: 'ease-out' }
let latestRequest = 0
/** maxRequests: 计算趋势图缩放上界并保留非零最小值，避免空数据除零。 */
const maxRequests = computed(() => Math.max(1, ...data.value?.trend.map(/** 提取实际请求量作为趋势图输入，缺失数据在外层处理。 */ d => d.requests) || [0]))
/** metrics: 把真实组织统计映射为指标卡，不在加载前显示虚构数量。 */
const metrics = computed(() => data.value ? [
  { label: '启用成员', value: data.value.users, unit: '人', icon: Users },
  { label: '有效会话', value: data.value.conversations, unit: '次', icon: MessageSquare },
  { label: '可用文件', value: data.value.files, unit: '份', icon: Files },
  { label: '文件逻辑用量', value: formatBytes(data.value.storage_bytes), unit: '', icon: HardDrive },
] : [])
/** 读取组织级统计汇总，保留加载和错误状态，不将旧数据当成刚获取结果。 */
async function load() {
  const request = ++latestRequest
  loading.value = true
  error.value = ''
  try {
    const snapshot = await api<Stats>('/stats/overview')
    if (request === latestRequest) data.value = snapshot
  } catch (e) {
    if (request === latestRequest) error.value = (e as Error).message
  } finally {
    if (request === latestRequest) loading.value = false
  }
}
onMounted(load)
</script>
<template>
  <section class="content-page">
    <div class="page-heading">
      <div><h2>使用统计</h2><p>了解团队使用情况，所有指标来自实际记录。</p></div>
      <NButton :loading="loading" :aria-busy="loading" @click="load">
        <template #icon><RefreshCw :size="16" /></template>更新数据
      </NButton>
    </div>
    <p v-if="error" class="inline-error" role="alert">{{ error }} <NButton text @click="load">重试</NButton></p>
    <NSpin :show="loading">
      <template v-if="data">
        <div class="stats-metrics">
          <article v-for="metric in metrics" :key="metric.label">
            <div><span>{{ metric.label }}</span><component :is="metric.icon" :size="19" /></div>
            <strong>{{ metric.value }}<small>{{ metric.unit }}</small></strong>
          </article>
        </div>
        <div class="stats-columns">
          <section class="data-panel chart-panel">
            <div class="panel-toolbar">
              <div><strong>接口请求趋势</strong><p>最近 7 个自然日 · 上海时区</p></div>
              <span class="outline-tag">{{ data.requests_7d }} 次请求</span>
            </div>
            <div class="bar-chart" role="img" aria-label="最近七天接口请求量柱状图">
              <div v-for="day in data.trend" :key="day.day" class="bar-column">
                <span class="bar-value">{{ day.requests }}</span>
                <div class="bar-track">
                  <div class="chart-bar" :style="{ height: `${day.requests / maxRequests * 100}%`, minHeight: day.requests ? '4px' : '0px' }"
                    :title="`${day.day}：${day.requests} 次请求`" />
                </div>
                <span class="bar-label">{{ day.day.slice(5).replace('-', '/') }}</span>
              </div>
            </div>
          </section>
          <section class="data-panel request-summary">
            <span class="summary-icon"><Activity :size="24" /></span><h2>接口运行概况</h2>
            <dl>
              <div v-for="item in [
                { label: '近七日请求', value: data.requests_7d, unit: '次' },
                { label: '平均响应耗时', value: data.avg_latency_ms, unit: 'ms' },
                { label: '服务端错误率', value: data.error_rate, unit: '%' },
              ]" :key="item.label">
                <dt>{{ item.label }}</dt>
                <dd>
                  <span class="sr-only">{{ item.value }}{{ item.unit }}</span>
                  <NumberFlow aria-hidden="true" :value="item.value" locales="zh-CN" :format="numberFormat"
                    :transform-timing="numberTiming" :spin-timing="numberTiming" /><small aria-hidden="true">{{ item.unit }}</small>
                </dd>
              </div>
            </dl>
            <p>错误率仅计算 HTTP 5xx。<br />不包含尚未接入的模型与 Token 指标。</p>
          </section>
        </div>
        <p class="page-footnote">数据更新于 {{ formatTime(data.as_of) }}。文件用量为可用文件的逻辑大小，统计按当前组织汇总。</p>
      </template>
    </NSpin>
  </section>
</template>

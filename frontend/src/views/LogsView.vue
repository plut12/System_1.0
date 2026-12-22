<!-- 按类别分页展示审计、登录与请求日志，支持查看详情和复制请求编号。 -->
<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import { NButton, NPagination, NSpin, NTag, NModal, useMessage } from 'naive-ui'
import { RefreshCw, ScrollText, Copy } from 'lucide-vue-next'
import { api, formatTime, type Page } from '../api/client'
type Kind = 'audit' | 'login' | 'request'
const kind = ref<Kind>('audit'), rows = ref<any[]>([]), total = ref<number | null>(null), page = ref(1), loading = ref(false), error = ref('')
const detail = ref<any>(null), detailOpen = ref(false), toast = useMessage()
const tabs: { value: Kind; label: string }[] = [{ value: 'audit', label: '操作审计' }, { value: 'login', label: '登录记录' }, { value: 'request', label: '接口请求' }]
const actions: Record<string, string> = {
  'prompt.enhance': '增强提示词',
  'integration.model_reapproved': '重新核准连接器模型',
  'task.create': '创建规划任务', 'task.respond': '补充或确认任务', 'task.cancel': '停止规划任务', 'task.retry': '重试规划任务',
  'conversation.create': '新建会话', 'conversation.rename': '重命名会话', 'conversation.archive': '归档会话',
  'message.save': '保存输入', 'file.upload': '上传文件', 'file.download': '下载文件', 'file.delete': '删除文件',
  'user.create': '创建成员', 'user.update': '修改成员', 'role.create': '创建角色', 'role.update': '修改权限',
  'account.password_change': '修改密码', 'model_config.create': '添加模型配置', 'model_config.update': '修改模型配置',
  'model_config.delete': '删除模型配置', 'model_config.default': '设置默认模型', 'model_config.test': '测试模型调用',
}
let epoch = 0
/** 按类型、搜索和分页条件读取授权日志，切换查询时防止旧结果覆盖新列表。 */
async function load() {
  const current = ++epoch
  loading.value = true; error.value = ''
  rows.value = []
  total.value = null
  try { const data = await api<Page<any>>(`/logs/${kind.value}?page=${page.value}`); if (current === epoch) { rows.value = data.items; total.value = data.total } }
  catch (e) { if (current === epoch) error.value = (e as Error).message } finally { if (current === epoch) loading.value = false }
}
watch(kind, () => {
  page.value = 1
  detailOpen.value = false
  detail.value = null
  void load()
})
/** 复制安全日志字段供排查，剪贴板不可用时提示用户手动复制。 */
async function copy(value: string) { try { await navigator.clipboard.writeText(value); toast.success('请求编号已复制') } catch { toast.warning('浏览器不支持复制，请从详情中选取编号') } }
/** 展示当前选中的日志详情，不额外请求或拼接私有业务正文。 */
function showDetail(row: any) { detail.value = row; detailOpen.value = true }
onMounted(load)
</script>
<template><section class="content-page"><div class="page-heading"><div><h2>日志中心</h2><p>追踪关键操作，定位问题发生的位置。</p></div><NButton @click="load"><template #icon><RefreshCw :size="16" /></template>刷新日志</NButton></div><div class="segmented-tabs" role="tablist" aria-label="日志分类"><button v-for="tab in tabs" :key="tab.value" role="tab" :aria-selected="kind === tab.value" :class="{ selected: kind === tab.value }" @click="kind = tab.value">{{ tab.label }}</button></div><p v-if="error" class="inline-error" role="alert">{{ error }} <NButton text @click="load">重试</NButton></p><NSpin :show="loading"><div class="data-panel"><div class="table-scroll"><table><thead><tr><th>时间（上海）</th><template v-if="kind === 'audit'"><th>操作者</th><th>操作</th><th>资源类型</th><th>请求编号</th></template><template v-else-if="kind === 'login'"><th>账号</th><th>来源 IP</th><th>结果</th><th>说明</th></template><template v-else><th>操作者</th><th>接口</th><th>状态码</th><th>耗时</th></template><th>详情</th></tr></thead><tbody><tr v-for="row in rows" :key="row.id"><td class="nowrap">{{ formatTime(row.created_at) }}</td><template v-if="kind === 'audit'"><td>{{ row.actor }}</td><td>{{ actions[row.action] || row.action }}</td><td>{{ row.resource_type }}</td><td><button class="request-id" title="复制请求编号" @click="copy(row.request_id)">{{ row.request_id.slice(0, 8) }}<Copy :size="12" /></button></td></template><template v-else-if="kind === 'login'"><td>{{ row.username }}</td><td>{{ row.ip }}</td><td><NTag size="small" :bordered="false" :type="row.success ? 'success' : 'warning'">{{ row.success ? '成功' : '失败' }}</NTag></td><td>{{ row.reason === 'success' ? '正常登录' : row.reason === 'rate_limited' ? '触发登录限流' : '账号或凭据不匹配' }}</td></template><template v-else><td>{{ row.actor }}</td><td class="api-route"><span>{{ row.method }}</span> {{ row.route }}</td><td><NTag size="small" :bordered="false" :type="row.status_code < 400 ? 'success' : row.status_code < 500 ? 'warning' : 'error'">{{ row.status_code }}</NTag></td><td>{{ row.duration_ms }} ms</td></template><td><NButton text type="primary" @click="showDetail(row)">查看</NButton></td></tr></tbody></table></div><div v-if="total === 0" class="empty-state"><ScrollText :size="34" /><h3>还没有相关记录</h3><p>实际操作发生后，记录会显示在这里。</p></div><div v-if="total !== null" class="table-footer"><span>共 {{ total }} 条记录</span><NPagination v-model:page="page" :item-count="total" :page-size="20" @update:page="load" /></div></div></NSpin><p class="page-footnote">日志不记录密码、登录凭据或文件正文。记录时间以 Asia/Shanghai 显示。</p><NModal v-model:show="detailOpen" preset="card" title="日志详情" class="form-modal" :style="{ width: '680px' }"><pre class="log-detail">{{ JSON.stringify(detail, null, 2) }}</pre></NModal></section></template>

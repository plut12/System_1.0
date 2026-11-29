<!-- 按日期分组显示个人会话历史，支持分页、搜索入口和侧栏活动提示。 -->
<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { useMessage } from 'naive-ui'
import { useConversations, type Conversation } from '../stores/conversations'
import { formatTime } from '../api/client'
import { useConversationActivity } from '../stores/conversationActivity'
import ConversationActivityIcon from './ConversationActivityIcon.vue'
import ConversationSearch from './ConversationSearch.vue'
import { Search } from 'lucide-vue-next'

const emit = defineEmits<{ navigate: [] }>()
const chats = useConversations(), route = useRoute(), toast = useMessage(), now = ref(Date.now())
const activity = useConversationActivity()
const searchOpen = ref(false)
const formatter = new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' })
/** 按上海时区提取年月日，历史分组不受本地浏览器时区影响。 */
function dateParts(value: string | number) {
  return Object.fromEntries(formatter.formatToParts(new Date(value)).map(/** 以日期部件类型建立键值对，避免依赖区域化字符串的固定字符位置。 */ part => [part.type, part.value]))
}
/** 把日历日期转换为比较日序，支持跨月和跨年的自然日分组。 */
function ordinal(parts: Record<string, string>) { return Date.UTC(+parts.year, +parts.month - 1, +parts.day) / 86400000 }
/** 格式化历史项的简短更新时间，完整时间仍可通过提示查看。 */
function shortDate(value: string) { const p = dateParts(value); return `${p.month}-${p.day} ${p.hour}:${p.minute}` }
/** groups: 按上海自然日把个人会话划分为今天、昨天、近期及更早月份。 */
const groups = computed(() => {
  const result = new Map<string, Conversation[]>(), today = ordinal(dateParts(now.value))
  for (const item of chats.items) {
    const p = dateParts(item.updated_at), days = today - ordinal(p)
    const label = days <= 0 ? '今天' : days === 1 ? '昨天' : days < 7 ? '近 7 天' : days < 30 ? '近 30 天' : `${p.year} 年 ${Number(p.month)} 月`
    const group = result.get(label) || []; group.push(item); result.set(label, group)
  }
  return [...result].map(/** 把日期分组 Map 转为有序渲染数据，保留组内会话顺序。 */ ([label, items]) => ({ label, items }))
})
let timer: ReturnType<typeof setInterval>
onMounted(/** 挂载时恢复当前模块数据并启动状态或日期轮询，卸载路径负责清理计时器。 */ () => { timer = setInterval(/** 周期更新显示用日期或等待时长，不把计时器经过时间当作模型实际生成进度。 */ () => { now.value = Date.now() }, 60000) })
onUnmounted(/** 组件卸载时取消所属观察、订阅或计时资源，并阻止旧异步响应继续写入页面。 */ () => clearInterval(timer))
/** 请求下一页个人会话，避免加载中重复提交分页。 */
async function more() { try { await chats.loadMore() } catch (e) { toast.error((e as Error).message) } }
</script>
<template>
  <button type="button" class="history-search-trigger" @click="searchOpen = true"><Search :size="15" />搜索会话与归档</button>
  <ConversationSearch v-model:show="searchOpen" @navigate="emit('navigate')" />
  <div class="conversation-history" aria-label="历史会话">
    <p v-if="!chats.items.length && !chats.loading" class="history-empty">从一次新的会话开始</p>
    <p v-if="activity.error" class="history-activity-notice" role="status">任务状态暂未同步 <button type="button" @click="activity.refresh">重试</button></p>
    <p v-else-if="activity.storageError" class="history-activity-notice" role="status">已读提示仅在本次浏览中保留</p>
    <section v-for="group in groups" :key="group.label" class="history-date-group" :aria-label="group.label"><h3>{{ group.label }}</h3><RouterLink v-for="item in group.items" :key="item.id" :to="`/chat/${item.id}`" class="history-item dated-history-item" :class="{ selected: route.params.id === item.id }" :aria-label="`${item.title}${activity.indicators[item.id] ? `，${activity.indicators[item.id]!.label}` : ''}`" :title="`${item.title}\n更新于 ${formatTime(item.updated_at)}${activity.indicators[item.id] ? `\n${activity.indicators[item.id]!.label}` : ''}`" @click="emit('navigate')"><span class="history-title-line"><span class="history-conversation-title">{{ item.title }}</span><ConversationActivityIcon :indicator="activity.indicators[item.id]" /></span><time :datetime="item.updated_at">{{ shortDate(item.updated_at) }}</time></RouterLink></section>
    <button v-if="chats.hasMore" type="button" class="history-load-more" :disabled="chats.loading" @click="more">{{ chats.loading ? '加载中…' : '加载更多会话' }}</button>
  </div>
</template>
<style>
.history-search-trigger{display:flex;align-items:center;gap:8px;width:calc(100% - 12px);min-height:38px;margin:0 6px 10px;padding:8px;border:1px solid var(--border-soft);border-radius:8px;background:var(--surface);color:var(--text-muted);font-size:12px;text-align:left}
.history-search-trigger:hover{border-color:var(--border-accent);color:var(--accent)}
.conversation-history .dated-history-item>.history-title-line{display:flex;align-items:center;gap:7px;min-width:0;overflow:visible}
.history-conversation-title{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.history-activity-notice{padding:4px 12px;color:var(--text-muted);font-size:11px;white-space:normal;line-height:1.7}
.history-activity-notice>button{border:0;background:transparent;color:var(--accent);cursor:pointer;font:inherit;padding:2px 4px}
</style>

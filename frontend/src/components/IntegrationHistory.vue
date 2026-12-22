<script setup lang="ts">
import { ref } from 'vue'
import { NButton, NModal } from 'naive-ui'
import { formatTime } from '../api/client'
import { listWrites, writeStatus, type WriteOperation } from '../api/integrationWrites'

const show = ref(false), busy = ref(false), error = ref(false)
const items = ref<WriteOperation[]>([])
function actionLabel(op: WriteOperation) {
  if (op.service === 'feishu' && op.action === 'send_self') return '飞书 · 给自己发送消息'
  if (op.service === 'feishu' && op.action === 'append_record') return '飞书 · 多维表格新增一行'
  return op.service + ' · ' + op.action
}
let sequence = 0
async function refresh() {
  const request = ++sequence
  show.value = true
  busy.value = true
  error.value = false
  try {
    const data = await listWrites()
    if (request === sequence) items.value = data.items
  } catch {
    if (request === sequence) error.value = true
  } finally {
    if (request === sequence) busy.value = false
  }
}
function close() {
  sequence++
  show.value = false
  items.value = []
}
</script>

<template>
  <NButton text size="small" @click="refresh">操作记录</NButton>
  <NModal :show="show" preset="card" title="我的操作记录" style="width:min(560px,94vw)" @update:show="v => !v && close()">
    <p class="history-hint">只显示本人在外部服务的预览和操作。结果未确认时请核对回执，避免重复提交。</p>
    <div v-if="error" role="alert">无法查询操作记录，请稍后再试。</div>
    <p v-else-if="!busy && !items.length">暂无操作记录。</p>
    <ul v-else class="write-history">
      <li v-for="item in items" :key="item.id">
        <strong>{{ actionLabel(item) }}</strong>
        <span>{{ writeStatus[item.status] }}</span>
        <small>{{ formatTime(item.created_at) }}</small>
        <small v-if="item.receipt">回执　{{ item.receipt }}</small>
      </li>
    </ul>
    <template #footer><NButton :loading="busy" @click="refresh">刷新记录</NButton></template>
  </NModal>
</template>

<style scoped>
.history-hint, .write-history small { color:var(--text-muted) }
.write-history { list-style:none; padding:0; margin:0; max-height:54vh; overflow:auto }
.write-history li { display:flex; flex-wrap:wrap; justify-content:space-between; gap:6px; padding:10px 0; border-bottom:1px solid var(--border-soft); overflow-wrap:anywhere }
.write-history small { width:100% }
</style>

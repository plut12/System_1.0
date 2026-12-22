<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { finishIntegrationCallback } from '../lib/integrationCallback'
import { useAuth } from '../stores/auth'

const auth = useAuth()
const message = ref('正在核对授权结果…')

onMounted(async () => {
  const result = await finishIntegrationCallback(!!auth.user).catch(() => null)
  const ok = !!result?.id
  message.value = ok ? '连接完成，可以关闭此窗口并回到原任务。' : '连接未完成，请返回原任务重新发起授权。'
  window.opener?.postMessage({
    type: 'haigong:integration-result', ok, id: result?.id, operationId: result?.operation_id,
  }, window.location.origin)
})
</script>

<template>
  <main class="callback">
    <h1>连接授权</h1>
    <p role="status">{{ message }}</p>
  </main>
</template>

<style scoped>
.callback { padding:14vh 24px; color:var(--text-secondary); text-align:center; }
.callback h1 { font-size:22px; color:var(--text-primary); }
</style>

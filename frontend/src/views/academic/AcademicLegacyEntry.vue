<!-- 将旧版学术项目地址解析为对应的写作会话，并兼容从旧入口创建专家会话。 -->
<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { NButton } from 'naive-ui'
import { api } from '../../api/client'
import { useConversations, type Conversation } from '../../stores/conversations'
const route = useRoute(), router = useRouter(), chats = useConversations(), error = ref('')
// 将旧项目链接解析为绑定会话，再进入对应写作页面。
onMounted(async () => {
  try {
    if (route.params.id) {
      const data = await api<{ conversation_id: string }>(`/academic/projects/${encodeURIComponent(String(route.params.id))}/conversation`)
      await router.replace(`/chat/${data.conversation_id}`)
    } else if (route.query.agent_key || route.query.task) {
      const key = String(route.query.agent_key || `academic-${route.query.task}`)
      const conversation = await api<Conversation>('/conversations', { method: 'POST', body: JSON.stringify({ title: '新会话', agent_key: key }) })
      await chats.load(); await router.replace(`/chat/${conversation.id}`)
    } else await router.replace('/')
  } catch (e) { error.value = (e as Error).message }
})
</script>
<template><p v-if="error" class="inline-error" role="alert">{{ error }} <NButton text @click="router.replace('/')">返回工作台</NButton></p><p v-else class="academic-chat-loading">正在恢复对应会话…</p></template>

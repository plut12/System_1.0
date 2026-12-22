<script setup lang="ts">
import { ref, watch } from 'vue'
import { agentIcon } from '../lib/agentIcons'
import { fetchExpertAvatar, type AgentDefinition } from '../api/agents'
import { currentAuthGeneration } from '../api/client'
import { useAuth } from '../stores/auth'

const props = defineProps<{ agent: AgentDefinition }>()
const picture = ref('')
const auth = useAuth()

watch(() => [props.agent.key, props.agent.release_id, props.agent.version, props.agent.presentation?.has_avatar,
  auth.user?.org.id, auth.user?.membership_id] as const,
  ([key, release, , available, org, member], _, cleanup) => {
    picture.value = ''
    if (!available || !org || !member) return
    const controller = new AbortController()
    const generation = currentAuthGeneration()
    let url = ''
    cleanup(() => {
      controller.abort()
      if (url) URL.revokeObjectURL(url)
    })
    void fetchExpertAvatar(key, release, controller.signal).then(blob => {
      if (controller.signal.aborted || generation !== currentAuthGeneration()) return
      url = URL.createObjectURL(blob)
      picture.value = url
    }).catch(() => { /* 头像读取失败时保留默认图标。 */ })
  }, { immediate: true })
</script>

<template>
  <span class="expert-avatar" aria-hidden="true">
    <img v-if="picture && (!agent.icon || agent.icon === 'file-pen')" :src="picture" alt="" decoding="async" @error="picture = ''" />
    <component v-else :is="agentIcon(agent.icon, agent.expert_type === 'team')" />
  </span>
</template>

<style scoped>
.expert-avatar {
  display: inline-grid;
  width: var(--expert-avatar-size, 46px);
  height: var(--expert-avatar-size, 46px);
  flex-shrink: 0;
  place-items: center;
  overflow: hidden;
  border-radius: var(--expert-avatar-radius, 12px);
  color: var(--accent);
  background: var(--accent-soft);
}
.expert-avatar img { width: 100%; height: 100%; object-fit: cover; }
.expert-avatar svg { width: 49%; height: 49%; }
</style>

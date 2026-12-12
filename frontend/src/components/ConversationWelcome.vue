<!-- 在空会话中显示欢迎页，按用户权限提供开始问答或选择专家的入口。 -->
<script setup lang="ts">
import { useTemplateRef } from 'vue'
import { gsap } from 'gsap'
import { Bot, MessageCircle, Waves } from 'lucide-vue-next'
import { useEntranceMotion } from '../composables/useEntranceMotion'
import type { EntryScene } from '../lib/conversationDrafts'
const props = defineProps<{ canChat: boolean; canUseAgents: boolean; scene: EntryScene; sceneDisabled?: boolean; animateEntrance?: boolean }>()
defineEmits<{ 'scene-change': [scene: EntryScene] }>()

const welcome = useTemplateRef<HTMLElement>('welcome')
useEntranceMotion(welcome, () => {
  if (!props.animateEntrance) return
  const intro = gsap.timeline({ defaults: { ease: 'power2.out' } })
  intro.from('.coordinate-arc', {
    rotation: -42, svgOrigin: '72 72', duration: 0.65, clearProps: 'transform',
  }, 0)
  intro.from('.welcome-waves path', {
    y: 2, opacity: 0, duration: 0.32, stagger: 0.05, clearProps: 'transform,opacity',
  }, 0)
  intro.from('h1, p', {
    y: 6, opacity: 0.6, duration: 0.36, stagger: 0.06, clearProps: 'transform,opacity',
  }, 0.06)
})
</script>

<template>
  <section ref="welcome" class="chat-welcome">
    <span class="chat-welcome-mark" aria-hidden="true">
      <svg class="welcome-coordinates" viewBox="0 0 144 144" fill="none">
        <circle cx="72" cy="72" r="62" />
        <circle cx="72" cy="72" r="49" />
        <path d="M72 5v12m0 110v12M5 72h12m110 0h12M24.6 24.6l7 7m80.8 80.8 7 7M24.6 119.4l7-7m80.8-80.8 7-7" />
        <path class="coordinate-arc" d="M72 10a62 62 0 0 1 62 62M10 72a62 62 0 0 0 62 62" />
      </svg>
      <Waves class="welcome-waves" :size="43" :stroke-width="1.5" />
    </span>
    <h1>今天，有什么工作要处理？</h1>
    <p>{{ scene === 'expert' ? '选择专家，描述你要处理的任务。' : canChat ? '从一个问题开始，让想法成为下一步行动。' : '从左侧导航，打开你需要的工作功能。' }}</p>
    <div v-if="canChat && canUseAgents" class="chat-welcome-modes" role="group" aria-label="选择任务场景">
      <button type="button" :aria-pressed="scene === 'chat'" :disabled="sceneDisabled" @click="$emit('scene-change', 'chat')"><MessageCircle :size="15" />问答</button>
      <button type="button" :aria-pressed="scene === 'expert'" :disabled="sceneDisabled" @click="$emit('scene-change', 'expert')"><Bot :size="15" />专家</button>
    </div>
  </section>
</template>

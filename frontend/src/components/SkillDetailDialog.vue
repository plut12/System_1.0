<script setup lang="ts">
import { NButton, NModal } from 'naive-ui'
import { X } from 'lucide-vue-next'
import SkillIcon from './SkillIcon.vue'
import type { ChatSkill } from '../api/conversation'

defineProps<{
  name: string; category?: string; stage?: string; suite?: boolean
  locked?: boolean; closeLabel?: string; skill?: ChatSkill
}>()
const open = defineModel<boolean>('open', { required: true })
</script>

<template>
  <NModal v-model:show="open" :mask-closable="!locked" :close-on-esc="!locked">
    <section class="skill-detail" role="dialog" aria-modal="true" :aria-label="name">
      <header class="skill-detail-heading">
        <SkillIcon :name="name" :category="category" :stage="stage" :suite="suite" :skill="skill" large />
        <h2>{{ name }}</h2>
        <NButton class="skill-detail-close" quaternary circle :aria-label="closeLabel || '关闭技能详情'"
          :disabled="locked" @click="open = false">
          <template #icon><X :size="19" /></template>
        </NButton>
        <div class="skill-detail-actions"><slot name="actions" /></div>
      </header>
      <div class="skill-detail-body"><slot /></div>
    </section>
  </NModal>
</template>

<style scoped>
:global(.n-modal-container:has(.skill-detail) .n-modal-mask) {
  background-color: rgb(21 37 57 / 34%);
  backdrop-filter: blur(4px);
}
.skill-detail {
  --gutter: clamp(16px, 4vw, 26px);
  display: flex;
  flex-direction: column;
  width: min(640px, calc(100vw - 24px));
  max-height: calc(100dvh - 24px);
  border-radius: 20px;
  border: 1px solid var(--border-soft);
  background: var(--surface);
  color: var(--text-primary);
  font-size: 14px;
  box-shadow: 0 20px 60px rgb(23 43 67 / 20%);
}
.skill-detail-heading {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr) auto;
  align-items: center;
  flex: none;
  gap: 8px 15px;
  padding: var(--gutter) var(--gutter) 18px;
  max-height: 55dvh;
  overflow-y: auto;
}
.skill-detail-heading .skill-icon { grid-row: 1 / 3; }
.skill-detail-heading h2 { margin: 0; font-size: clamp(18px, 3vw, 22px); line-height: 1.32; overflow-wrap: anywhere; }
.skill-detail-close { align-self: start; margin: -3px -5px 0 0; }
.skill-detail-actions { grid-column: 2 / -1; display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.skill-detail-body {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 16px;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding: 0 var(--gutter) var(--gutter);
  overflow-wrap: anywhere;
}
@media (max-width: 480px) {
  .skill-detail-heading { gap: 12px 10px; padding-bottom: 14px; }
  .skill-detail-heading .skill-icon { grid-row: 1; }
  .skill-detail-close { align-self: center; }
  .skill-detail-actions { grid-column: 1 / -1; }
}
</style>

<script setup lang="ts">
import { useId } from 'vue'
import type { ChatSkill } from '../api/conversation'
import SkillIcon from './SkillIcon.vue'
import { skillTeaser } from '../lib/skillPresentation'

defineProps<{
  name: string; subtitle: string; description: string; label: string
  category?: string; stage?: string; suite?: boolean; skill?: ChatSkill; note?: string
}>()
defineEmits<{ open: [] }>()
const id = useId()
</script>

<template>
  <article class="capability-tile capability-skills catalog-detail-tile skill-card">
    <button type="button" class="catalog-detail-card" aria-haspopup="dialog" :aria-label="label"
      :aria-describedby="`${id}-meta ${id}-description ${id}-footer`" @click="$emit('open')">
      <span class="catalog-detail-heading" :class="{ 'has-action': $slots.action }">
        <SkillIcon :name="name" :category="category" :stage="stage" :suite="suite" :skill="skill" />
        <span class="skill-heading-copy">
          <strong :title="name">{{ name }}</strong>
          <span class="skill-subtitle" :id="`${id}-meta`">
            <span :title="subtitle">{{ subtitle }}</span>
            <slot name="badges" />
          </span>
        </span>
      </span>
      <span v-if="note" class="catalog-recommendation">{{ note }}</span>
      <span :id="`${id}-description`" class="skill-card-description">{{ skillTeaser(name, description) || '暂无说明' }}</span>
      <span :id="`${id}-footer`" class="catalog-card-footer"><slot name="footer" /></span>
    </button>
    <div v-if="$slots.action" class="skill-quick-action"><slot name="action" /></div>
  </article>
</template>

<style scoped>
.skill-card { --inset: 18px; border-radius: 14px; }
.skill-card .catalog-detail-card { padding: var(--inset) var(--inset) 13px; }
.skill-card .catalog-detail-heading { min-height: 42px; align-items: center; gap: 11px; }
.has-action { padding-inline-end: 40px; }
.skill-heading-copy { flex: 1; min-width: 0; }
.skill-heading-copy strong, .skill-subtitle > span:first-child { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.skill-heading-copy strong { color: var(--text-primary); font-size: 15px; line-height: 1.45; font-weight: 650; }
.skill-subtitle {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px 7px;
  min-height: 20px;
  font-size: 12px;
  line-height: 1.5;
  color: var(--text-muted);
  margin-top: 3px;
}
.skill-card-description {
  display: -webkit-box;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
  overflow: hidden;
  overflow-wrap: anywhere;
  color: var(--text-secondary);
  margin: 13px 0 14px;
  font-size: 13px;
  line-height: 1.65;
}
.skill-subtitle :slotted(span) {
  color: var(--text-secondary);
  background: var(--surface-raised);
  border-radius: 5px;
  padding: 1px 5px;
  font-size: 12px;
  overflow-wrap: anywhere;
}
.skill-subtitle :slotted(.caution) { color: var(--warning); background: var(--warning-soft); }
.skill-subtitle :slotted(.available) { color: var(--success); background: var(--success-soft); }
.skill-card .catalog-card-footer {
  gap: 8px;
  padding-top: 11px;
  border-top: 1px solid var(--border-soft);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}
.catalog-card-footer :slotted(span) { gap: 5px; overflow-wrap: anywhere; }
.skill-quick-action { position: absolute; top: calc(var(--inset) + 4px); right: var(--inset); }
@media (max-width: 760px), (pointer: coarse) {
  .skill-quick-action { top: calc(var(--inset) - 1px); right: calc(var(--inset) - 3px); }
  .has-action { padding-inline-end: 48px; }
}
</style>

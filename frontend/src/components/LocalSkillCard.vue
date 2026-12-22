<script setup lang="ts">
import { computed } from 'vue'
import { Bookmark, Check, CirclePlay, Plus } from 'lucide-vue-next'
import type { MarketSkill } from '../api/skillMarket'
import { skillUnavailableReason } from '../api/turnCapabilities'
import { skillCount, skillVersion } from '../lib/skillPresentation'
import SkillCatalogCard from './SkillCatalogCard.vue'

const props = defineProps<{
  skill: MarketSkill; mine: boolean; saved: boolean; pending: boolean; canChat: boolean; canUseAgents: boolean; note?: string
}>()
defineEmits<{ open: []; add: [] }>()
const restriction = computed(() => skillUnavailableReason(props.skill, props.canUseAgents)
  || (!props.canChat ? '当前角色没有会话权限' : ''))
const subtitle = computed(() => {
  const { category, usage_modes: modes } = props.skill
  const use = restriction.value ? '暂不可在对话中使用'
    : modes?.includes('plan') ? (modes.includes('ask') ? '问答与规划' : '仅规划任务')
    : modes?.includes('ask') ? '仅问答' : '可在对话中使用'
  return [category, use].filter(Boolean).join(' · ')
})
</script>

<template>
  <SkillCatalogCard :skill="skill" :name="skill.name" :category="skill.category" :stage="skill.stage" :label="`查看${skill.name}技能`"
    :subtitle="subtitle" :description="skill.description" :note="note" @open="$emit('open')">
    <template v-if="saved" #badges>
      <span class="skill-saved available"><Check :size="14" aria-hidden="true" />已添加</span>
    </template>
    <template v-else-if="!mine" #action>
      <button type="button" class="catalog-summon-button" :aria-label="`添加 ${skill.name}`"
        title="添加到个人列表" :disabled="pending" @click="$emit('add')"><Plus :size="17" /></button>
    </template>
    <template #footer>
      <template v-if="mine">
        <span>{{ skillVersion(skill) }}</span>
        <span v-if="skill.auto_enabled">已允许自动使用</span>
      </template>
      <template v-else>
        <span :title="`组织累计受理 ${skillCount(skill.use_count, true)} 次`"><CirclePlay :size="14" aria-hidden="true" />{{ skillCount(skill.use_count) }} 次使用</span>
        <span :title="`组织累计添加 ${skillCount(skill.install_count, true)} 次`"><Bookmark :size="14" aria-hidden="true" />{{ skillCount(skill.install_count) }} 次添加</span>
      </template>
    </template>
  </SkillCatalogCard>
</template>

<style scoped>
.skill-saved { display: inline-flex; align-items: center; gap: 3px; }
.catalog-summon-button { width: 32px; min-height: 32px; border-radius: 9px; }
.catalog-summon-button:disabled { opacity: .55; cursor: wait; }
@media (max-width: 760px), (pointer: coarse) {
  .catalog-summon-button { width: 44px; min-height: 44px; }
}
</style>

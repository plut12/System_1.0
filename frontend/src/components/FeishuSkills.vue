<script setup lang="ts">
import { computed, ref } from 'vue'
import { ArrowUpRight, Search, WandSparkles } from 'lucide-vue-next'
import type { FeishuCliSkill } from '../api/integrations'

const props = defineProps<{ skills: FeishuCliSkill[]; disabled?: boolean }>()
const emit = defineEmits<{ select: [key: string] }>()
const query = ref('')
const results = computed(() => {
  const term = query.value.trim().toLowerCase()
  return props.skills.filter(skill => [skill.title, skill.key, skill.description].some(part => part.toLowerCase().includes(term)))
})
</script>

<template>
  <section class="feishu-skills" aria-label="飞书官方技能">
    <button v-if="skills.some(skill => skill.key === 'lark-shared')" class="auto" type="button"
      :disabled="disabled" @click="emit('select', 'lark-shared')">
      <WandSparkles :size="16" aria-hidden="true" />自动选择飞书技能
    </button>
    <div class="search">
      <Search :size="16" aria-hidden="true" />
      <input v-model="query" type="search" aria-label="搜索飞书技能" placeholder="搜索技能名称或用途" maxlength="80" />
      <small role="status">{{ results.length }} / {{ skills.length }}</small>
    </div>
    <div v-if="results.length" class="results">
      <button v-for="skill in results" :key="skill.key" type="button" :disabled="disabled"
        :aria-label="'选择' + skill.title" :title="skill.description" @click="emit('select', skill.key)">
        <strong>{{ skill.title }}</strong>
        <ArrowUpRight :size="15" aria-hidden="true" />
        <small>{{ skill.description }}</small>
      </button>
    </div>
    <p v-else>没有匹配的飞书技能，试试其他关键词。</p>
  </section>
</template>

<style scoped>
.feishu-skills { display:grid; grid-template-columns:minmax(0,1fr); gap:10px; color:var(--fg,var(--text-primary)) }
.auto { display:flex; align-items:center; justify-content:center; gap:8px; padding:9px; border-radius:11px; background:var(--row,var(--accent-soft)); color:var(--fg,var(--accent)); border:1px solid var(--border-accent); cursor:pointer; font:inherit; font-weight:500 }
.auto:hover { border-color:currentColor }
.auto:disabled { opacity:.6; cursor:default }
.search,.results button { border:1px solid var(--line,var(--border-soft)); border-radius:11px; gap:8px; padding:9px 12px }
.search { display:flex; align-items:center; color:var(--muted,var(--text-muted)) }
.search:focus-within,.results button:focus-visible { outline:2px solid var(--focus-ring); outline-offset:1px }
.search input { min-width:0; flex:1; color:var(--fg,var(--text-primary)); font:inherit; background:transparent; border:none; outline:none }
.results { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(200px,100%),1fr)); gap:8px; padding:3px; max-height:min(300px,35dvh); overflow:auto; overscroll-behavior:contain }
.results button { display:grid; grid-template-columns:minmax(0,1fr) 16px; align-content:start; align-items:center; gap:4px; text-align:left; font:inherit; color:inherit; background:var(--row,var(--surface-sunken)); cursor:pointer; overflow-wrap:anywhere }
.results button:disabled { opacity:.6; cursor:default }
.results button:enabled:hover { background:var(--hover,var(--surface-hover)); border-color:var(--border-accent) }
.results strong { font-weight:600; font-size:14px }
small,.results svg { font-size:12px; color:var(--muted,var(--text-muted)) }
.results small { grid-column:1/-1; line-height:1.55; display:-webkit-box; -webkit-line-clamp:2; -webkit-box-orient:vertical; overflow:hidden }
</style>

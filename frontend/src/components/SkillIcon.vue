<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { ChatSkill } from '../api/conversation'
import { fetchSkillIcon } from '../api/skills'
import { currentAuthGeneration } from '../api/client'
import { useAuth } from '../stores/auth'
import {
  Blocks, BookOpenText, ChartNoAxesCombined, CodeXml, FileCheck2, FilePenLine, Files, Image,
  Languages, Layers, ListTree, Package, Presentation, Search, Sheet, Workflow,
} from 'lucide-vue-next'

const props = defineProps<{ name: string; stage?: string; category?: string; suite?: boolean; large?: boolean; skill?: ChatSkill }>()
const picture = ref('')
const auth = useAuth()
// 仅从已授权的当前版本加载本地图标，组织、成员或版本变更时清理旧请求和对象 URL。
watch([() => props.skill?.id, () => props.skill?.release_id, () => props.skill?.has_icon,
  () => auth.user?.org.id, () => auth.user?.membership_id], ([id, release, available, org, member], _, cleanup) => {
  picture.value = ''
  if (!available || !id || !release || !org || !member) return
  const controller = new AbortController()
  const generation = currentAuthGeneration()
  let url = ''
  cleanup(() => {
    controller.abort()
    if (url) URL.revokeObjectURL(url)
  })
  void fetchSkillIcon(id, release, controller.signal).then(blob => {
    if (controller.signal.aborted || generation !== currentAuthGeneration() || blob.type !== 'image/png') return
    url = URL.createObjectURL(blob)
    picture.value = url
  }).catch(() => { /* 未授权、版本变化或图片损坏时继续显示分类图标。 */ })
}, { immediate: true })
const appearance = computed(() => {
  if (props.suite) return [Package, 'violet'] as const
  if (props.stage === 'planning') return [ListTree, 'blue'] as const
  if (props.stage === 'drafting') return [FilePenLine, 'green'] as const
  if (props.stage === 'reviewing') return [FileCheck2, 'amber'] as const
  // 先看名称，再用分类补充。市场不提供经过校验的图标地址。
  for (const text of [props.name, props.category || '']) {
    if (/提纲|大纲|outline/i.test(text)) return [ListTree, 'blue'] as const
    if (/演示|幻灯|ppt|slides/i.test(text)) return [Presentation, 'amber'] as const
    if (/搜索|检索|search/i.test(text)) return [Search, 'green'] as const
    if (/编程|代码|开发|软件|程序|code|coding|\bdev\b|developer/i.test(text)) return [CodeXml, 'blue'] as const
    if (/写作|起草|文案|writer|writing/i.test(text)) return [FilePenLine, 'green'] as const
    if (/审校|校对|审查|review/i.test(text)) return [FileCheck2, 'amber'] as const
    if (/绘图|图片|设计|图像|视觉|image|design/i.test(text)) return [Image, 'violet'] as const
    if (/数据|分析|统计|可视化|data|chart/i.test(text)) return [ChartNoAxesCombined, 'blue'] as const
    if (/翻译|translate/i.test(text)) return [Languages, 'amber'] as const
    if (/表格|excel|sheet/i.test(text)) return [Sheet, 'green'] as const
    if (/研究|学术|文献|论文|知识|培训|学习|research/i.test(text)) return [BookOpenText, 'violet'] as const
    if (/文档|文件|存证|pdf|word/i.test(text)) return [Files, 'blue'] as const
    if (/自动化|工作流|workflow/i.test(text)) return [Workflow, 'green'] as const
    if (/工具|tools/i.test(text)) return [Blocks, 'violet'] as const
  }
  return [Layers, 'blue'] as const
})
</script>

<template>
  <span class="skill-icon" :class="{ large }" :data-tone="appearance[1]" aria-hidden="true">
    <img v-if="picture" :src="picture" alt="" decoding="async" @error="picture = ''" />
    <component v-else :is="appearance[0]" :size="large ? 31 : 22" :stroke-width="1.8" />
  </span>
</template>

<style scoped>
.skill-icon {
  display: inline-grid;
  flex: none;
  place-items: center;
  width: 42px;
  height: 42px;
  border-radius: 12px;
  color: var(--accent);
  background: var(--accent-soft);
}
.skill-icon.large { width: 64px; height: 64px; border-radius: 16px; }
.skill-icon img { width: 100%; height: 100%; border-radius: inherit; object-fit: contain; }
.skill-icon[data-tone="green"] { color: var(--success); background: var(--success-soft); }
.skill-icon[data-tone="amber"] { color: var(--warning); background: var(--warning-soft); }
.skill-icon[data-tone="violet"] { color: var(--violet); background: var(--violet-soft); }
@media (max-width: 480px) {
  .skill-icon.large { width: 46px; height: 46px; border-radius: 12px; }
  .skill-icon.large svg { width: 24px; }
}
</style>

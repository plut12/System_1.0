<!-- 识别学术正文中的证据标记，将对应文本显示为可定位来源的引用入口。 -->
<script setup lang="ts">
import { computed } from 'vue'
const props = defineProps<{ text: string; numbers: Record<string, number> }>()
const emit = defineEmits<{ evidence: [id: string] }>()
// 按证据占位符切分正文，保留可点击证据与普通文字的顺序。
const parts = computed(() => {
  const result: { text: string; id?: string }[] = []
  const expression = /\[\[evidence:([0-9a-fA-F-]{36})\]\]/g
  let offset = 0
  for (const match of props.text.matchAll(expression)) {
    result.push({ text: props.text.slice(offset, match.index) }, { text: '', id: match[1]!.toLowerCase() })
    offset = match.index! + match[0].length
  }
  result.push({ text: props.text.slice(offset) }); return result
})
</script>
<template><span><template v-for="(part, index) in parts" :key="index"><button v-if="part.id" type="button" class="academic-citation" :aria-label="`查看证据 ${numbers[part.id] || '?'}`" @click="emit('evidence', part.id)">[{{ numbers[part.id] || '?' }}]</button><template v-else>{{ part.text }}</template></template></span></template>

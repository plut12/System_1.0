<!-- 在回答下方展示字符数与可用的模型用量统计。 -->
<script setup lang="ts">
import { computed } from 'vue'
import { answerStatistics } from '../lib/answerStatistics'

const props = defineProps<{ content: string; outputTokens?: number }>()
// 根据正文结构和实际输出词元统计回答。
const stats = computed(() => answerStatistics(props.content, props.outputTokens))
</script>

<template>
  <div class="answer-statistics" role="group" aria-label="回答统计">
    <span class="answer-character-count" title="按当前回答原文统计，包含标点、空格、换行和 Markdown 标记。">{{ stats.charactersLabel }}</span>
    <span class="answer-token-count" :title="stats.tokens === undefined ? '这条回答没有可用的模型输出 Token 记录。' : '模型服务报告的本次输出 Token 数，不含输入；部分模型可能包含思考内容。'">{{ stats.tokensLabel }}</span>
  </div>
</template>

<style scoped>
.answer-statistics{display:inline-flex;align-items:center;flex-wrap:wrap;gap:5px 10px;min-width:0;color:var(--text-muted);font-size:11px;line-height:1.7;font-variant-numeric:tabular-nums}
.answer-statistics>span{white-space:nowrap}
@media(max-width:760px){.answer-statistics{font-size:12px}}
</style>

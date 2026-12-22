<script setup lang="ts">
import type { ResearchCoverage } from '../api/tasks'

defineProps<{ coverage: ResearchCoverage; notes?: number }>()
const labels = {
  pending: '待预读', unread: '未取得有效文本', version_changed: '版本不符',
  partial: '仅读取部分', complete: '解析文本已读完',
}

// 接口采用从 0 开始的左闭右开区间，给读者展示从 1 开始的字符位置。
function positions(ranges: [number, number][]) {
  return ranges.map(([start, end]) => start + 1 === end ? String(end) : `${start + 1}–${end}`).join('、')
}
</script>

<template>
  <details class="research-progress" aria-label="科研附件读取情况">
    <summary><strong>附件核对</strong> · {{ coverage.summary }}</summary>
    <p>按本次附件顺序列出，字符位置从 1 开始计数。<span v-if="notes">已记录 {{ notes }} 条笔记。</span></p>
    <ol>
      <li v-for="file in coverage.files" :key="file.file_id">
        <strong>附件 {{ file.index }}</strong> · {{ labels[file.status] }}
        <span v-if="file.total_characters !== null"> · {{ file.covered_characters }} / {{ file.total_characters }} 字符</span>
        <p v-if="file.ranges.length">已读第 {{ positions(file.ranges) }} 个字符</p>
        <p v-if="file.unread_ranges.length"><strong>未读第 {{ positions(file.unread_ranges) }} 个字符</strong></p>
      </li>
    </ol>
  </details>
</template>

<style scoped>
.research-progress {
  margin: 12px 0; border: 1px solid var(--border-soft); border-radius: 8px;
  padding: 10px 12px; font-size: 13px; line-height: 1.65; overflow-wrap: anywhere;
}
summary { cursor: pointer }
ol { list-style: none; padding: 0; margin: 0 }
li { padding-top: 6px; margin-top: 6px; border-top: 1px solid var(--border-soft) }
p { margin: 3px 0 0 }
</style>

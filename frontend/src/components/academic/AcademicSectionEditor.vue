<!-- 编辑学术章节的内容与证据引用，保存时将章节草稿交回写作页面。 -->
<script setup lang="ts">
import { ref, watch } from 'vue'
import { NButton, NInput, NSelect } from 'naive-ui'
import { LockKeyhole, Plus, Save, X } from 'lucide-vue-next'
import type { AcademicEvidence, AcademicSection } from '../../api/academic'
const props = defineProps<{ section: AcademicSection; evidence: AcademicEvidence[]; saving: boolean }>()
const emit = defineEmits<{ save: [section: AcademicSection]; cancel: [] }>()
// 深拷贝章节结构生成本地草稿，编辑期间不直接修改父组件提供的文档。
const clone = (value: AcademicSection): AcademicSection => JSON.parse(JSON.stringify(value))
const draft = ref<AcademicSection>(clone(props.section)), insertId = ref<string | null>(null)
// 切换章节时重新复制草稿，避免带入前一节的未保存修改。
watch(() => props.section.id, () => { draft.value = clone(props.section) })
// 将所选证据作为标记插入最后一个段落，必要时新建段落以保留正文结构。
function insertEvidence() {
  if (!insertId.value) return
  const token = `[[evidence:${insertId.value}]]`
  const last = draft.value.blocks.at(-1)
  if (last?.type === 'paragraph') last.text += token
  else draft.value.blocks.push({ type: 'paragraph', text: token })
}
// 提交前重新提取正文证据标识并去重，使章节声明的引用与实际标记一致。
function save() {
  const value = clone(draft.value)
  // 将匹配到的证据标识统一为小写。
  value.evidence_ids = [...new Set([...JSON.stringify(value.blocks).matchAll(/\[\[evidence:([0-9a-fA-F-]{36})\]\]/g)].map(match => match[1]!.toLowerCase()))]
  emit('save', value)
}
</script>
<template><div class="academic-section-editor"><div class="academic-editor-label"><span>编辑当前章节</span><label><input v-model="draft.locked" type="checkbox" /><LockKeyhole :size="13" />锁定，后续生成保留本节</label></div><NInput v-model:value="draft.heading" placeholder="章节标题" :input-props="{ 'aria-label': '章节标题' }" :maxlength="160" /><div v-for="(block, index) in draft.blocks" :key="index" class="academic-block-editor"><button type="button" class="academic-block-remove" :disabled="draft.blocks.length === 1" :aria-label="`删除内容块 ${index + 1}`" @click="draft.blocks.splice(index, 1)"><X :size="14" /></button><NInput v-if="block.type === 'paragraph'" v-model:value="block.text" type="textarea" :maxlength="6000" :autosize="{ minRows: 4, maxRows: 18 }" :input-props="{ 'aria-label': `正文段落 ${index + 1}` }" /><template v-else-if="block.type === 'list'"><NInput v-for="(_, i) in block.items" :key="i" v-model:value="block.items[i]" :maxlength="2000" :input-props="{ 'aria-label': `列表项 ${i + 1}` }" /><NButton text size="small" :disabled="block.items.length >= 30" @click="block.items.push('')">添加条目</NButton></template><div v-else class="academic-table-scroll"><table><thead><tr><th v-for="(_, i) in block.columns" :key="i"><NInput v-model:value="block.columns[i]" :input-props="{ 'aria-label': `表头 ${i + 1}` }" /></th></tr></thead><tbody><tr v-for="(row, r) in block.rows" :key="r"><td v-for="(_, c) in row" :key="c"><NInput v-model:value="row[c]" :input-props="{ 'aria-label': `第${r + 1}行第${c + 1}列` }" /></td></tr></tbody></table></div></div><NButton text size="small" :disabled="draft.blocks.length >= 30" @click="draft.blocks.push({ type: 'paragraph', text: '' })"><Plus :size="14" />添加段落</NButton><div v-if="evidence.length" class="academic-insert-evidence"><NSelect v-model:value="insertId" :options="evidence.map(/* 用序号和结论摘要生成证据选择项。 */ (item, index) => ({ value: item.id, label: `${index + 1}. ${item.finding.slice(0, 50)}` }))" filterable placeholder="选择证据插入引用" /><NButton @click="insertEvidence">插入引用</NButton></div><div class="academic-editor-actions"><NButton :disabled="saving" @click="emit('cancel')">取消</NButton><NButton type="primary" :loading="saving" @click="save"><Save :size="14" />保存为新版本</NButton></div></div></template>

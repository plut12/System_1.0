<script setup lang="ts">
import { computed } from 'vue'
import type { SkillField, SkillRuntime, SkillValue } from '../api/conversation'

const props = defineProps<{ runtime: SkillRuntime; values: Record<string, SkillValue>; disabled?: boolean; messageText?: string }>()
// 受控检索的联网意向始终在输入框工具栏单独展示，其他技能保留完整表单。
const fields = computed(() => Object.entries(props.runtime.input_schema.properties || {})
  .filter(([key]) => !props.runtime.message_argument || key !== 'external_search'))
const emit = defineEmits<{ change: [key: string, value: SkillValue | undefined] }>()
const sourceLabels: Record<string, string> = { crossref: 'Crossref', arxiv: 'arXiv', wikipedia: 'Wikipedia', github: 'GitHub', none: '不使用' }
function optionLabel(key: string, item: SkillValue) {
  return props.runtime.message_argument && (key === 'primary_source' || key === 'secondary_source')
    ? sourceLabels[String(item)] || item : item
}
function value(key: string, field: SkillField) { return props.values[key] ?? field.default }
function selectValue(key: string, field: SkillField, event: Event) {
  const index = (event.target as HTMLSelectElement).selectedIndex - 1
  emit('change', key, index < 0 ? undefined : field.enum?.[index])
}
function inputValue(key: string, field: SkillField, event: Event) {
  const input = event.target as HTMLInputElement
  if (field.type === 'boolean') emit('change', key, input.checked)
  else if (field.type === 'string') emit('change', key, key === props.runtime.message_argument && !input.value.trim() ? undefined : input.value)
  else emit('change', key, Number.isFinite(input.valueAsNumber) ? input.valueAsNumber : undefined)
}
</script>

<template>
  <fieldset class="skill-arguments" :class="{ 'search-settings': runtime.message_argument }" :disabled="disabled">
    <legend>{{ runtime.message_argument ? '检索设置' : '技能参数' }}</legend>
    <small v-if="runtime.message_argument">留空时使用本条消息作为检索词，只填写可公开的内容。</small>
    <span v-if="runtime.min_attachments" class="skill-attachment-hint">
      需要 {{ runtime.min_attachments }}<template v-if="runtime.min_attachments !== runtime.max_attachments"> 至 {{ runtime.max_attachments }}</template> 份附件
    </span>
    <label v-for="[key, field] in fields" :key="key">
      <span>{{ field.title || key }}<small v-if="key !== runtime.message_argument && runtime.input_schema.required?.includes(key)">（必填）</small></span>
      <select v-if="field.enum" :value="field.enum.findIndex(item => item === value(key, field))" @change="selectValue(key, field, $event)">
        <option :value="-1">请选择</option>
        <option v-for="(item, index) in field.enum" :key="index" :value="index">{{ optionLabel(key, item) }}</option>
      </select>
      <input v-else-if="field.type === 'boolean'" type="checkbox" :checked="value(key, field) === true" @change="inputValue(key, field, $event)" />
      <input v-else :type="field.type === 'string' ? 'text' : 'number'" :step="field.type === 'integer' ? 1 : 'any'"
        :maxlength="field.maxLength ?? 4000" :placeholder="key === runtime.message_argument ? messageText?.trim() || '默认使用本条消息' : undefined" :value="value(key, field) ?? ''" @input="inputValue(key, field, $event)" />
      <small v-if="field.description">{{ field.description }}</small>
    </label>
  </fieldset>
</template>

<style scoped>
.skill-arguments { display: flex; flex-wrap: wrap; gap: 8px 14px; padding: 5px 0 8px; margin: 0; border: 0; min-inline-size: 0; }
.skill-arguments legend, .skill-attachment-hint, .skill-arguments small { color: var(--text-muted); font-size: 12px; }
.skill-arguments label { display: flex; align-items: center; gap: 5px; font-size: 13px; flex-wrap: wrap; }
.skill-arguments input:not([type='checkbox']), .skill-arguments select { min-width: 0; max-width: 100%; width: 180px; padding: 4px 6px; border: 1px solid var(--border); border-radius: 5px; color: inherit; background: var(--surface); }
.search-settings { display: grid; gap: 9px; margin-top: 12px; padding: 4px 0 0; }
.search-settings legend { padding: 0; color: var(--text-primary); font-size: 13px; font-weight: 600; }
.search-settings label { flex-wrap: nowrap; gap: 10px; }
.search-settings label span { flex: 0 0 5em; }
.search-settings input:not([type='checkbox']), .search-settings select { flex: 1; width: 0; min-height: 32px; font: inherit; }
</style>

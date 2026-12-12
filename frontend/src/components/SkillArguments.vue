<script setup lang="ts">
import { ref } from 'vue'
import type { SkillField, SkillRuntime, SkillValue } from '../api/conversation'

const props = defineProps<{ runtime: SkillRuntime; values: Record<string, SkillValue>; disabled?: boolean; messageText?: string }>()
const expanded = ref(false)
const emit = defineEmits<{ change: [key: string, value: SkillValue | undefined] }>()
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
  <fieldset class="skill-arguments" :disabled="disabled">
    <legend :class="{ 'sr-only': runtime.message_argument }">技能参数</legend>
    <template v-if="runtime.message_argument">
      <span class="skill-attachment-hint">{{ values[runtime.message_argument] ? '使用自定义检索词' : '使用本条消息作为检索词' }}</span>
      <button type="button" :aria-expanded="expanded" @click="expanded = !expanded">检索设置</button>
    </template>
    <span v-if="runtime.min_attachments" class="skill-attachment-hint">
      需要 {{ runtime.min_attachments }}<template v-if="runtime.min_attachments !== runtime.max_attachments"> 至 {{ runtime.max_attachments }}</template> 份附件
    </span>
    <label v-for="(field, key) in runtime.input_schema.properties || {}" :key="key" v-show="!runtime.message_argument || expanded || field.type === 'boolean'">
      <span>{{ field.title || key }}<small v-if="key !== runtime.message_argument && runtime.input_schema.required?.includes(key)">（必填）</small></span>
      <select v-if="field.enum" :value="field.enum.findIndex(item => item === value(key, field))" @change="selectValue(key, field, $event)">
        <option :value="-1">请选择</option>
        <option v-for="(item, index) in field.enum" :key="index" :value="index">{{ item }}</option>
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
.skill-arguments button{border:0;background:transparent;color:var(--accent);cursor:pointer;font:inherit;font-size:13px}
.skill-arguments input:not([type='checkbox']), .skill-arguments select { min-width: 0; max-width: 100%; width: 180px; padding: 4px 6px; border: 1px solid var(--border); border-radius: 5px; color: inherit; background: var(--surface); }
</style>

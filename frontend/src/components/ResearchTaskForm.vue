<script setup lang="ts">
import { computed, reactive, ref } from 'vue'
import { NButton } from 'naive-ui'
import type { ResearchGuide } from '../api/agents'
import { taskOutputs, taskPrompt } from '../lib/researchTask'

const props = defineProps<{ guide: ResearchGuide; busy: boolean }>()
const emit = defineEmits<{ append: [prompt: string] }>()
const outputs = computed(() => taskOutputs(props.guide.code))
const fields = reactive({ choice: props.guide.choices[0].name, output: 'chat', project: '', source: '', range: '',
  details: {} as Record<string, string> })
const generated = computed(() => taskPrompt(props.guide, fields))
// 手改后保留文字，避免更新表单时意外丢失编辑内容。
const edited = ref<{ prompt: string; original: string }>()
const prompt = computed({
  get: () => edited.value?.prompt ?? generated.value,
  set: (value: string) => {
    edited.value = value === generated.value ? undefined : { prompt: value, original: edited.value?.original ?? generated.value }
  },
})
const stale = computed(() => edited.value && edited.value.original !== generated.value)
</script>

<template>
  <details class="task-guide">
    <summary>按材料填写任务</summary>
    <div class="task-fields">
      <label>任务文种
        <select v-model="fields.choice" aria-label="任务文种">
          <option v-for="item in guide.choices" :key="item.name" :value="item.name">{{ item.name }}</option>
        </select>
      </label>
      <label>交付方式
        <select v-model="fields.output" aria-label="交付方式">
          <option v-for="item in outputs" :key="item.value" :value="item.value">{{ item.label }}</option>
        </select>
      </label>
      <div class="wide task-hints">
        <p v-if="guide.lead">负责人核对原件并汇总。成员只处理分派的摘录和依赖结果，不直接读文件或导出。</p>
        <p><strong>建议材料</strong> {{ guide.inputs }}</p>
        <p><strong>预期交付</strong> {{ guide.outputs }}</p>
      </div>
      <label>项目名称
        <input v-model="fields.project" placeholder="选填，填写项目名称或编号" />
      </label>
      <label>日期或范围
        <input v-model="fields.range" placeholder="选填，如统计期、审校章节" />
      </label>
      <label class="wide">材料来源与版本
        <input v-model="fields.source" placeholder="选填，如批复文件名、版本号和页码" />
      </label>
      <label v-for="field in guide.fields" :key="field.key">{{ field.label }}
        <input v-model="fields.details[field.key]" :placeholder="field.placeholder" maxlength="200" />
      </label>
      <label class="wide">对话草稿
        <textarea v-model="prompt" rows="5" />
      </label>
      <div v-if="edited" class="wide task-edits">
        <span role="status">{{ stale ? '表单已变化，重新生成会替换手动修改。' : '已保留手动修改。' }}</span>
        <NButton size="small" @click="edited = undefined">按表单重新生成</NButton>
      </div>
      <div class="wide task-submit">
        <p>将追加到首页已有输入，保留附件和工作空间。请在发送前另行添加材料。</p>
        <NButton type="primary" :disabled="busy || !!stale || !prompt.trim()" @click="emit('append', prompt)">带入对话草稿</NButton>
      </div>
    </div>
  </details>
</template>

<style scoped>
.task-guide { grid-column: 1 / -1; margin-top: 20px; border-top: 1px solid var(--border-soft); padding-top: 16px; }
summary { cursor: pointer; font-size: 15px; font-weight: 600; color: var(--accent); }
.task-fields { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; margin-top: 12px; font-size: 13px; }
.wide { grid-column: 1 / -1; }
label { display: grid; gap: 4px; color: var(--text-secondary); }
input, select, textarea { min-width: 0; width: 100%; border-radius: 7px; border: 1px solid var(--border); padding: 7px 9px; background: var(--surface); color: var(--text-primary); font: inherit; }
textarea { line-height: 1.6; resize: vertical; }
:is(input, select, textarea, summary):focus-visible { outline: 2px solid var(--focus-ring); outline-offset: 2px; }
.task-hints { border-radius: 8px; padding: 9px 12px; background: var(--surface-sunken); }
p { margin: 0; overflow-wrap: anywhere; color: var(--text-secondary); line-height: 1.65; }
p + p { margin-top: 5px; }
strong { margin-right: 6px; color: var(--text-primary); font-weight: 500; }
.task-edits, .task-submit { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; }
.task-edits { color: var(--text-secondary); }
.task-submit p { flex: 1 1 270px; font-size: 12px; }
@media (max-width: 540px) {
  .task-fields { grid-template-columns: minmax(0, 1fr); }
}
</style>

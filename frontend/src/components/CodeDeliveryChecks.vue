<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import { codeDeliveryChecks, isCodeTable, type CodeCheckDraft } from '../lib/codeTasks'

defineProps<{ disabled: boolean }>()
const draft = defineModel<CodeCheckDraft[]>({ default: () => [] })
const checks = computed({
  get: () => Array.isArray(draft.value) ? draft.value.filter(item => item && typeof item === 'object') : [],
  set: (items: CodeCheckDraft[]) => { draft.value = items },
})
const error = computed(() => codeDeliveryChecks(draft.value).error)
const list = ref<HTMLElement>()

async function add() {
  if (checks.value.length >= 10) return
  checks.value = [...checks.value, { name: '' }]
  await nextTick()
  list.value?.querySelector<HTMLInputElement>('.delivery-row:last-child input')?.focus()
}

function edit(index: number, key: keyof CodeCheckDraft, event: Event) {
  const value = (event.target as HTMLInputElement).value
  checks.value = checks.value.map((item, i) => {
    if (index !== i) return item
    // 改成图片或文本时清除表格约束。编辑中的临时文件名仍保留已填数字。
    if (key === 'name' && /\.(txt|md|png)$/.test(value)) return { name: value }
    return { ...item, [key]: value }
  })
}
</script>

<template>
  <details class="delivery-checks">
    <summary>指定交付文件<span v-if="checks.length"> · {{ checks.length }} 份</span><span v-else>（可选）</span>
      <span v-if="error" class="invalid"> · 待完善</span>
    </summary>
    <p>留空时由智能体决定。添加后必须按清单交付，不能多交或漏交。文件名用 1–64 位英文字母、数字、短横线或下划线，扩展名为 .xlsx、.csv、.txt、.md 或 .png。</p>
    <p v-if="checks.some(item => isCodeTable(item.name))">表格可选填数据行数和列数。数据行数不含首行表头。</p>
    <div ref="list" class="delivery-list">
      <div v-for="(item, i) in checks" :key="i" class="delivery-row">
        <label class="filename">文件名 {{ i + 1 }}
          <input type="text" :value="item.name" :disabled="disabled" placeholder="summary.xlsx" spellcheck="false" autocomplete="off"
            @keydown.enter.prevent @input="edit(i, 'name', $event)" />
        </label>
        <template v-if="isCodeTable(item.name)">
          <label>数据行数<input type="text" inputmode="numeric" :value="item.rows" :disabled="disabled" placeholder="0–499999"
            @keydown.enter.prevent @input="edit(i, 'rows', $event)" /></label>
          <label>列数<input type="text" inputmode="numeric" :value="item.columns" :disabled="disabled" placeholder="1–2048"
            @keydown.enter.prevent @input="edit(i, 'columns', $event)" /></label>
        </template>
        <button type="button" :disabled="disabled" :aria-label="'移除第 ' + (i+1) + ' 个交付要求'" @click="checks = checks.filter((_, n) => n !== i)">移除</button>
      </div>
    </div>
    <button v-if="checks.length < 10" type="button" :disabled="disabled" @click="add">＋ 添加交付文件</button>
    <span v-if="error" class="invalid" role="status">{{ error }}</span>
  </details>
</template>

<style scoped>
.delivery-checks{flex:1 1 100%;min-width:0;font-size:12px;line-height:1.6}
summary{cursor:pointer;color:var(--accent);width:fit-content}
p{color:var(--text-secondary);margin:4px 0}
.delivery-list{max-height:min(25vh,210px);overflow-y:auto}
.delivery-row{display:flex;gap:6px 8px;align-items:flex-end;flex-wrap:wrap;margin-bottom:6px;padding:3px}
label{display:grid;gap:2px;flex:0 1 95px;min-width:0}.filename{flex:1 0 min(160px,100%)}
input,button{font:inherit;border:1px solid var(--border);color:var(--text-primary);background:var(--surface);border-radius:6px;padding:4px 7px;min-width:0}
button{cursor:pointer}button:disabled,input:disabled{cursor:not-allowed;opacity:.6}
.invalid{color:var(--danger);margin-left:6px}
@media(max-width:540px){.filename{flex-basis:100%}label:not(.filename){flex:1}}
</style>

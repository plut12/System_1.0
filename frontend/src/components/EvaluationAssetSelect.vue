<!-- 为评测表单按需搜索并分页加载候选资源，同时回显已选条目。 -->
<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { NButton, NSelect } from 'naive-ui'
import { evaluationDataset, evaluationDatasets, evaluationRun, evaluationRuns, type EvalDataset, type EvalRun } from '../api/evaluations'
import { useAuth } from '../stores/auth'

const props = defineProps<{ modelValue: string | null; kind: 'dataset' | 'baseline'; clearable?: boolean }>()
const emit = defineEmits<{ 'update:modelValue': [value: string | null]; dataset: [value: EvalDataset] }>()
const auth = useAuth()
type Choice = { value: string; label: string }
const items = ref<Choice[]>([]), selected = ref<Choice>(), query = ref(''), page = ref(0), total = ref(0)
const loading = ref(false), error = ref('')
let epoch = 0, selectedEpoch = 0
// 即使已选项不在当前搜索页中，也保留其显示标签。
const options = computed(() => selected.value && !items.value.some(item => item.value === selected.value?.value)
  ? [selected.value, ...items.value] : items.value)
// 将接口资源转换为选择项，保留标识和可读标签。
function choice(row: EvalDataset | EvalRun): Choice {
  return 'case_count' in row
    ? { value: row.id, label: `${row.name} · v${row.version} · ${row.case_count}题` }
    : { value: row.id, label: `${row.title} · ${row.snapshot.dataset_name} v${row.snapshot.dataset_version} · ${row.snapshot.model.name} · ${row.created_at.slice(0, 10)}` }
}
/** 独立搜索当前用户获准查看的目录，不受选择器背后页面的分页影响。 */
async function load(reset = false) {
  if (!reset && loading.value) return
  const token = ++epoch, number = reset ? 1 : page.value + 1
  loading.value = true; error.value = ''
  if (reset) { items.value = []; page.value = 0; total.value = 0 }
  try {
    const data = props.kind === 'dataset' ? await evaluationDatasets(number, query.value)
      : await evaluationRuns(number, query.value, true)
    if (token !== epoch) return
    // 以选项值为键合并分页结果。
    items.value = [...new Map([...items.value, ...data.items.map(choice)].map(item => [item.value, item])).values()]
    total.value = data.total; page.value = number
  } catch (e) { if (token === epoch) error.value = (e as Error).message }
  finally { if (token === epoch) loading.value = false }
}
// 切换搜索关键字并重新加载第一页候选项。
function search(value: string) { query.value = value; void load(true) }
// 下拉列表滚动到末端时继续加载下一页候选项。
function scroll(event: Event) {
  const element = event.target as HTMLElement
  if (items.value.length < total.value && element.scrollHeight - element.scrollTop - element.clientHeight < 48) void load()
}
// 单独读取并回显已选资源，使它不必出现在当前候选页中。
async function hydrate(id: string | null) {
  const token = ++selectedEpoch
  selected.value = undefined
  if (!id) return
  try {
    const row = props.kind === 'dataset' ? await evaluationDataset(id) : await evaluationRun(id)
    if (token !== selectedEpoch) return
    selected.value = choice(row)
    if ('case_count' in row) emit('dataset', row)
  } catch (e) { if (token === selectedEpoch) error.value = (e as Error).message }
}
// 跟踪父组件保存的资源标识。
watch(() => props.modelValue, hydrate, { immediate: true })
// 权限范围变化后使列表及选中项的旧请求失效，并按新权限重新加载。
watch(() => `${auth.user?.org.id}:${auth.user?.membership_id}:${auth.user?.authz_version}`, () => {
  epoch++; selectedEpoch++; items.value = []; selected.value = undefined
  if (auth.can('evaluations:read')) { void load(true); void hydrate(props.modelValue) }
}, { immediate: true })
// 卸载时同时废弃列表和选项详情的未完成请求。
onUnmounted(() => { epoch++; selectedEpoch++ })
</script>

<template>
  <div class="evaluation-asset-select">
    <NSelect :value="modelValue" :options="options" :clearable="clearable" :loading="loading" filterable remote
      :placeholder="kind === 'dataset' ? '搜索并选择题库版本' : '搜索已批准基线'"
      :aria-label="kind === 'dataset' ? '搜索题库版本' : '搜索已批准基线'"
      @scroll="scroll" @search="search" @update:value="emit('update:modelValue', $event)">
      <template #action><span role="status">{{ loading ? '正在加载…' : items.length < total ? `向下滚动加载更多（${items.length}/${total}）` : `共 ${total} 项` }}</span></template>
    </NSelect>
    <p v-if="error" role="alert">{{ error }} <NButton text size="small" @click="load(true); hydrate(modelValue)">重试</NButton></p>
  </div>
</template>
<style scoped>
.evaluation-asset-select{min-width:0;width:100%}.evaluation-asset-select>p{font-size:12px;color:var(--danger);margin:6px 0;line-height:1.7}
</style>

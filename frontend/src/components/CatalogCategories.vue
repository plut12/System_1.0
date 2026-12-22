<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ChevronLeft, ChevronRight, PencilLine } from 'lucide-vue-next'
import type { Surface } from '../api/catalogLayouts'
import type { CategoryOption } from '../lib/catalogLayout'

const props = defineProps<{
  options: CategoryOption[]; label: string; surface: Surface; editable?: boolean; custom?: boolean
}>()
const selected = defineModel<string>({ required: true })
const current = computed(() => props.options.find(item => item.id === selected.value))
const moduleKey = computed(() => props.surface === 'experts' ? 'agents'
  : props.surface === 'apps' || props.surface === 'tools' ? 'tools' : 'skills')
const rail = ref<HTMLElement>(), overflow = ref(false), start = ref(true), end = ref(true)
let observer: ResizeObserver | undefined
function measure() {
  const el = rail.value
  if (!el) return
  overflow.value = el.scrollWidth > el.clientWidth + 1
  start.value = el.scrollLeft <= 1
  end.value = el.scrollWidth - el.clientWidth - el.scrollLeft <= 1
}
function reveal() {
  measure()
  if (!overflow.value) return
  const el = rail.value!, button = el.querySelector<HTMLElement>('[aria-pressed=true]')
  if (!button) return
  const box = el.getBoundingClientRect(), rect = button.getBoundingClientRect()
  if (rect.left < box.left) el.scrollLeft += rect.left - box.left
  else if (rect.right > box.right) el.scrollLeft += rect.right - box.right
}
function step(direction: number) {
  const el = rail.value!
  el.scrollBy({ left: el.clientWidth * .8 * direction })
}
function wheel(event: WheelEvent) {
  if (event.ctrlKey || !overflow.value || Math.abs(event.deltaX) >= Math.abs(event.deltaY)) return
  if (event.deltaY < 0 ? start.value : end.value) return
  event.preventDefault()
  rail.value!.scrollLeft += event.deltaY * (event.deltaMode === 1 ? 14 : 1)
}
function navigate(event: KeyboardEvent) {
  if (!['Home', 'End', 'ArrowLeft', 'ArrowRight'].includes(event.key)) return
  const buttons = [...rail.value!.querySelectorAll('button')]
  const index = buttons.indexOf(event.target as HTMLButtonElement)
  const next = event.key === 'Home' ? 0 : event.key === 'End' ? buttons.length - 1
    : (index + (event.key === 'ArrowLeft' ? -1 : 1) + buttons.length) % buttons.length
  event.preventDefault()
  buttons[next].focus({ preventScroll: true })
  buttons[next].click()
}
watch([selected, () => props.options], reveal, { flush: 'post' })
onMounted(() => {
  observer = new ResizeObserver(reveal)
  observer.observe(rail.value!)
  reveal()
})
onBeforeUnmount(() => observer?.disconnect())
</script>

<template>
  <div class="category-row">
    <button v-if="overflow" class="arrow" type="button" aria-label="向左滚动分类" :disabled="start" @click="step(-1)">
      <ChevronLeft :size="16" />
    </button>
    <nav ref="rail" class="capability-categories" :aria-label="label" @scroll="measure" @wheel="wheel" @keydown="navigate">
      <button type="button" :aria-pressed="!current" @click="selected = ''">全部</button>
      <button v-for="option in options" :key="option.id" type="button" :aria-label="option.title" :title="option.title"
        :aria-pressed="option.id === selected" @click="selected = option.id">
        {{ option.title }}<small v-if="option.count != null">{{ option.count }}</small>
      </button>
    </nav>
    <button v-if="overflow" class="arrow" type="button" aria-label="向右滚动分类" :disabled="end" @click="step(1)">
      <ChevronRight :size="16" />
    </button>
    <RouterLink v-if="editable" class="edit" :to="{ path: '/admin/catalog-layout',
      query: { module: moduleKey, surface, block: custom ? current?.id : undefined } }">
      <PencilLine :size="14" />编辑分类
    </RouterLink>
  </div>
  <p v-if="current?.description" class="description">{{ current.description }}</p>
</template>

<style scoped>
.category-row { display:flex; align-items:center; gap:7px; min-width:0; padding-block:10px 16px }
.capability-categories { min-width:0; flex:1; flex-wrap:nowrap; overflow-x:auto; scrollbar-width:none; padding:6px 0 }
.capability-categories::-webkit-scrollbar { display:none }
.capability-categories > button { flex:none; max-width:100%; overflow:hidden; white-space:nowrap; text-overflow:ellipsis }
.capability-categories > button:focus-visible { outline-offset:-2px }
.capability-categories small { margin-left:5px; font-weight:400 }
.arrow, .edit { flex:none; display:inline-flex; gap:5px; align-items:center; justify-content:center; color:var(--accent); cursor:pointer }
.arrow { width:28px; height:28px; border-radius:50%; background:var(--surface); border:1px solid var(--border) }
.arrow:disabled { opacity:.4; cursor:default }
.edit { font-size:13px; text-decoration:none; padding:6px 2px }
.edit:hover { text-decoration:underline }
.description { margin:-8px 0 16px; font-size:13px; line-height:1.6; color:var(--text-secondary); overflow-wrap:anywhere }
@media (max-width:480px) {
  .category-row { flex-wrap:wrap; gap:2px }
  .edit { flex-basis:100%; justify-content:flex-end }
}
</style>

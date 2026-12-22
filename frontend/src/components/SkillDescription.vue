<script setup lang="ts">
import { ref, useId, watch } from 'vue'
import { ChevronDown } from 'lucide-vue-next'

const props = defineProps<{ text: string }>()
const id = useId()
const paragraph = ref<HTMLElement>()
const expanded = ref(false)
const overflowing = ref(false)

watch(() => props.text, () => { expanded.value = false })
watch([paragraph, expanded, () => props.text], ([el, open], _, cleanup) => {
  if (!el || open) return
  const measure = () => { overflowing.value = el.scrollHeight > el.clientHeight + 1 }
  measure()
  const observer = new ResizeObserver(measure)
  observer.observe(el)
  cleanup(() => observer.disconnect())
}, { flush: 'post' })
</script>

<template>
  <div v-if="text" class="skill-summary">
    <p :id="id" ref="paragraph" :class="{ collapsed: !expanded }">{{ text }}</p>
    <button v-if="overflowing" type="button" :aria-expanded="expanded" :aria-controls="id" @click="expanded = !expanded">
      {{ expanded ? '收起' : '展开' }}<ChevronDown :size="15" aria-hidden="true" />
    </button>
  </div>
</template>

<style scoped>
.skill-summary p { margin: 0; white-space: pre-line; overflow-wrap: anywhere; color: var(--text-secondary); line-height: 1.7; }
.collapsed { display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 2; overflow: hidden; }
.skill-summary button {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 4px 0;
  min-height: 30px;
  border: 0;
  background: none;
  font: inherit;
  font-size: 13px;
  color: var(--accent);
  cursor: pointer;
}
.skill-summary button[aria-expanded="true"] svg { transform: rotate(180deg); }
.skill-summary button:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: 1px; }
</style>

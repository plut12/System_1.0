<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'

const props = defineProps<{ count: number; total: number; loading: boolean; error: string }>()
const emit = defineEmits<{ more: []; collapse: []; retry: [] }>()
const moreButton = ref<HTMLButtonElement>()
const collapseButton = ref<HTMLButtonElement>()
const remaining = computed(() => Math.max(0, props.total - props.count))
watch(remaining, async value => {
  if (!value && moreButton.value && document.activeElement === moreButton.value) {
    await nextTick()
    collapseButton.value?.focus({ preventScroll: true })
  }
})

async function collapse() {
  emit('collapse')
  await nextTick()
  moreButton.value?.focus({ preventScroll: true })
  moreButton.value?.closest('section')?.querySelector('h3, h4')?.scrollIntoView({ block: 'nearest' })
}
</script>
<template>
  <div v-if="error || remaining || count > 5" class="history-paging">
    <p v-if="error" role="alert">{{ error }} <button type="button" @click="emit('retry')">重试</button></p>
    <button v-if="remaining" ref="moreButton" type="button" :disabled="loading" @click="emit('more')">{{ loading ? '加载中…' : `查看更多（${remaining}）` }}</button>
    <span v-if="remaining && count > 5" aria-hidden="true">|</span>
    <button v-if="count > 5" ref="collapseButton" type="button" @click="collapse">收起</button>
  </div>
</template>
<style scoped>
.history-paging { display: flex; flex-wrap: wrap; align-items: center; gap: 5px; padding: 2px 8px; color: var(--text-muted); font-size: 12px; }
.history-paging button { border: 0; background: transparent; color: inherit; font: inherit; cursor: pointer; padding: 5px 4px; border-radius: 4px; }
.history-paging button:hover, .history-paging button:focus-visible { color: var(--accent); background: var(--accent-soft); }
.history-paging button:disabled { opacity: .65; cursor: wait; }
.history-paging > span { color: var(--border-accent); }
.history-paging p { flex-basis: 100%; margin: 0; white-space: normal; }
@media (max-width: 760px) { .history-paging button { min-height: 40px; } }
</style>

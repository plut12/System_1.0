<script setup lang="ts" generic="T extends {id: string; name: string; description?: string; hint?: string}">
import { reactive } from 'vue'
import { ArrowUpRight, ChevronRight, RefreshCw } from 'lucide-vue-next'
import type { CatalogGroup } from '../lib/catalogLayout'

defineProps<{ groups: CatalogGroup<T>[] }>()
defineEmits<{ open: [item: T] }>()
const expanded = reactive(new Set<string>()), offsets = reactive<Record<string, number>>({})
const limit = (group: CatalogGroup<T>) => Math.max(1, group.block?.limit || (group.block?.kind === 'scene' ? 3 : 2))
function batch(group: CatalogGroup<T>) {
  if (group.block?.kind === 'scene') return expanded.has(group.id) ? group.entries : group.entries.slice(0, limit(group))
  return Array.from({ length: Math.min(group.entries.length, limit(group)) },
    (_, i) => group.entries[((offsets[group.id] || 0) + i) % group.entries.length])
}
function more(group: CatalogGroup<T>) {
  if (group.block?.kind === 'scene') {
    if (expanded.has(group.id)) expanded.delete(group.id)
    else expanded.add(group.id)
  } else offsets[group.id] = ((offsets[group.id] || 0) + limit(group)) % group.entries.length
}
</script>

<template>
  <div v-if="groups.length" class="highlights">
    <section v-for="group in groups" :key="group.id" :aria-label="group.title" :class="group.block?.kind">
      <header :class="group.block?.cover">
        <div>
          <h2>{{ group.title }}</h2>
          <p v-if="group.description">{{ group.description }}</p>
        </div>
        <button v-if="group.entries.length > limit(group)" type="button" class="more"
          :aria-expanded="group.block?.kind === 'scene' ? expanded.has(group.id) : undefined" @click="more(group)">
          <template v-if="group.block?.kind === 'scene'">{{ expanded.has(group.id) ? '收起' : '查看全部' }}</template>
          <template v-else><RefreshCw :size="13" />换一批</template>
        </button>
      </header>
      <div class="cards">
        <button v-for="entry in batch(group)" :key="entry.id" type="button" aria-haspopup="dialog" @click="$emit('open', entry)">
          <slot v-if="group.block?.kind === 'feature'" name="icon" :item="entry" />
          <span>
            <strong>{{ entry.name }}</strong>
            <small v-if="group.notes.get(entry.id) || group.block?.kind === 'feature'">
              {{ group.notes.get(entry.id) || entry.description || entry.hint }}
            </small>
          </span>
          <ChevronRight v-if="group.block?.kind === 'scene'" :size="15" />
          <ArrowUpRight v-else :size="17" />
        </button>
      </div>
    </section>
  </div>
</template>

<style scoped>
.highlights { display:grid; gap:16px; grid-template-columns:repeat(auto-fit,minmax(min(245px,100%),1fr)); margin-bottom:24px }
section { min-width:0 }
header, button { display:flex; align-items:center; gap:10px; justify-content:space-between; text-align:left }
h2, p { margin:0; overflow-wrap:anywhere }
h2 { font-size:16px; font-weight:650 }
p { margin-top:4px; line-height:1.5; font-size:13px }
button { padding:0; background:none; border:0; color:inherit; cursor:pointer; font:inherit }
button:focus-visible { outline:2px solid var(--focus-ring); outline-offset:-2px }
.more { flex:none; font-size:13px; gap:5px; padding:6px }
.more:hover { text-decoration:underline }
.cards button { width:100%; min-width:0; padding:10px 16px; border-radius:8px; overflow-wrap:anywhere; font-size:14px }
.cards button:hover { background:var(--surface-hover); color:var(--accent) }
.cards button > span { min-width:0 }
.cards button > span:last-of-type { flex:1 }
.cards svg { flex:none; color:var(--text-muted) }
.cards small { display:block; margin-top:4px; line-height:1.55; font-size:13px; color:var(--text-secondary) }
.scene { border:1px solid var(--border-soft); border-radius:14px; overflow:hidden; background:var(--surface) }
header { box-sizing:border-box; min-height:70px; color:white; padding:16px; background:linear-gradient(135deg,#16325b,#185e94) }
header.teal { background:linear-gradient(135deg,#0d4653,#177468) }
header.indigo { background:linear-gradient(135deg,#2d306f,#6251a4) }
.scene .cards { padding-block:6px }
.scene strong { font-weight:500 }
.feature { grid-column:1/-1 }
.feature header { margin-bottom:12px; border-radius:14px }
.feature .cards { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(260px,100%),1fr)); gap:14px }
.feature .cards button { padding:18px; border:1px solid var(--border-soft); border-radius:14px; background:var(--surface-sunken) }
.feature .cards button:hover { border-color:var(--border-accent) }
.feature small { display:-webkit-box; -webkit-line-clamp:2; -webkit-box-orient:vertical; overflow:hidden }
</style>

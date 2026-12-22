<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { NModal } from 'naive-ui'
import { Search, X } from 'lucide-vue-next'
import { hubSkills } from '../../api/skillMarket'
import type { AdminBlock, Candidate, Layout } from '../../api/catalogLayouts'
import { fits, memberships, typeNames } from '../../lib/catalogLayoutEditor'

const props = defineProps<{ block: AdminBlock; layout: Layout; candidates: Candidate[]; sources: { key: string; name: string }[] }>()
const emit = defineEmits<{ close: []; add: [rows: Candidate[]] }>()
const hub = props.block.surface === 'hub'
const query = ref(''), filter = ref(''), unassigned = ref(false)
const page = ref(1), total = ref(0), retry = ref(0)
const busy = ref(false), error = ref(''), results = ref<Candidate[]>([]), chosen = ref<Candidate[]>([])
const current = computed(() => new Set(props.block.items.map(item => item.id)))
const pool = computed(() => hub ? results.value : props.candidates.filter(c => fits(props.block, c)))
const rows = computed(() => {
  const needle = query.value.trim().toLowerCase()
  return pool.value.flatMap(candidate => {
    if (!hub && filter.value && candidate.type !== filter.value) return []
    if (!hub && needle && ![candidate.name, candidate.id, candidate.description, candidate.category, candidate.stage, ...candidate.tags]
      .join(' ').toLowerCase().includes(needle)) return []
    const assigned = memberships(props.layout.blocks, candidate)
    if (unassigned.value && assigned.some(b => b.kind === 'category')) return []
    return [{ candidate, assigned: assigned.map(b => b.title).join('、') }]
  })
})
const pages = computed(() => Math.max(1, Math.ceil((hub ? total.value : rows.value.length) / 24)))
const visible = computed(() => hub ? rows.value : rows.value.slice((page.value - 1) * 24, page.value * 24))
function toggle(row: Candidate) {
  if (chosen.value.some(c => c.id === row.id)) chosen.value = chosen.value.filter(c => c.id !== row.id)
  else chosen.value.push(row)
}
watch([query, filter, unassigned], () => { page.value = 1 }, { flush: 'sync' })
watch([query, filter, page, retry], (_, __, cleanup) => {
  if (!hub) return
  const request = new AbortController()
  busy.value = true; results.value = []; error.value = ''
  const timer = window.setTimeout(async () => {
    try {
      const result = await hubSkills(query.value.trim(), filter.value, 'score', page.value, request.signal)
      if (request.signal.aborted) return
      total.value = result.total
      results.value = result.items.map(row => ({
        id: row.slug, surface: 'hub', name: row.name, description: row.description,
        type: 'hub', tags: [], category: row.category, stage: '',
      }))
    } catch (e) {
      if (!request.signal.aborted) error.value = (e as Error).message
    } finally {
      if (!request.signal.aborted) busy.value = false
    }
  }, 250)
  cleanup(() => { clearTimeout(timer); request.abort() })
}, { immediate: true })
</script>

<template>
  <NModal :show="true" preset="card" :title="'添加内容到「' + block.title + '」'" class="cle-modal"
    :style="{ width: '870px', maxWidth: 'calc(100vw - 24px)' }" @update:show="emit('close')">
    <div class="cle-row">
      <label class="cle-search"><Search :size="16" /><input v-model="query" autofocus :maxlength="100" aria-label="搜索可选内容"
        :placeholder="hub ? '搜索 SkillHub' : '搜索名称、标识、标签或来源'" type="search" /></label>
      <select v-if="hub" v-model="filter" aria-label="来源分类">
        <option value="">全部来源</option><option v-for="s in sources" :key="s.key" :value="s.key">{{ s.name }}</option>
      </select>
      <select v-else-if="block.surface === 'experts' && block.scope === 'both'" v-model="filter" aria-label="筛选类型">
        <option value="">全部类型</option><option value="agent">专家</option><option value="team">专家团</option>
      </select>
      <label class="cle-check"><input v-model="unassigned" type="checkbox" />尚未归类</label>
    </div>
    <div class="cle-picker">
      <div class="cle-scroll">
        <div v-if="busy" class="cle-empty">正在查询 SkillHub…</div>
        <div v-else-if="error" class="cle-warning">{{ error }} <button class="cle-btn" @click="retry++">重试</button></div>
        <div v-else-if="!visible.length" class="cle-empty">{{ hub ? '本页没有匹配内容，可试试下一页或其他关键词。' : '没有匹配的可选内容。' }}</div>
        <label v-for="{candidate, assigned} in visible" :key="candidate.id" class="cle-choice">
          <input type="checkbox" :disabled="current.has(candidate.id)" :checked="current.has(candidate.id) || chosen.some(c => c.id === candidate.id)"
            @change="toggle(candidate)" />
          <span>
            <strong>{{ candidate.name }}</strong> <small>{{ typeNames[candidate.type] }}</small>
            <small v-if="current.has(candidate.id)"> · 已在本板块</small>
            <span class="cle-truncate" :title="candidate.description">{{ candidate.description || candidate.id }}</span>
            <small v-if="assigned">已归入 {{ assigned }}</small>
            <small v-else-if="hub">{{ candidate.id }}</small>
          </span>
        </label>
      </div>
      <div class="cle-scroll cle-chosen">
        <strong>已选 {{ chosen.length }} 项</strong>
        <p v-if="!chosen.length">可跨页选择，按勾选顺序加入。</p>
        <div v-for="c in chosen" :key="c.id" class="cle-row">
          <span class="cle-grow">{{ c.name }}</span>
          <button class="cle-icon" :aria-label="'取消选择' + c.name" @click="toggle(c)"><X :size="15" /></button>
        </div>
      </div>
    </div>
    <div class="cle-row">
      <button class="cle-btn" :disabled="busy || page <= 1" @click="page--">上一页</button>
      <span>{{ page }} / {{ pages }}</span>
      <button class="cle-btn" :disabled="busy || page >= pages" @click="page++">下一页</button>
      <span class="cle-grow" />
      <button class="cle-btn" @click="emit('close')">取消</button>
      <button class="cle-btn primary" :disabled="!chosen.length" @click="emit('add', chosen)">添加 {{ chosen.length }} 项</button>
    </div>
  </NModal>
</template>

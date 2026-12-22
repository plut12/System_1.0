<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { Archive, ArrowDown, ArrowUp, Copy, Pin, Plus, X } from 'lucide-vue-next'
import { NSwitch, useMessage } from 'naive-ui'
import type { AdminBlock, Candidate, Layout, LayoutState } from '../../api/catalogLayouts'
import { addItems, fits, itemLimit, kindNames, memberships, removeItems, ruleMatches, shift, transferProblem, typeNames } from '../../lib/catalogLayoutEditor'
import CatalogContentPicker from './CatalogContentPicker.vue'

const props = defineProps<{
  block: AdminBlock; layout: Layout; state: LayoutState; candidates: Candidate[]
  sources: { key: string; name: string }[]; sourceError: string
}>()
const emit = defineEmits<{ duplicate: []; archive: []; refreshSources: []; remember: [rows: Candidate[]] }>()
const toast = useMessage()
const picker = ref(false), selected = ref<string[]>([]), targetId = ref('')
const hub = computed(() => props.block.surface === 'hub')
const rows = computed(() => props.candidates.filter(c => c.surface === props.block.surface))
const byId = computed(() => new Map(rows.value.map(c => [c.id, c])))
const categories = computed(() => [...new Set(rows.value.map(c => c.category).filter(Boolean))])
const tags = computed(() => [...new Set(rows.value.flatMap(c => c.tags).filter(Boolean))])
const stages = computed(() => [...new Set(rows.value.map(c => c.stage).filter(Boolean))])
const automatic = computed(() => rows.value.filter(c => ruleMatches(props.block, c)
  && !props.block.excluded_ids.includes(c.id) && !props.block.items.some(item => item.id === c.id)))
const staleGroups = computed(() => props.block.group_ids.filter(id => !props.state.groups.some(g => g.id === id)))
const targets = computed(() => props.layout.blocks.filter(b => !b.archived && b.id !== props.block.id
  && b.surface === props.block.surface && b.kind !== 'source'))
const target = computed(() => targets.value.find(b => b.id === targetId.value))
const orderedItems = computed(() => [...props.block.items].sort((a, b) => Number(b.pinned) - Number(a.pinned)))
const checked = computed(() => orderedItems.value.filter(item => selected.value.includes(item.id)))
const covers = { navy: '深海蓝', teal: '青绿', indigo: '靛蓝' }
watch(() => props.block, () => { selected.value = []; targetId.value = ''; picker.value = false })
function add(chosen: Candidate[]) {
  const items = chosen.map(c => ({ id: c.id, pinned: false, note: '' }))
  const problem = transferProblem(props.block, items, chosen)
  if (problem) { toast.warning(problem); return }
  addItems(props.block, items)
  if (hub.value) emit('remember', chosen)
  picker.value = false
}
function remove(ids: string[]) {
  if (!window.confirm('从「' + props.block.title + '」移出 ' + ids.length + ' 项内容？其他分类和资源本身不受影响。')) return
  removeItems(props.block, ids, rows.value)
  selected.value = selected.value.filter(id => !ids.includes(id))
}
function transfer(move: boolean) {
  const to = target.value
  if (!to || !checked.value.length) return
  const problem = transferProblem(to, checked.value, rows.value)
  if (problem) { toast.warning(problem); return }
  const action = move ? '移动' : '复制'
  if (!window.confirm('将「' + props.block.title + '」中选定的 ' + checked.value.length + ' 项' + action + '到「' + to.title + '」？')) return
  addItems(to, checked.value)
  if (move) removeItems(props.block, selected.value, rows.value)
  toast.success('已' + action + '到「' + to.title + '」')
  selected.value = []; targetId.value = ''
}
function references(id: string) {
  const row = byId.value.get(id)
  return row ? memberships(props.layout.blocks, row).filter(b => b.id !== props.block.id).map(b => b.title).join('、') : ''
}
// 与工作台其余时间一致，输入和显示均按北京时间。
function timeInput(value: string | null) {
  return value ? new Date(Date.parse(value) + 8 * 3600000).toISOString().slice(0, 16) : ''
}
function setTime(event: Event, field: 'starts_at' | 'ends_at') {
  const value = (event.target as HTMLInputElement).value
  props.block[field] = value ? new Date(value + '+08:00').toISOString() : null
}
</script>

<template>
  <section class="cle-panel cle-editor">
    <div class="cle-row cle-heading">
      <h3 class="cle-grow">编辑{{ hub && block.kind === 'category' ? '自选专题' : kindNames[block.kind] }}</h3>
      <button class="cle-link" @click="emit('duplicate')"><Copy :size="14" />复制</button>
      <button class="cle-link" @click="emit('archive')"><Archive :size="14" />归档</button>
    </div>
    <div class="cle-form">
      <div class="cle-row">
        <label class="cle-field cle-grow">板块名称
          <input v-model="block.title" maxlength="24" placeholder="请输入板块名称" />
        </label>
        <label class="cle-field">显示
          <span class="cle-switch"><NSwitch v-model:value="block.visible" aria-label="显示板块" /></span>
        </label>
      </div>
      <label class="cle-field">简介
        <textarea v-model="block.description" rows="2" maxlength="80" placeholder="简要说明板块用途（选填，最多 80 字）" />
      </label>
      <div class="cle-row">
        <label v-if="block.surface === 'experts'" class="cle-field cle-grow">适用范围
          <select v-model="block.scope">
            <option value="both">专家与专家团</option><option value="agent">仅专家</option><option value="team">仅专家团</option>
          </select>
        </label>
        <template v-if="block.kind === 'scene' || block.kind === 'feature'">
          <label class="cle-field">首屏数量<input v-model.number="block.limit" type="number" min="1" max="24" /></label>
          <div class="cle-field">封面
            <span class="cle-row cle-colors">
              <button v-for="(name, key) in covers" :key="key" :title="name" :class="'cle-cover ' + key"
                :aria-label="name" :aria-pressed="block.cover === key" @click="block.cover = key" />
            </span>
          </div>
        </template>
      </div>
      <details class="cle-more">
        <summary>定时与可见范围<span v-if="block.starts_at || block.ends_at"> · 已定时</span>
          <span v-if="block.group_ids.length"> · {{ block.group_ids.length }} 个分组</span></summary>
        <div class="cle-row">
          <label class="cle-field cle-grow">开始时间（北京时间）
            <input type="datetime-local" :value="timeInput(block.starts_at)" @change="setTime($event, 'starts_at')" />
          </label>
          <label class="cle-field cle-grow">结束时间（北京时间）
            <input type="datetime-local" :value="timeInput(block.ends_at)" @change="setTime($event, 'ends_at')" />
          </label>
        </div>
        <p>不选分组时对所有有权成员显示。选中后，仅所选分组的成员可看到此板块，原有资源权限保持不变。</p>
        <div class="cle-row">
          <label v-for="g in state.groups" :key="g.id" class="cle-check"><input v-model="block.group_ids" type="checkbox" :value="g.id" />{{ g.name }}</label>
          <label v-for="id in staleGroups" :key="id" class="cle-check cle-warning"><input v-model="block.group_ids" type="checkbox" :value="id" />失效分组 {{ id }}</label>
          <small v-if="!state.groups.length">暂无可选组织分组</small>
        </div>
      </details>
      <template v-if="block.kind === 'source'">
        <label class="cle-field">SkillHub 来源分类
          <select v-model="block.source_key">
            <option value="">请选择上游分类</option>
            <option v-if="block.source_key && !sources.some(s => s.key === block.source_key)" :value="block.source_key">{{ block.source_key }}（待核实）</option>
            <option v-for="s in sources" :key="s.key" :value="s.key">{{ s.name }} · {{ s.key }}</option>
          </select>
        </label>
        <div v-if="sourceError" class="cle-warning">{{ sourceError }} <button class="cle-link" @click="emit('refreshSources')">重试</button></div>
        <p>保留来源的分页和搜索。可单独修改上方的板块名称。</p>
      </template>
      <template v-else>
        <details v-if="!hub" class="cle-more">
          <summary>按条件自动收录 · {{ automatic.length }} 项
            <span v-if="block.excluded_ids.length">（已排除 {{ block.excluded_ids.length }} 项）</span>
          </summary>
          <p>至少选择一个条件，自动加入满足所有条件的内容。手选内容优先。</p>
          <div class="cle-row">
            <label class="cle-field cle-grow">原分类
              <select v-model="block.rule.category">
                <option value="">不限</option>
                <option v-if="block.rule.category && !categories.includes(block.rule.category)" :value="block.rule.category">{{ block.rule.category }}（无匹配）</option>
                <option v-for="name in categories" :key="name">{{ name }}</option>
              </select>
            </label>
            <label v-if="tags.length || block.rule.tag" class="cle-field cle-grow">标签
              <select v-model="block.rule.tag">
                <option value="">不限</option>
                <option v-if="block.rule.tag && !tags.includes(block.rule.tag)" :value="block.rule.tag">{{ block.rule.tag }}（无匹配）</option>
                <option v-for="name in tags" :key="name">{{ name }}</option>
              </select>
            </label>
            <label v-if="stages.length || block.rule.stage" class="cle-field cle-grow">技能阶段
              <select v-model="block.rule.stage">
                <option value="">不限</option>
                <option v-if="block.rule.stage && !stages.includes(block.rule.stage)" :value="block.rule.stage">{{ block.rule.stage }}（无匹配）</option>
                <option v-for="name in stages" :key="name">{{ name }}</option>
              </select>
            </label>
          </div>
          <div v-for="row in automatic" :key="row.id" class="cle-row cle-match">
            <span class="cle-grow">{{ row.name }}</span>
            <button class="cle-link" @click="add([row])">转为手选</button>
            <button class="cle-link" @click="block.excluded_ids.push(row.id)">排除</button>
          </div>
          <div v-for="(id, i) in block.excluded_ids" :key="id" class="cle-row cle-match">
            <small class="cle-grow">已排除 · {{ byId.get(id)?.name || id }}</small>
            <button class="cle-link" @click="block.excluded_ids.splice(i, 1)">取消排除</button>
          </div>
        </details>
        <div class="cle-row">
          <h4 class="cle-grow">手选内容 · {{ block.items.length }}</h4>
          <button class="cle-btn" :disabled="block.items.length >= itemLimit(block)" @click="picker = true"><Plus :size="15" />添加内容</button>
        </div>
        <div v-if="checked.length" class="cle-row cle-batch">
          已选 {{ checked.length }} 项
          <select v-if="targets.length" v-model="targetId" class="cle-grow" aria-label="目标板块">
            <option value="">选择目标板块</option>
            <option v-for="b in targets" :key="b.id" :value="b.id">{{ b.title }} · {{ kindNames[b.kind] }}</option>
          </select>
          <template v-if="targets.length">
            <button class="cle-link" :disabled="!target" @click="transfer(false)">复制到</button>
            <button class="cle-link" :disabled="!target" @click="transfer(true)">移动到</button>
          </template>
          <button class="cle-link" @click="remove(selected)">移出</button>
        </div>
        <div v-if="!block.items.length" class="cle-empty">{{ automatic.length ? '可继续手动添加和置顶。' : '添加内容后即可预览。空板块自动隐藏。' }}</div>
        <div v-for="(item, i) in orderedItems" :key="item.id" class="cle-entry">
          <div class="cle-row">
            <input v-model="selected" type="checkbox" :value="item.id" :aria-label="'选择' + (byId.get(item.id)?.name || item.id)" />
            <strong class="cle-grow">{{ byId.get(item.id)?.name || item.id }}</strong>
            <small v-if="byId.has(item.id)">{{ typeNames[byId.get(item.id)!.type] }}</small>
            <div class="cle-actions">
              <button class="cle-icon" :aria-pressed="item.pinned" :aria-label="item.pinned ? '取消置顶' : '置顶'" :title="item.pinned ? '取消置顶' : '置顶'" @click="item.pinned = !item.pinned"><Pin :size="15" /></button>
              <button class="cle-icon" aria-label="上移内容" :disabled="orderedItems[i-1]?.pinned !== item.pinned" @click="shift(block.items, orderedItems, item, -1)"><ArrowUp :size="15" /></button>
              <button class="cle-icon" aria-label="下移内容" :disabled="orderedItems[i+1]?.pinned !== item.pinned" @click="shift(block.items, orderedItems, item, 1)"><ArrowDown :size="15" /></button>
              <button class="cle-icon" aria-label="移出内容" title="从此板块移出" @click="remove([item.id])"><X :size="15" /></button>
            </div>
          </div>
          <small v-if="!hub && (!byId.has(item.id) || !fits(block, byId.get(item.id)!))" class="cle-warning">资源不可用或类型不符，请核对范围或移出。</small>
          <small v-if="references(item.id)" class="cle-truncate" :title="references(item.id)">同时归入 {{ references(item.id) }}</small>
          <input v-model="item.note" maxlength="60" :aria-label="'推荐语 ' + (byId.get(item.id)?.name || item.id)" placeholder="添加推荐语（选填，最多 60 字）" />
        </div>
        <RouterLink v-if="['experts', 'recommended'].includes(block.surface)" class="cle-link"
          :to="{ path: '/admin/agents-skills', query: { tab: block.surface === 'experts' ? 'agents' : 'skills' } }">管理原资源 →</RouterLink>
      </template>
    </div>
    <CatalogContentPicker v-if="picker" :block="block" :layout="layout" :candidates="candidates" :sources="sources"
      @close="picker = false" @add="add" />
  </section>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { NAlert, NButton, NSpin, useMessage } from 'naive-ui'
import { Layers } from 'lucide-vue-next'
import { addSkillSuite, removeSkillSuite, setSuiteEnabled, type SkillSuite } from '../api/skillMarket'
import { marketVersion } from '../lib/skillPresentation'
import SkillCatalogCard from './SkillCatalogCard.vue'
import SkillDescription from './SkillDescription.vue'
import SkillDetailDialog from './SkillDetailDialog.vue'
import SkillIcon from './SkillIcon.vue'
import CatalogCategories from './CatalogCategories.vue'
import CatalogHighlights from './CatalogHighlights.vue'
import { projectLayout } from '../lib/catalogLayout'
import type { MemberLayout } from '../api/catalogLayouts'

const props = defineProps<{ suites: SkillSuite[]; search: string; mine?: boolean; loading?: boolean; error?: string;
  layout?: MemberLayout; editable?: boolean }>()
const category = defineModel<string>('category', { required: true })
const emit = defineEmits<{ changed: [SkillSuite]; openSkill: [string]; retry: [] }>()
type SuiteAction = 'add' | 'toggle' | 'remove'
const chosenId = ref<string | null>(null), pending = ref<SuiteAction | null>(null), operationError = ref('')
const selected = computed(() => props.suites.find(item => item.id === chosenId.value))
const sources = computed(() => [...new Set(props.suites.filter(item => item.available).map(item => item.source))])
const source = ref('')
const groups = computed(() => projectLayout(props.layout, 'suites', props.suites.filter(item => item.available)))
const current = computed(() => groups.value.categories.find(item => item.id === category.value))
watch([() => props.loading, current, category], () => {
  if (!props.mine && !props.loading && category.value && !current.value) category.value = ''
}, { immediate: true })
const toast = useMessage()
const unavailableMessage = '套件成员已下架或超出当前账号权限。'
const items = computed(() => {
  const keyword = props.search.trim().toLocaleLowerCase()
  return (current.value?.entries || props.suites).filter(item => {
    if (props.mine ? !item.installed : !item.available || (source.value && item.source !== source.value)) return false
    if (!keyword || item.name.toLocaleLowerCase().includes(keyword)) return true
    return item.available && [item.description, item.source, ...item.skills.map(skill => skill.name)]
      .some(value => value.toLocaleLowerCase().includes(keyword))
  })
})

function suiteMeta(item: SkillSuite) {
  if (!item.available) return '已添加套件'
  return [item.source, marketVersion(item.version)].filter(Boolean).join(' · ')
}
function memberMode(skill: SkillSuite['skills'][number]) {
  if (!skill.chat_available) return '仅查看详情'
  const ask = skill.usage_modes?.includes('ask'), plan = skill.usage_modes?.includes('plan')
  if (ask && plan) return '对话、规划'
  return ask ? '仅对话' : plan ? '仅规划任务' : '仅查看详情'
}
function open(item: SkillSuite) { chosenId.value = item.id; operationError.value = '' }
function close() { if (!pending.value) chosenId.value = null }

async function apply(action: SuiteAction) {
  const item = selected.value
  if (!item || pending.value) return
  pending.value = action; operationError.value = ''
  try {
    if (action === 'remove') {
      await removeSkillSuite(item.id)
      emit('changed', { ...item, installed: false, enabled: false })
      toast.success('套件已移除')
      chosenId.value = null
    } else {
      const state = action === 'add' ? await addSkillSuite(item.id) : await setSuiteEnabled(item.id, !item.enabled)
      emit('changed', { ...item, installed: true, enabled: state.enabled })
      toast.success(action === 'add' ? '套件已添加' : state.enabled ? '套件已启用' : '套件已停用')
    }
  } catch (e) { operationError.value = (e as Error).message }
  finally { pending.value = null }
}
</script>

<template>
  <section v-if="!mine || items.length || error" :aria-label="mine ? '已添加套件' : '套件市场'" class="skill-suite-section">
    <h2 v-if="mine" class="skill-market-heading">已添加套件</h2>
    <template v-else>
      <CatalogHighlights v-if="!search.trim() && !loading && !error" :groups="groups.highlights" @open="open">
        <template #icon="{ item }"><SkillIcon :name="item.name" suite /></template>
      </CatalogHighlights>
      <div v-if="sources.length > 1" class="skill-market-filters">
        <label class="catalog-sort">市场源<select v-model="source" aria-label="套件市场源"><option value="">全部</option><option v-for="item in sources" :key="item">{{ item }}</option></select></label>
      </div>
      <CatalogCategories v-if="groups.categories.length || editable" v-model="category" :options="groups.categories"
        label="套件分类" surface="suites" :editable="editable" :custom="layout?.custom" />
    </template>
    <p v-if="error" class="agent-error" role="alert">{{ error }} <NButton text @click="emit('retry')">重试</NButton></p>
    <NSpin v-else :show="!!loading">
      <div class="capability-grid">
        <SkillCatalogCard v-for="item in items" :key="item.id" suite :name="item.name" :subtitle="suiteMeta(item)"
          :label="`查看套件 ${item.name}`" :note="current?.notes.get(item.id)" @open="open(item)"
          :description="item.available ? item.description.trim() || item.skills.map(skill => skill.name).join('、') : unavailableMessage">
          <template #footer>
            <span v-if="item.available"><Layers :size="14" aria-hidden="true" />{{ item.skills.length }} 项技能</span>
            <span v-if="!item.available" class="suite-unavailable">不可用</span>
            <span v-else-if="item.installed" class="suite-state" :class="{ enabled: item.enabled }">{{ item.enabled ? '已启用' : '已停用' }}</span>
          </template>
        </SkillCatalogCard>
      </div>
      <div v-if="!mine && !loading && !items.length" class="catalog-no-results">{{ search || source ? '没有找到匹配的套件' : '暂无可用套件' }}
        <NButton v-if="current || source" @click="category = ''; source = ''">{{ search ? '在全部中搜索' : '查看全部套件' }}</NButton>
      </div>
    </NSpin>

    <SkillDetailDialog v-if="selected" :open="!!chosenId" suite :name="selected.name" :locked="!!pending"
      close-label="关闭套件详情" @update:open="value => { if (!value) close() }">
      <template #actions>
        <template v-if="selected.installed">
          <NButton v-if="selected.available" type="primary" :loading="pending === 'toggle'" :disabled="!!pending"
            @click="apply('toggle')">{{ selected.enabled ? '停用套件' : '启用套件' }}</NButton>
          <NButton :loading="pending === 'remove'" :disabled="!!pending" @click="apply('remove')">移除套件</NButton>
        </template>
        <NButton v-else-if="selected.available" type="primary" :loading="pending === 'add'" @click="apply('add')">添加套件</NButton>
      </template>
      <NAlert v-if="operationError" type="error" role="alert">{{ operationError }}</NAlert>
      <NAlert v-if="!selected.available" type="warning">{{ unavailableMessage }}</NAlert>
      <template v-else>
        <SkillDescription :text="selected.description" />
        <div class="suite-summary">
          <strong>套件成员（{{ selected.skills.length }}）</strong>
          <span v-if="selected.source || selected.version" class="skill-market-meta">{{ suiteMeta(selected) }}</span>
        </div>
        <ul class="skill-suite-members" aria-label="套件成员">
          <li v-for="skill in selected.skills" :key="skill.id">
            <button type="button" :disabled="!!pending || (mine && !selected.enabled)" @click="close(); emit('openSkill', skill.id)">{{ skill.name }}</button>
            <span>{{ memberMode(skill) }}</span>
          </li>
        </ul>
      </template>
    </SkillDetailDialog>
  </section>
</template>

<style scoped>
.suite-state { margin-inline-start:auto; }
.suite-state.enabled { color:var(--success); }
.suite-unavailable { color:var(--warning); }
.suite-summary { display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:6px; }
.skill-market-meta { overflow-wrap:anywhere; }
.skill-suite-members { min-width:0; list-style:none; padding:0; margin:0; }
.skill-suite-members li { display:grid; grid-template-columns:minmax(0,1fr) auto; align-items:center; gap:10px; padding:6px 0; }
.skill-suite-members button {
  min-width:0; max-width:100%; justify-self:start; padding:5px 0; border:0; background:none;
  font:inherit; text-align:left; white-space:normal; overflow-wrap:anywhere; color:var(--accent); cursor:pointer;
}
.skill-suite-members button:hover:not(:disabled) { text-decoration:underline; }
.skill-suite-members button:focus-visible { outline:2px solid var(--focus-ring); outline-offset:2px; }
.skill-suite-members button:disabled { cursor:not-allowed; color:var(--text-muted); }
</style>

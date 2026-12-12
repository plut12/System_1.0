<script setup lang="ts">
import { computed, ref } from 'vue'
import { NAlert, NButton, NModal, NSpin, useMessage } from 'naive-ui'
import { Package } from 'lucide-vue-next'
import { addSkillSuite, removeSkillSuite, setSuiteEnabled, type SkillSuite } from '../api/skillMarket'

const props = defineProps<{ suites: SkillSuite[]; search: string; mine?: boolean; loading?: boolean; error?: string }>()
const emit = defineEmits<{ changed: [SkillSuite]; openSkill: [string]; retry: [] }>()
const chosenId = ref<string | null>(null), pending = ref(false), operationError = ref('')
const selected = computed(() => props.suites.find(item => item.id === chosenId.value))
const sources = computed(() => [...new Set(props.suites.filter(item => item.available).map(item => item.source))])
const source = ref('')
const toast = useMessage()
const items = computed(() => {
  const keyword = props.search.trim().toLocaleLowerCase()
  return props.suites.filter(item => (props.mine ? item.installed : item.available && (!source.value || item.source === source.value))
    && [item.name, item.description, item.source, ...item.skills.map(skill => skill.name)].some(value => value.toLocaleLowerCase().includes(keyword)))
})

function open(item: SkillSuite) { chosenId.value = item.id; operationError.value = '' }
function close() { if (!pending.value) chosenId.value = null }

async function apply(action: 'add' | 'toggle' | 'remove') {
  const item = selected.value
  if (!item || pending.value) return
  pending.value = true; operationError.value = ''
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
  finally { pending.value = false }
}
</script>

<template>
  <section v-if="!mine || items.length || error" :aria-label="mine ? '已添加套件' : '套件市场'" class="skill-suite-section">
    <h2 v-if="mine" class="skill-market-heading">已添加套件</h2>
    <div v-else-if="sources.length > 1" class="skill-market-filters">
      <label class="catalog-sort">市场源<select v-model="source" aria-label="套件市场源"><option value="">全部</option><option v-for="item in sources" :key="item">{{ item }}</option></select></label>
    </div>
    <p v-if="error" class="agent-error" role="alert">{{ error }} <NButton text @click="emit('retry')">重试</NButton></p>
    <NSpin v-else :show="!!loading">
      <div class="capability-grid">
        <article v-for="item in items" :key="item.id" class="capability-tile capability-skills catalog-detail-tile">
          <button type="button" class="catalog-detail-card" aria-haspopup="dialog" :aria-label="`查看套件 ${item.name}`" @click="open(item)">
            <span class="catalog-detail-heading">
              <span class="capability-avatar"><Package :size="23" /></span>
              <span class="capability-card-copy"><strong :title="item.name">{{ item.name }}</strong><span class="capability-card-description">{{ item.description || item.skills.map(skill => skill.name).join('、') }}</span></span>
            </span>
            <span class="catalog-card-footer"><span>{{ item.source }}<template v-if="item.available"> · {{ item.skills.length }} 项技能</template></span><span v-if="item.installed">{{ item.available && item.enabled ? '已启用' : '已停用' }}</span></span>
          </button>
        </article>
      </div>
      <div v-if="!mine && !loading && !items.length" class="catalog-no-results">{{ search ? '没有找到匹配的套件' : '暂无可用套件' }}</div>
    </NSpin>

    <NModal v-if="selected" :show="!!chosenId" preset="card" :title="selected.name" class="agent-detail-modal"
      :aria-label="selected.name" :style="{ width: '640px', maxWidth: 'calc(100vw - 28px)' }" :closable="!pending"
      :mask-closable="!pending" :close-on-esc="!pending" @update:show="value => { if (!value) close() }">
      <div class="skill-market-detail">
        <span v-if="selected.source" class="skill-market-meta">{{ selected.source }}<template v-if="selected.version"> · v{{ selected.version }}</template></span>
        <p v-if="selected.description">{{ selected.description }}</p>
        <p v-if="!selected.available">套件成员已下架或超出当前账号权限。</p>
        <ul v-else class="skill-suite-members">
          <li v-for="skill in selected.skills" :key="skill.id">
            <NButton text :disabled="pending || (mine && !selected.enabled)" @click="close(); emit('openSkill', skill.id)">{{ skill.name }}</NButton>
            <span>{{ skill.usage_modes?.includes('ask') ? '对话' : skill.usage_modes?.includes('plan') ? '规划任务' : '查看详情' }}</span>
          </li>
        </ul>
        <NAlert v-if="operationError" type="error" role="alert">{{ operationError }}</NAlert>
        <div class="skill-market-actions">
          <template v-if="selected.installed">
            <NButton :disabled="pending" @click="apply('remove')">移除套件</NButton>
            <NButton v-if="selected.available" type="primary" :loading="pending" @click="apply('toggle')">{{ selected.enabled ? '停用套件' : '启用套件' }}</NButton>
          </template>
          <NButton v-else type="primary" :loading="pending" @click="apply('add')">添加套件</NButton>
        </div>
      </div>
    </NModal>
  </section>
</template>

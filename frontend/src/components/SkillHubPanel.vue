<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { NAlert, NButton, NModal, NSpin, useMessage } from 'naive-ui'
import { Download, Globe2, Star } from 'lucide-vue-next'
import { hubCategories, hubDetail, hubSkills, importHubSkill, previewHubSkill, type HubLocalSkill, type HubPreview, type HubSkill } from '../api/skillMarket'
import { addToLibrary } from '../api/capabilityLibrary'

const props = defineProps<{ search: string; active: boolean; canImport: boolean }>()
const emit = defineEmits<{ manage: [key: string]; changed: []; openSkill: [id: string]; total: [number | null] }>()
const toast = useMessage()
const categories = ref<{ key: string; name: string }[]>([])
const category = ref(''), sort = ref('score'), page = ref(1), total = ref(0)
const items = ref<HubSkill[]>([]), loading = ref(false), error = ref(''), retry = ref(0)
const selected = ref<HubSkill | null>(null), showing = ref(false), detailLoading = ref(false)
const operationError = ref(''), previewing = ref(false), saving = ref(false)
const detailReady = ref(false)
const preview = ref<HubPreview | null>(null)
const installReady = computed(() => preview.value && !preview.value.installation_blocker
  && !preview.value.update_target && !preview.value.source_match && !preview.value.package.conflict)
const canPreview = computed(() => props.canImport && selected.value?.version &&
  (!selected.value.local || selected.value.version !== selected.value.local.imported_version))
let detailRequest: AbortController | undefined
const pages = computed(() => Math.max(1, Math.ceil(total.value / 24)))
const ambiguousSlugs = computed(() => {
  const seen = new Set<string>(), repeated = new Set<string>()
  for (const item of items.value) {
    if (seen.has(item.slug)) repeated.add(item.slug)
    seen.add(item.slug)
  }
  return repeated
})
const number = new Intl.NumberFormat('zh-CN')

function localLabel(local: HubLocalSkill) {
  if (local.status === 'draft') return local.blocker ? '已导入 · 待接入运行能力' : '已导入 · 待发布'
  if (local.status === 'hidden') return '组织已隐藏'
  if (local.status === 'disabled') return '组织已停用'
  return local.added ? '已添加' : '组织已发布'
}

function updateLocal(slug: string, local: HubLocalSkill | null) {
  items.value = items.value.map(item => item.slug === slug ? { ...item, local } : item)
  if (selected.value?.slug === slug) selected.value = { ...selected.value, local }
}

watch(() => props.active, async active => {
  if (active && !categories.value.length) {
    try { categories.value = (await hubCategories()).items } catch { /* The directory is usable with all categories. */ }
  }
}, { immediate: true })
watch([() => props.search, category, sort], () => { page.value = 1 }, { flush: 'sync' })
watch([() => props.search, () => props.active, category, sort, page, retry], (_values, _prior, cleanup) => {
  const q = props.search.trim().slice(0, 100)
  if (!props.active && !q) { emit('total', null); return }
  const request = new AbortController()
  error.value = ''; loading.value = true; emit('total', null)
  const timer = setTimeout(async () => {
    try {
      const result = await hubSkills(q, props.active ? category.value : '', sort.value, props.active ? page.value : 1, request.signal)
      if (!request.signal.aborted) { items.value = result.items; total.value = result.total; emit('total', result.total) }
    } catch (e) {
      if (!request.signal.aborted) { items.value = []; total.value = 0; error.value = (e as Error).message }
    } finally { if (!request.signal.aborted) loading.value = false }
  }, q ? 250 : 0)
  cleanup(() => { clearTimeout(timer); request.abort() })
}, { immediate: true })

async function open(item: HubSkill) {
  detailRequest?.abort()
  const request = new AbortController(); detailRequest = request
  selected.value = item; showing.value = true; operationError.value = ''; detailReady.value = false
  preview.value = null; detailLoading.value = true
  try {
    const detail = await hubDetail(item.slug, request.signal)
    if (request.signal.aborted) return
    if (item.author && detail.author && item.author !== detail.author) {
      selected.value = { ...item, local: null }
      operationError.value = 'SkillHub 对此标识返回了另一发布者的详情，请选择发布者匹配的条目。'
      return
    }
    selected.value = detail
    updateLocal(item.slug, detail.local)
    detailReady.value = true
  } catch (e) { if (!request.signal.aborted) operationError.value = (e as Error).message }
  finally { if (!request.signal.aborted) detailLoading.value = false }
}

function close() {
  if (saving.value) return
  showing.value = false
  detailRequest?.abort()
  previewing.value = false
}

async function prepare() {
  const item = selected.value, request = detailRequest
  if (!item?.version || !request) return
  preview.value = null; previewing.value = true; operationError.value = ''
  try {
    const result = await previewHubSkill(item.slug, item.version, request.signal)
    if (!request.signal.aborted) preview.value = result
  } catch (e) { if (!request.signal.aborted) operationError.value = (e as Error).message }
  finally { if (!request.signal.aborted) previewing.value = false }
}

async function confirm(install: boolean) {
  const item = selected.value, report = preview.value
  if (!item || !report || saving.value) return
  saving.value = true; operationError.value = ''
  try {
    const result = await importHubSkill(item.slug, item.version, report, install)
    updateLocal(item.slug, result.local)
    preview.value = null
    emit('changed')
    retry.value++
    toast.success(install ? '技能已发布并添加' : result.reused ? '组织中已有此技能包' : '技能草稿已导入')
  } catch (e) { operationError.value = (e as Error).message }
  finally { saving.value = false }
}

async function addPublished() {
  const item = selected.value, local = item?.local
  if (!item || local?.status !== 'available' || local.added || saving.value) return
  saving.value = true; operationError.value = ''
  try {
    await addToLibrary('skills', local.skill_id)
    updateLocal(item.slug, { ...local, added: true })
    emit('changed')
    retry.value++
    toast.success('已添加到个人列表')
  } catch (e) { operationError.value = (e as Error).message }
  finally { saving.value = false }
}

onBeforeUnmount(() => detailRequest?.abort())
</script>

<template>
  <section v-show="active" aria-label="SkillHub 社区技能">
    <div class="skill-market-filters">
      <label class="catalog-sort">分类
        <select v-model="category" aria-label="SkillHub 分类">
          <option value="">全部</option>
          <option v-for="item in categories" :key="item.key" :value="item.key">{{ item.name }}</option>
        </select>
      </label>
      <label class="catalog-sort">排序
        <select v-model="sort" aria-label="SkillHub 排序"><option value="score">综合</option><option value="downloads">下载量</option><option value="stars">收藏</option><option value="updated_at">最新</option></select>
      </label>
    </div>
    <p v-if="error" class="agent-error" role="alert">{{ error }} <NButton text @click="retry++">重试</NButton></p>
    <NSpin v-else :show="loading" :aria-busy="loading">
      <div class="capability-grid">
        <article v-for="item in items" :key="JSON.stringify([item.slug, item.author, item.version])" class="capability-tile capability-skills catalog-detail-tile">
          <button type="button" class="catalog-detail-card" aria-haspopup="dialog" :aria-label="`查看 ${item.name}`" @click="open(item)">
            <span class="catalog-detail-heading">
              <span class="capability-avatar"><Globe2 :size="23" /></span>
              <span class="capability-card-copy"><strong :title="item.name">{{ item.name }}</strong><span class="capability-card-description">{{ item.description }}</span></span>
            </span>
            <span class="catalog-card-tags"><span v-if="item.local && !ambiguousSlugs.has(item.slug)">{{ localLabel(item.local) }}</span><span v-if="item.paid">付费</span><span v-if="item.requires_api_key">需要 API Key</span><span v-if="item.author">{{ item.author }}</span></span>
            <span class="catalog-card-footer"><span><Download :size="13" /> {{ number.format(item.downloads) }} 次下载</span><span><Star :size="13" /> {{ number.format(item.stars) }} 次收藏</span></span>
          </button>
        </article>
      </div>
      <div v-if="!loading && !items.length" class="catalog-no-results">没有找到匹配的 SkillHub 技能</div>
    </NSpin>
    <div v-if="!error && pages > 1" class="skill-market-pages">
      <NButton size="small" :disabled="page <= 1 || loading" @click="page--">上一页</NButton>
      <span>第 {{ page }} / {{ pages }} 页</span>
      <NButton size="small" :disabled="page >= pages || loading" @click="page++">下一页</NButton>
    </div>

    <NModal v-if="selected" :show="showing" preset="card" :title="selected.name" class="agent-detail-modal"
      :aria-label="selected.name" :style="{ width: '680px', maxWidth: 'calc(100vw - 28px)' }" :closable="!saving"
      :mask-closable="!saving" :close-on-esc="!saving" @update:show="value => { if (!value) close() }">
      <div class="skill-market-detail">
        <span class="skill-market-meta">SkillHub · {{ selected.author || selected.slug }}<template v-if="selected.version"> · v{{ selected.version }}</template></span>
        <p>{{ selected.description }}</p>
        <p v-if="selected.changelog"><strong>本版更新</strong> {{ selected.changelog }}</p>
        <div v-if="selected.local" role="status" class="skill-market-preview">
          <strong>{{ localLabel(selected.local) }}</strong>
          <p>已导入 v{{ selected.local.imported_version }}<template v-if="selected.local.release_no"> · 当前发布 v{{ selected.local.release_no }}<template v-if="selected.local.published_version">（来源 v{{ selected.local.published_version }}）</template></template></p>
          <p v-if="selected.local.has_draft_update">有待发布的修订</p>
          <p v-if="selected.local.blocker">{{ selected.local.blocker }}</p>
        </div>
        <NAlert v-if="selected.paid || selected.requires_api_key" type="info">{{ selected.paid ? '该技能在 SkillHub 标记为付费。' : '' }}{{ selected.requires_api_key ? '使用该技能可能需要服务方的 API Key。' : '' }}</NAlert>
        <NAlert v-if="operationError" type="error" role="alert">{{ operationError }}</NAlert>
        <section v-if="preview" class="skill-market-preview" aria-label="归档预览">
          <strong>{{ preview.skills[0]?.name || preview.package.name }} · {{ preview.package.file_count }} 个文件</strong>
          <code :title="preview.package.sha256">SHA-256 {{ preview.package.sha256 }}</code>
          <p v-if="preview.update_target">将为已有技能保存新草稿，发布前仍使用当前发布版。</p>
          <p v-else-if="preview.source_match?.same_archive">组织已有此归档，再次导入会复用原记录。</p>
          <p v-if="preview.installation_blocker">{{ preview.installation_blocker }}</p>
          <p v-else-if="installReady">安装将发布并启用组织技能，并加入你的个人列表。</p>
          <ul v-if="preview.blockers.length || preview.warnings.length"><li v-for="warning in [...preview.blockers, ...preview.warnings]" :key="warning">{{ warning }}</li></ul>
        </section>
        <p v-if="!selected.local && !canImport">组织管理员可导入这项技能。</p>
        <div v-if="detailReady" class="skill-market-actions">
          <a :href="`https://www.skillhub.cn/skills/${encodeURIComponent(selected.slug)}`" target="_blank" rel="noopener noreferrer">在 SkillHub 查看</a>
          <template v-if="preview">
            <NButton :disabled="saving" @click="confirm(false)">{{ installReady ? '仅导入草稿' : '确认导入草稿' }}</NButton>
            <NButton v-if="installReady" type="primary" :loading="saving" @click="confirm(true)">发布并添加</NButton>
          </template>
          <template v-else>
            <NButton v-if="selected.local && canImport" @click="close(); emit('manage', selected.local.key)">前往技能管理</NButton>
            <NButton v-if="selected.local?.status === 'available' && !selected.local.added" type="primary" :loading="saving" @click="addPublished">添加到个人列表</NButton>
            <NButton v-else-if="selected.local?.status === 'available'" type="primary" @click="close(); emit('openSkill', selected.local.skill_id)">查看已添加技能</NButton>
            <NButton v-if="canPreview" :type="selected.local ? 'default' : 'primary'" :disabled="detailLoading || saving" :loading="previewing" @click="prepare">{{ selected.local ? '预览市场归档' : '预览归档' }}</NButton>
          </template>
        </div>
      </div>
    </NModal>
  </section>
</template>

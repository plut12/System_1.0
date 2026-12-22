<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { NAlert, NButton, NSpin, useMessage } from 'naive-ui'
import { Download, ExternalLink, PackageOpen, Star } from 'lucide-vue-next'
import { hubCategories, hubDetail, hubSkills, hubTopicSkills, importHubSkill, previewHubSkill, type HubLocalSkill, type HubPreview, type HubSkill } from '../api/skillMarket'
import type { MemberLayout } from '../api/catalogLayouts'
import { ApiError } from '../api/client'
import { hubOptions } from '../lib/catalogLayout'
import CatalogCategories from './CatalogCategories.vue'
import { addToLibrary } from '../api/capabilityLibrary'
import { marketVersion, releaseNotes, skillCount } from '../lib/skillPresentation'
import SkillCatalogCard from './SkillCatalogCard.vue'
import SkillDetailDialog from './SkillDetailDialog.vue'
import SkillDescription from './SkillDescription.vue'

const props = defineProps<{ search: string; active: boolean; canImport: boolean; layout?: MemberLayout }>()
const emit = defineEmits<{ manage: [key: string]; changed: []; openSkill: [id: string]; total: [number | null]; refreshLayout: [] }>()
const toast = useMessage()
const categories = ref<{ key: string; name: string }[]>([])
const category = defineModel<string>('category', { required: true })
const options = computed(() => hubOptions(props.layout))
const selectedBlock = computed(() => options.value.find(option => option.id === category.value))
const sort = ref('score'), page = ref(1), total = ref(0), unavailable = ref<string[]>([])
const topicNotes = computed(() => new Map(selectedBlock.value?.items.map(item => [item.id, item.note])))
const items = ref<HubSkill[]>([]), loading = ref(false), error = ref(''), retry = ref(0)
const selected = ref<HubSkill | null>(null), showing = ref(false), detailLoading = ref(false)
const operationError = ref(''), previewing = ref(false), saving = ref(false)
const detailReady = ref(false)
const preview = ref<HubPreview | null>(null)
const previewSection = ref<HTMLElement>()
const notes = computed(() => releaseNotes(selected.value?.changelog))
const conflict = computed(() => {
  const report = preview.value
  if (report?.source_match?.same_archive) return ''
  if (report?.package.conflict) return '组织中已有同名但内容不同的归档，暂时无法导入。'
  if (report?.source_match && !report.update_target) return '该来源已关联其他版本，请在技能管理中核对后再升级。'
  return ''
})
const installReady = computed(() => preview.value && !conflict.value && !preview.value.installation_blocker
  && !preview.value.blockers.length && !preview.value.update_target && !preview.value.source_match)
const canPreview = computed(() => detailReady.value && props.canImport && selected.value?.version &&
  (!selected.value.local || selected.value.version !== selected.value.local.imported_version))
let detailRequest: AbortController | undefined
const pages = computed(() => Math.max(1, Math.ceil(total.value / 24)))
function duplicates(field: 'name' | 'slug') {
  const seen = new Set<string>(), repeated = new Set<string>()
  for (const item of items.value) {
    if (seen.has(item[field])) repeated.add(item[field])
    seen.add(item[field])
  }
  return repeated
}
const ambiguousSlugs = computed(() => duplicates('slug'))
const duplicateNames = computed(() => duplicates('name'))

function categoryName(item: HubSkill) {
  return options.value.find(row => row.kind === 'source' && row.source_key === item.category)?.title
    || categories.value.find(row => row.key === item.category)?.name || item.category || 'SkillHub'
}

function localLabel(local: HubLocalSkill) {
  if (local.status === 'draft') return local.blocker ? '已导入 · 待接入运行能力' : '已导入 · 待发布'
  if (local.status === 'hidden') return '组织已隐藏'
  if (local.status === 'disabled') return '组织已停用'
  return local.added ? '已添加' : '组织已发布'
}

function organizationBadge(local: HubLocalSkill, market: string) {
  const label = localLabel(local)
  if (local.status === 'available' && local.published_version && market !== local.published_version) {
    return label + ' · 来源 ' + marketVersion(local.published_version)
  }
  return label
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
watch([() => props.search, category, sort, () => props.active], () => { page.value = 1 }, { flush: 'sync' })
watch([() => props.search, () => props.active, category, sort, page, retry, () => props.layout], (_values, _prior, cleanup) => {
  const q = props.search.trim().slice(0, 100)
  // 仅在用户选中社区市场时向 SkillHub 查询，组织目录内的搜索留在本地。
  if (!props.active) { loading.value = false; emit('total', null); return }
  const request = new AbortController()
  error.value = ''; loading.value = true; unavailable.value = []; emit('total', null)
  const timer = setTimeout(async () => {
    try {
      const block = selectedBlock.value
      const result = block?.kind === 'category'
        ? await hubTopicSkills(block.id, q, sort.value, page.value, request.signal)
        : await hubSkills(q, props.layout?.custom ? block?.source_key || '' : category.value, sort.value, page.value, request.signal)
      if (!request.signal.aborted) {
        unavailable.value = 'unavailable' in result && Array.isArray(result.unavailable) ? result.unavailable : []
        items.value = result.items; total.value = result.total; emit('total', result.total)
      }
    } catch (e) {
      if (request.signal.aborted) return
      items.value = []; total.value = 0
      if (selectedBlock.value && e instanceof ApiError && ['LAYOUT_NOT_FOUND', 'LAYOUT_CHANGED'].includes(e.code)) {
        category.value = ''
        emit('refreshLayout')
        toast.warning('专题已变更，已切换到全部分类。')
      } else error.value = (e as Error).message
    } finally { if (!request.signal.aborted) loading.value = false }
  }, q ? 250 : 0)
  cleanup(() => { clearTimeout(timer); request.abort() })
}, { immediate: true })

async function open(item: HubSkill) {
  detailRequest?.abort()
  const request = new AbortController(); detailRequest = request
  selected.value = { ...item, local: null }; showing.value = true; operationError.value = ''; detailReady.value = false
  preview.value = null; detailLoading.value = true
  try {
    const detail = await hubDetail(item.slug, request.signal)
    if (request.signal.aborted) return
    if (ambiguousSlugs.value.has(item.slug) && (!item.author || !detail.author)) {
      operationError.value = '存在相同标识的技能，无法确认发布者，请核对来源后再试。'
      return
    }
    if (item.author && detail.author && item.author !== detail.author) {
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
  if (!item?.version || !request || !canPreview.value || previewing.value || saving.value) return
  preview.value = null; previewing.value = true; operationError.value = ''
  try {
    const result = await previewHubSkill(item.slug, item.version, request.signal)
    if (request.signal.aborted) return
    preview.value = result
    await nextTick()
    previewSection.value?.focus()
  } catch (e) { if (!request.signal.aborted) operationError.value = (e as Error).message }
  finally { if (!request.signal.aborted) previewing.value = false }
}

async function confirm(install: boolean) {
  const item = selected.value, report = preview.value
  if (!item || !report || saving.value || conflict.value || !canPreview.value || (install && !installReady.value)) return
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
      <label v-if="!layout?.custom" class="catalog-sort">分类
        <select v-model="category" aria-label="SkillHub 分类">
          <option value="">全部</option>
          <option v-for="item in categories" :key="item.key" :value="item.key">{{ item.name }}</option>
        </select>
      </label>
      <label class="catalog-sort">排序
        <select v-model="sort" aria-label="SkillHub 排序"><option value="score">综合</option><option value="downloads">下载量</option><option value="stars">收藏</option><option value="updated_at">最新</option></select>
      </label>
      <RouterLink v-if="canImport && !layout?.custom" to="/admin/catalog-layout?module=skills&surface=hub">编辑分类</RouterLink>
    </div>
    <CatalogCategories v-if="active && layout?.custom" v-model="category" :options="options" label="SkillHub 分类"
      surface="hub" custom :editable="canImport" />
    <p v-if="unavailable.length" role="status">专题中有 {{ unavailable.length }} 项暂不可用（{{ unavailable.join('、') }}）。<NButton text @click="retry++">重试</NButton></p>
    <p v-if="error" class="agent-error" role="alert">{{ error }} <NButton text @click="retry++">重试</NButton></p>
    <NSpin v-else :show="loading" :aria-busy="loading">
      <div class="capability-grid">
        <SkillCatalogCard v-for="item in items" :key="JSON.stringify([item.slug, item.author, item.version])"
          :name="item.name" :label="`查看 ${item.name}`" :category="categoryName(item)" :description="item.description" :note="topicNotes.get(item.slug)"
          :subtitle="[categoryName(item), marketVersion(item.version)].filter(Boolean).join(' · ')" @open="open(item)">
          <template #badges>
            <span v-if="ambiguousSlugs.has(item.slug) || duplicateNames.has(item.name)">{{ item.author ? '发布者 ' + item.author : item.slug }}</span>
            <span v-if="item.local && !ambiguousSlugs.has(item.slug)" :class="item.local.status === 'available' ? 'available' : 'caution'">{{ organizationBadge(item.local, item.version) }}</span>
            <span v-if="item.paid" class="caution">付费</span>
            <span v-if="item.requires_api_key" class="caution">需要 API Key</span>
          </template>
          <template #footer>
            <span :title="`${skillCount(item.downloads, true)} 次下载`"><Download :size="14" aria-hidden="true" />{{ skillCount(item.downloads) }} 下载</span>
            <span :title="`${skillCount(item.stars, true)} 次收藏`"><Star :size="14" aria-hidden="true" />{{ skillCount(item.stars) }} 收藏</span>
          </template>
        </SkillCatalogCard>
      </div>
      <div v-if="!loading && !items.length" class="catalog-no-results">没有找到匹配的 SkillHub 技能
        <NButton v-if="category" @click="category = ''">{{ search ? '在全部中搜索' : '查看全部分类' }}</NButton>
      </div>
    </NSpin>
    <div v-if="!error && pages > 1" class="skill-market-pages">
      <NButton size="small" :disabled="page <= 1 || loading" @click="page--">上一页</NButton>
      <span>第 {{ page }} / {{ pages }} 页</span>
      <NButton size="small" :disabled="page >= pages || loading" @click="page++">下一页</NButton>
    </div>

    <SkillDetailDialog v-if="selected" :open="showing" :name="selected.name" :category="categoryName(selected)"
      :locked="saving" @update:open="value => { if (!value) close() }">
      <template #actions>
        <span v-if="detailLoading" class="skill-market-meta" role="status">正在加载详情…</span>
        <template v-else-if="detailReady">
          <NButton v-if="preview" :disabled="saving" @click="preview = null; operationError = ''">返回技能详情</NButton>
          <template v-else>
            <NButton v-if="selected.local?.status === 'available' && !selected.local.added" type="primary"
              :disabled="previewing" :loading="saving" @click="addPublished">添加到个人列表</NButton>
            <NButton v-else-if="selected.local?.status === 'available'" type="primary" :disabled="previewing"
              @click="close(); emit('openSkill', selected.local.skill_id)">查看已添加技能</NButton>
            <NButton v-if="selected.local && canImport" :disabled="saving || previewing"
              :type="selected.local.status === 'available' ? 'default' : 'primary'"
              @click="close(); emit('manage', selected.local.key)">前往技能管理</NButton>
            <NButton v-if="canPreview" :type="selected.local ? 'default' : 'primary'" :disabled="saving" :loading="previewing" @click="prepare">
              <template #icon><PackageOpen :size="16" /></template>
              {{ selected.local ? '预览市场归档' : '预览归档' }}
            </NButton>
          </template>
          <a class="hub-source" :href="`https://www.skillhub.cn/skills/${encodeURIComponent(selected.slug)}`" target="_blank" rel="noopener noreferrer">
            在 SkillHub 查看<ExternalLink :size="14" aria-hidden="true" />
          </a>
        </template>
        <NButton v-else @click="open(selected)">重新加载详情</NButton>
      </template>

      <NAlert v-if="operationError" type="error" role="alert">{{ operationError }}</NAlert>
      <template v-if="!preview">
        <SkillDescription :text="selected.description || '暂无说明'" />
        <dl class="hub-stats">
          <div><dt>市场版本</dt><dd>{{ marketVersion(selected.version) || '—' }}</dd></div>
          <div>
            <dt>下载量</dt>
            <dd :title="skillCount(selected.downloads, true)">
              <Download :size="16" aria-hidden="true" />
              <span aria-hidden="true">{{ skillCount(selected.downloads) }}</span>
              <span class="catalog-screen-reader">{{ skillCount(selected.downloads, true) }}</span>
            </dd>
          </div>
          <div>
            <dt>收藏量</dt>
            <dd :title="skillCount(selected.stars, true)">
              <Star :size="16" aria-hidden="true" />
              <span aria-hidden="true">{{ skillCount(selected.stars) }}</span>
              <span class="catalog-screen-reader">{{ skillCount(selected.stars, true) }}</span>
            </dd>
          </div>
        </dl>
        <div class="hub-byline">
          <span>SkillHub<template v-if="selected.category"> · {{ categoryName(selected) }}</template></span>
          <span v-if="selected.author">发布者 {{ selected.author }}</span>
          <span v-else>标识 {{ selected.slug }}</span>
        </div>
        <div v-if="selected.local" role="status" class="skill-market-preview">
          <strong>{{ localLabel(selected.local) }}</strong>
          <span>已导入 {{ marketVersion(selected.local.imported_version) }}<template v-if="selected.local.release_no"> · 当前发布 v{{ selected.local.release_no }}<template v-if="selected.local.published_version">（来源 {{ marketVersion(selected.local.published_version) }}）</template></template></span>
          <span v-if="selected.local.has_draft_update">有待发布的修订，当前仍使用已发布版本。</span>
          <span v-if="selected.local.blocker">{{ selected.local.blocker }}</span>
        </div>
        <span v-else-if="detailReady && !canImport" class="hub-note">如需在工作台使用，请联系组织管理员导入。</span>
        <span v-if="detailReady && canImport && !selected.version" class="hub-note">市场未提供版本号，暂时无法预览归档。</span>
        <details v-if="notes" class="hub-notes">
          <summary>本版更新</summary>
          <p>{{ notes }}</p>
        </details>
      </template>
      <NAlert v-if="selected.paid || selected.requires_api_key" type="info">{{ selected.paid ? '该技能在 SkillHub 标记为付费。' : '' }}{{ selected.requires_api_key ? '使用该技能可能需要服务方的 API Key。' : '' }}</NAlert>
      <template v-if="preview">
        <section ref="previewSection" class="skill-market-preview" tabindex="-1" aria-label="归档预览">
          <strong>{{ preview.skills[0]?.name || preview.package.name }} · {{ marketVersion(selected.version) }} · {{ preview.package.file_count }} 个文件</strong>
          <code :title="preview.package.sha256">SHA-256 {{ preview.package.sha256 }}</code>
          <NAlert v-if="conflict" type="error" role="alert">{{ conflict }}</NAlert>
          <p v-else-if="preview.update_target">将为已有技能保存新草稿。<template v-if="preview.update_target.current_release_id">发布前仍使用当前发布版。</template></p>
          <p v-else-if="preview.source_match?.same_archive">组织已有此归档，再次导入会复用原记录。</p>
          <p v-if="preview.installation_blocker">{{ preview.installation_blocker }}</p>
          <p v-else-if="installReady">选择“发布并添加”会发布并启用组织技能，同时加入你的个人列表。</p>
          <ul v-if="preview.blockers.length || preview.warnings.length"><li v-for="warning in [...preview.blockers, ...preview.warnings]" :key="warning">{{ warning }}</li></ul>
        </section>
        <div v-if="!conflict" class="skill-market-actions">
          <NButton :disabled="saving" @click="confirm(false)">{{ installReady ? '仅导入草稿' : '确认导入草稿' }}</NButton>
          <NButton v-if="installReady" type="primary" :loading="saving" @click="confirm(true)">发布并添加</NButton>
        </div>
      </template>
    </SkillDetailDialog>
  </section>
</template>

<style scoped>
.hub-source {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-height: 34px;
  padding: 0 11px;
  border: 1px solid var(--border);
  border-radius: 7px;
  font-size: 13px;
  text-decoration: none;
  color: var(--text-secondary);
}
.hub-source:hover { background: var(--surface-hover); color: var(--accent); }
.hub-source:focus-visible, .hub-notes summary:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: 2px; }
.hub-stats {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  align-items: start;
  margin: 0;
  padding: 17px 0;
  border-block: 1px solid var(--border-soft);
}
.hub-stats > div { display: flex; flex-direction: column-reverse; gap: 4px; text-align: center; }
.hub-stats > div + div { border-left: 1px solid var(--border-soft); }
.hub-stats dt { font-size: 12px; color: var(--text-muted); }
.hub-stats dd {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  margin: 0;
  padding: 0 4px;
  line-height: 1.4;
  font-weight: 650;
  font-size: 16px;
  font-variant-numeric: tabular-nums;
}
.hub-stats svg { color: var(--text-secondary); flex: none; }
.hub-byline { display: flex; align-items: center; flex-wrap: wrap; justify-content: space-between; gap: 5px 12px; }
.hub-byline, .hub-note, .hub-notes { color: var(--text-muted); font-size: 13px; }
.hub-notes summary { width: fit-content; color: var(--text-secondary); cursor: pointer; }
.hub-notes p { margin: 8px 0 0; white-space: pre-line; line-height: 1.65; }
.skill-market-preview :is(ul, p) { margin: 0; }
.skill-market-preview ul { padding-inline-start: 20px; }
@media (max-width: 480px) {
  .hub-stats dd { font-size: 14px; padding: 0 2px; }
  .hub-stats svg { display: none; }
  .hub-stats { grid-template-columns: minmax(0, 1fr) minmax(0, 1.25fr) minmax(0, 1fr); }
}
</style>

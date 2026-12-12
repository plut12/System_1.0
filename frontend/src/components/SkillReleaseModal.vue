<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { NButton, NInput, NModal, NSpace, NSpin, NTag, useMessage } from 'naive-ui'
import { changeSkillRelease, listSkillReleases, previewSkillRelease, publishSkillRelease, skillReleaseDetail,
  type ManagedDefinition, type SkillReleasePreview, type SkillReleaseRecord } from '../api/definitionCatalog'
import { formatTime } from '../api/client'

const props = defineProps<{ skill: ManagedDefinition }>()
const emit = defineEmits<{ close: []; changed: [] }>()
const toast = useMessage()
const rows = ref<SkillReleaseRecord[]>([]), active = ref<string | null>(null), draftVersion = ref(props.skill.version)
const page = ref(1), more = ref(false), busy = ref(false), error = ref('')
const preview = ref<SkillReleasePreview>(), viewed = ref<{ no: number; instructions: string }>()
const revokeTarget = ref<SkillReleaseRecord>(), reason = ref('')
let requestId = ''

async function refresh(number: number) {
  const result = await listSkillReleases(props.skill.id, number)
  rows.value = result.items
  active.value = result.active_release_id
  draftVersion.value = result.draft_version
  more.value = result.has_more
  page.value = number
}
async function run(action: () => Promise<void>) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try { await action() }
  catch (e) { error.value = (e as Error).message }
  finally { busy.value = false }
}
function inspect() {
  return run(async () => {
    preview.value = undefined
    viewed.value = undefined
    preview.value = await previewSkillRelease(props.skill.id, draftVersion.value)
    requestId = crypto.randomUUID()
  })
}
function publish() {
  return run(async () => {
    if (!preview.value) return
    const result = await publishSkillRelease(props.skill.id, preview.value, requestId)
    preview.value = undefined
    emit('changed')
    await refresh(1)
    toast.success(`已发布 v${result.no}`)
  })
}
function view(row: SkillReleaseRecord) {
  return run(async () => {
    preview.value = undefined
    viewed.value = await skillReleaseDetail(props.skill.id, row.id)
  })
}
function change(row: SkillReleaseRecord, action: 'activate' | 'revoke') {
  return run(async () => {
    await changeSkillRelease(props.skill.id, row.id, action, active.value, action === 'revoke' ? reason.value.trim() : undefined)
    revokeTarget.value = undefined
    preview.value = undefined
    emit('changed')
    await refresh(page.value)
    toast.success(action === 'activate' ? `已启用发布 v${row.no}` : `已撤回发布 v${row.no}`)
  })
}
onMounted(() => void run(() => refresh(1)))
</script>

<template>
  <NModal show preset="card" :title="`${skill.name} · 发布版本`" style="width: min(760px, calc(100vw - 24px))"
    :closable="!busy" :mask-closable="!busy" :close-on-esc="!busy" @update:show="value => !value && emit('close')">
    <NSpin :show="busy">
      <NSpace align="center">
        <NTag size="small">草稿修订 {{ draftVersion }}</NTag>
        <NButton @click="inspect">预览发布</NButton>
        <NButton quaternary @click="run(() => refresh(1))">刷新版本</NButton>
      </NSpace>
      <p v-if="error" class="inline-error" role="alert">{{ error }}</p>
      <section v-if="preview" class="release-preview" aria-label="技能发布预览">
        <p v-if="preview.discovery?.mode === 'suggested'">允许成员为规划任务开启自动使用。匹配短语 {{ preview.discovery.terms.join('、') }}</p>
        <p v-if="preview.discovery?.dependencies.length">已固定 {{ preview.discovery.dependencies.length }} 项技能依赖</p>
        <p v-if="preview.discovery?.unavailable_optional">{{ preview.discovery.unavailable_optional }} 项可选依赖当前不可用</p>
        <p v-if="preview.runtime?.mode === 'tool_guided'">规划执行 · 必需工具 {{ preview.runtime.required_tool_keys.join('、') }}
          <template v-if="preview.runtime.optional_tool_keys.length"> · 可选工具 {{ preview.runtime.optional_tool_keys.join('、') }}</template>
          · 包内资源 {{ preview.runtime.resources.length }} 项
        </p>
        <p v-else-if="preview.runtime?.mode === 'stage'">随所属文稿阶段使用</p>
        <details v-if="preview.active_instructions"><summary>查看当前发布规程</summary><pre>{{ preview.active_instructions }}</pre></details>
        <details open><summary>查看待发布规程</summary><pre>{{ preview.instructions }}</pre></details>
        <NButton type="primary" @click="publish">确认发布</NButton>
      </section>
      <p v-if="!rows.length && !busy">暂无发布版本。</p>
      <ul v-else class="release-list">
        <li v-for="row in rows" :key="row.id">
          <div><strong>发布 v{{ row.no }}</strong> <NTag size="small" :type="row.active ? 'success' : 'default'">{{ row.revoked_at ? '已撤回' : row.active ? '当前版本' : '可激活' }}</NTag>
            <p>草稿修订 {{ row.definition_revision }} · {{ formatTime(row.created_at) }}<span v-if="row.source_version"> · 包 {{ row.source_version }}</span></p>
            <p v-if="row.revoke_reason">{{ row.revoke_reason }}</p>
          </div>
          <NSpace :size="6">
            <NButton size="small" @click="view(row)">查看规程</NButton>
            <NButton v-if="!row.active && !row.revoked_at" size="small" :aria-label="`激活发布 v${row.no}`" @click="change(row, 'activate')">激活</NButton>
            <NButton v-if="!row.revoked_at" size="small" :aria-label="`撤回发布 v${row.no}`" @click="revokeTarget = row; reason = ''">撤回</NButton>
          </NSpace>
        </li>
      </ul>
      <details v-if="viewed" open><summary>发布 v{{ viewed.no }} 规程</summary><pre>{{ viewed.instructions }}</pre></details>
      <section v-if="revokeTarget" class="release-preview" aria-label="确认撤回">
        <p>撤回发布 v{{ revokeTarget.no }} 后，引用该版本的会话需重新选择技能。</p>
        <NInput v-model:value="reason" maxlength="500" placeholder="撤回原因" :input-props="{ 'aria-label': '撤回原因' }" />
        <NSpace><NButton @click="revokeTarget = undefined">取消</NButton><NButton type="error" :disabled="!reason.trim()" @click="change(revokeTarget, 'revoke')">确认撤回</NButton></NSpace>
      </section>
      <NSpace v-if="page > 1 || more"><NButton :disabled="page === 1" @click="run(() => refresh(page - 1))">上一页</NButton><NButton :disabled="!more" @click="run(() => refresh(page + 1))">下一页</NButton></NSpace>
    </NSpin>
  </NModal>
</template>

<style scoped>
.release-list { list-style: none; padding: 0; max-height: 45vh; overflow: auto; }
.release-list li { display: flex; justify-content: space-between; align-items: center; gap: 10px; flex-wrap: wrap; padding: 10px 0; border-bottom: 1px solid var(--border); }
.release-list p { margin: 4px 0; color: var(--text-muted); }
.release-preview { display: grid; gap: 8px; margin-top: 12px; }
pre { white-space: pre-wrap; overflow-wrap: anywhere; max-height: 35vh; overflow: auto; padding: 10px; background: var(--surface-soft); }
</style>

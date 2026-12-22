<!-- 在同一专家身份下发布、切换默认版本及撤回版本。 -->
<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { NButton, NFormItem, NInput, NModal, NSelect, NTag } from 'naive-ui'
import { formatTime } from '../api/client'
import { changeExpertRelease, listExpertReleases, previewExpertRelease, publishExpertRelease,
  type ExpertReleaseRecord, type ManagedDefinition, type ReleasePreview, type TeamExecution } from '../api/definitionCatalog'

const props = defineProps<{ agent: ManagedDefinition }>()
const emit = defineEmits<{ close: []; changed: [] }>()
const rows = ref<ExpertReleaseRecord[]>([]), current = ref<string | null>(null), page = ref(1)
const baseline = ref<ExpertReleaseRecord>()
const publishBlock = ref<string | null>()
const preview = ref<ReleasePreview>(), tools = ref<string[]>([]), memberIds = ref<string[]>([])
const teamExecution = ref<TeamExecution>('sequential')
const busy = ref(false), error = ref(''), previewError = ref(''), notice = ref('')
const revoking = ref<ExpertReleaseRecord>(), reason = ref('')
const draftChanged = computed(() => JSON.stringify([...tools.value].sort()) !== JSON.stringify(preview.value?.tool_keys)
  || JSON.stringify(memberIds.value) !== JSON.stringify(preview.value?.member_release_ids)
  || teamExecution.value !== preview.value?.team_execution)
const parallelAvailable = computed(() => (preview.value?.source_kind === 'native' ? memberIds.value.length : preview.value?.members.length || 0) >= 2)
watch(parallelAvailable, value => { if (!value) teamExecution.value = 'sequential' })
let publishId = ''

async function load() {
  const result = await listExpertReleases(props.agent.id, page.value)
  rows.value = result.items
  baseline.value = result.current_release ?? result.items.find(item => item.is_current)
  current.value = result.current_release_id
  publishBlock.value = result.publish_block_reason ?? null
}

async function action(work: () => Promise<void>) {
  if (busy.value) return
  busy.value = true
  error.value = ''; notice.value = ''
  try { await work() }
  catch (e) { error.value = (e as Error).message }
  finally { busy.value = false }
}

async function refreshPreview(selected = preview.value ? tools.value : undefined) {
  if (publishBlock.value !== null) return
  previewError.value = ''; publishId = ''
  try {
    const result = await previewExpertRelease(props.agent.id, props.agent.version, selected, memberIds.value, teamExecution.value)
    preview.value = result
    tools.value = result.tool_keys
    memberIds.value = result.member_release_ids
    teamExecution.value = result.team_execution
    publishId = crypto.randomUUID()
  } catch (e) { previewError.value = (e as Error).message }
}

async function open() {
  await load()
  preview.value = undefined
  publishId = ''
  memberIds.value = baseline.value?.member_release_ids || []
  teamExecution.value = baseline.value?.team_execution || 'sequential'
  if (props.agent.is_enabled && props.agent.is_visible) await refreshPreview(baseline.value?.tool_keys)
}

async function resetMembers() {
  memberIds.value = []
  teamExecution.value = 'sequential'
  await refreshPreview(baseline.value?.tool_keys)
}

function publish() {
  const ready = preview.value
  if (publishBlock.value !== null || !ready || draftChanged.value || !publishId) return
  void action(async () => {
    const result = await publishExpertRelease(props.agent.id, props.agent.version, ready, publishId)
    emit('changed')
    notice.value = `已发布 v${result.release_no}`
    page.value = 1
    await load()
    publishId = ''
  })
}

function change(release: ExpertReleaseRecord, operation: 'activate' | 'revoke') {
  void action(async () => {
    await changeExpertRelease(props.agent.id, release.release_id, operation, operation === 'activate'
      ? { expected_current_release_id: current.value } : { reason: reason.value })
    revoking.value = undefined; reason.value = ''
    emit('changed')
    notice.value = operation === 'activate' ? '已切换新会话的默认版本' : '已撤回该版本'
    if (operation === 'activate') await open()
    else await load()
  })
}

watch(page, () => void action(load))
void action(open)
</script>

<template>
  <NModal :show="true" preset="card" :title="agent.name + ' · 发布版本'" class="expert-release-dialog"
    :style="{ width: '680px', maxWidth: 'calc(100vw - 28px)' }" :mask-closable="!busy" :close-on-esc="!busy" :closable="!busy" @update:show="value => { if (!value) emit('close') }">
    <p v-if="error" class="inline-error" role="alert">{{ error }} <NButton size="small" text :disabled="busy" @click="action(load)">刷新版本</NButton></p>
    <p v-if="notice" role="status">{{ notice }}</p>
    <p v-if="publishBlock" role="status">{{ publishBlock }}</p>
    <section v-else-if="publishBlock === null && agent.is_enabled && agent.is_visible" aria-label="发布当前定义">
      <p>定义修订 {{ agent.version }}。发布会固定角色、关联 Skill 与工具范围。</p>
      <p v-if="previewError" class="inline-error" role="alert">{{ previewError }}</p>
      <NButton v-if="previewError && !preview && memberIds.length" size="small" :disabled="busy" @click="action(resetMembers)">清空成员并重新预览</NButton>
      <template v-if="preview">
        <NFormItem label="允许调用的工具">
          <NSelect v-model:value="tools" multiple filterable :disabled="busy" :options="preview.tool_options.map(item => ({ value: item.key, label: item.key.startsWith('external_') ? item.description : item.key }))" />
          <p v-if="tools.some(key => key.startsWith('external_'))">仅允许读取成员在本次任务中明确选定的单份资料。成员仍需连接个人账号，并使用组织批准的模型。</p>
        </NFormItem>
        <p v-if="preview.skills.length">关联 Skill：{{ preview.skills.map(skill => `${skill.name} v${skill.version}`).join('、') }}</p>
        <NFormItem v-if="preview.source_kind === 'native'" label="团队成员发布版本">
          <NSelect v-model:value="memberIds" multiple filterable :max-tag-count="6" :disabled="busy"
            :options="preview.member_options.map(item => ({ value: item.release_id, label: `${item.display_name} · v${item.release_no}` }))" />
        </NFormItem>
        <p v-else-if="preview.members.length">包内成员：{{ preview.members.map(member => member.name).join('、') }}</p>
        <NFormItem v-if="parallelAvailable" label="成员执行方式">
          <NSelect v-model:value="teamExecution" :disabled="busy"
            :options="[{ label: '同步委派', value: 'sequential' }, { label: '受控并行', value: 'parallel' }]" />
        </NFormItem>
        <NButton v-if="draftChanged || !publishId" :disabled="busy" @click="action(() => refreshPreview(tools))">预览变更</NButton>
        <NButton v-else type="primary" :loading="busy" @click="publish">发布为默认版本</NButton>
      </template>
      <NButton v-else :loading="busy" @click="action(() => refreshPreview(baseline?.tool_keys))">预览当前定义</NButton>
    </section>
    <p v-else-if="publishBlock === null">需先启用并显示该专家，才可预览工具、团队设置与新版本。</p>
    <section aria-label="版本记录" class="expert-release-history">
      <h3>版本记录</h3>
      <p v-if="!busy && !rows.length">尚未发布版本。</p>
      <div v-for="release in rows" :key="release.release_id" class="expert-release-row">
        <div><strong>v{{ release.release_no }}</strong> <NTag v-if="release.revoked" size="small" type="warning">已撤回</NTag><NTag v-else-if="release.is_current" size="small" type="success">默认版本</NTag>
          <small>定义修订 {{ release.definition_revision }} · {{ formatTime(release.created_at) }}<template v-if="release.expert_type === 'team'"> · {{ release.team_execution === 'parallel' ? '受控并行' : '同步委派' }}</template></small>
          <small v-if="release.revoke_reason">{{ release.revoke_reason }}</small>
        </div>
        <div v-if="!release.revoked" class="expert-release-actions">
          <NButton v-if="!release.is_current" size="small" :disabled="busy" @click="change(release, 'activate')">设为默认</NButton>
          <NButton size="small" :disabled="busy" @click="revoking = release; reason = ''">撤回</NButton>
        </div>
      </div>
      <div v-if="revoking" class="expert-release-confirm">
        <label>撤回 v{{ revoking.release_no }} 的原因</label>
        <NInput v-model:value="reason" aria-label="撤回原因" :maxlength="500" />
        <NButton :disabled="busy" @click="revoking = undefined">取消</NButton>
        <NButton type="error" :disabled="busy || !reason.trim()" @click="change(revoking, 'revoke')">确认撤回</NButton>
      </div>
      <div v-if="page > 1 || rows.length === 20" class="expert-release-actions">
        <NButton size="small" :disabled="busy || page === 1" @click="page--">上一页</NButton>
        <NButton size="small" :disabled="busy || rows.length < 20" @click="page++">下一页</NButton>
      </div>
    </section>
  </NModal>
</template>

<style scoped>
.expert-release-history { margin-top: 20px; }
.expert-release-row { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; border-top: 1px solid var(--border-soft); padding: 10px 0; }
.expert-release-row small { display: block; color: var(--text-secondary); }
.expert-release-actions, .expert-release-confirm { display: flex; flex-wrap: wrap; gap: 8px; }
.expert-release-confirm { margin: 12px 0; }
</style>

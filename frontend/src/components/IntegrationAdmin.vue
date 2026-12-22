<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { NButton, NModal, NSelect, useMessage } from 'naive-ui'
import { ApiError } from '../api/client'
import {
  effectLabel, integrationKind, listManagedIntegrations, saveIntegrationPolicy,
  type IntegrationAdmin, type IntegrationPolicy, type ManagedIntegration,
} from '../api/integrations'

const emit = defineEmits<{ close: []; changed: [] }>()
const toast = useMessage()
const data = ref<IntegrationAdmin>({ items: [], members: [], models: [] })
const item = ref<ManagedIntegration>()
const draft = ref<IntegrationPolicy>()
const allMembers = ref(false), confirming = ref(false)
const panel = ref<HTMLElement>()
watch([item, confirming], () => panel.value?.scrollTo(0, 0), { flush: 'post' })
const cli = computed(() => item.value?.kind === 'feishu' && item.value.auth_mode === 'cli')
const isSkill = (key: string) => cli.value && key.startsWith('lark-')
const skills = computed(() => item.value?.actions.filter(action => isSkill(action.key)) ?? [])
const actions = computed(() => item.value?.actions.filter(action => !isSkill(action.key)) ?? [])
const feishuScopes = computed(() => {
  const service = item.value, policy = draft.value
  if (service?.kind !== 'feishu' || !policy?.enabled || cli.value) return []
  return [...new Set(policy.approved_actions.flatMap(key => service.action_scopes?.[key] ?? []))].sort()
})
const loading = ref(false), saving = ref(false), error = ref(''), outdated = ref(false)
let alive = true
const valid = computed(() => {
  const policy = draft.value
  if (!policy) return false
  if (!policy.enabled) return true
  if (item.value?.kind === 'github' &&
    (!policy.approved_actions.includes('list_open_prs') || !policy.model_ids.length)) return false
  return !!policy.approved_actions.length && (allMembers.value || !!policy.member_ids.length)
})
// 重名时展示编号，防止确认页把两名成员或不同模型误显示为同一授权对象。
function distinctOptions(rows: { id: string; name: string }[]) {
  const counts = new Map<string, number>()
  for (const row of rows) counts.set(row.name, (counts.get(row.name) || 0) + 1)
  return rows.map(({ id, name }) => ({ value: id, label: counts.get(name) === 1 && name ? name : `${name}（${id}）` }))
}
const members = computed(() => distinctOptions(data.value.members))
const models = computed(() => distinctOptions(data.value.models))
function describe(policy: IntegrationPolicy) {
  const names = (values: string[], options: { value: string; label: string }[]) =>
    values.map(id => options.find(opt => opt.value === id)?.label || '已失效的选项').join('、')
  return {
    status: policy.enabled ? '已启用' : '已停用',
    actions: policy.approved_actions.map(key => {
      const action = item.value?.actions.find(a => a.key === key)
      return action ? (isSkill(key) ? '技能' : effectLabel[action.effect]) + ' · ' + action.name + (action.audience ? '（' + action.audience + '）' : '') : '已移除的动作'
    }).join('、') || '无',
    members: names(policy.member_ids, members.value) || '全组织',
    models: names(policy.model_ids, models.value) || '禁止将资料带入模型',
  }
}
const proposed = computed(() => draft.value ? {
  ...draft.value, member_ids: allMembers.value ? [] : draft.value.member_ids,
} : undefined)
const changes = computed(() => {
  if (!item.value || !proposed.value) return []
  const before = describe(item.value), after = describe(proposed.value)
  return [
    ['服务状态', item.value.stale ? '配置已失效' : before.status, after.status],
    ['可用动作', before.actions, after.actions],
    ['开放成员', item.value.enabled ? before.members : '未开放', proposed.value.enabled ? after.members : '未开放'],
    ['可处理资料的模型', before.models, after.models],
  ]
})
const updated = computed(() => {
  if (!item.value || !proposed.value) return false
  if (item.value.stale || proposed.value.enabled !== item.value.enabled) return true
  const same = (a: string[], b: string[]) => a.length === b.length && a.every(value => b.includes(value))
  return !same(proposed.value.approved_actions, item.value.approved_actions)
    || !same(proposed.value.member_ids, item.value.member_ids)
    || !same(proposed.value.model_ids, item.value.model_ids)
})

async function load() {
  if (loading.value || saving.value) return
  item.value = undefined
  draft.value = undefined
  error.value = ''
  outdated.value = false
  loading.value = true
  try { data.value = await listManagedIntegrations() }
  catch (e) { error.value = (e as Error).message }
  finally { loading.value = false }
}
function edit(service: ManagedIntegration) {
  item.value = service
  // 新服务默认要求指定成员。只有明确选择全组织时才把空成员数组当作授权范围。
  allMembers.value = !service.stale && service.enabled && !service.member_ids.length
  draft.value = {
    revision: service.revision, enabled: service.enabled,
    approved_actions: service.stale ? [] : service.approved_actions.filter(key => service.actions.some(a => a.key === key)),
    member_ids: service.member_ids.filter(id => data.value.members.some(m => m.id === id)),
    model_ids: service.stale ? [] : service.model_ids.filter(id => data.value.models.some(m => m.id === id)),
  }
  confirming.value = false
  error.value = ''
}
async function submit() {
  if (!item.value || !proposed.value || !valid.value || !updated.value || saving.value || !confirming.value || outdated.value) return
  saving.value = true
  error.value = ''
  try {
    await saveIntegrationPolicy(item.value.id, proposed.value)
    if (!alive) return
    toast.success('服务策略已更新')
    emit('changed')
  } catch (e) {
    outdated.value = e instanceof ApiError && e.status === 409
    error.value = (e as Error).message
    confirming.value = false
    return
  } finally { saving.value = false }
  await load()
}
onMounted(load)
onBeforeUnmount(() => { alive = false })
</script>

<template>
  <NModal :show="true" preset="card" title="接入管理" :style="{ width: 'min(680px, 95vw)' }"
    :mask-closable="false" :close-on-esc="!saving" :closable="!saving" @update:show="emit('close')">
    <div ref="panel" class="admin">
      <p v-if="error" role="alert" class="error">{{ error }} <NButton text @click="load">重新加载</NButton></p>
      <p v-if="loading" role="status">正在获取服务与权限范围…</p>
      <template v-else-if="item && draft">
        <h3>{{ item.name }}</h3>
        <p>{{ item.description }}</p>
        <p v-if="item.stale" class="alert">服务或模型配置已变更。请重新核对开放成员、动作和模型。</p>
        <p v-if="cli && item.cli_ready === false" class="alert">服务端飞书 CLI 未就绪，请检查安装。</p>
        <p v-if="cli" class="alert">飞书官方 CLI 按推荐范围（--recommend）申请授权，可能包含广泛的读取、写入和发送权限，范围可能大于所选技能。海工仅允许使用获批的技能和操作。开放技能后，成员可逐次确认该技能支持的写入或对外发送。</p>
        <details v-if="feishuScopes.length">
          <summary>核对飞书应用所需的用户权限（{{ feishuScopes.length }} 项）</summary>
          <p>请确认飞书应用已开通下列权限。缺少其中一项时，成员需要重新授权或由管理员缩小范围。</p>
          <p v-if="draft.approved_actions.includes('send_self')">给本人发消息还需开通机器人能力。飞书要求同时授权消息读写和以用户身份发送。</p>
          <p v-if="draft.approved_actions.includes('read_mail')">查看邮件标题须有可用的飞书邮箱和支持邮件权限的应用。</p>
          <ul><li v-for="scope in feishuScopes" :key="scope"><code>{{ scope }}</code></li></ul>
        </details>
        <template v-if="confirming">
          <h3>核对本次变更</h3>
          <dl v-for="[field, before, after] in changes" :key="field">
            <dt>{{ field }}</dt>
            <dd v-if="before !== after"><small>原范围</small> {{ before }}</dd>
            <dd><small>{{ before === after ? '保持' : '变更为' }}</small> {{ after }}</dd>
          </dl>
          <p v-if="draft.enabled && allMembers" class="alert">服务将对全组织中有相应权限的成员开放。</p>
          <p class="alert">更新会使原连接失效。依赖旧授权的任务可能中断，成员需重新连接。</p>
          <p v-if="draft.enabled">此操作只开放组织内的使用范围。成员需自行连接账号，且只能操作该账号有权访问的资源。</p>
          <div class="buttons">
            <NButton :disabled="saving" @click="confirming = false">返回修改</NButton>
            <NButton type="primary" :loading="saving" @click="submit">{{ draft.enabled ? '确认开放范围' : '确认停用' }}</NButton>
          </div>
        </template>
        <template v-else>
          <label class="toggle"><input v-model="draft.enabled" type="checkbox" /> 启用此服务</label>
          <fieldset v-if="actions.length" :disabled="!draft.enabled || outdated">
            <legend>允许成员使用的动作</legend>
            <label v-for="action in actions" :key="action.key">
              <input v-model="draft.approved_actions" type="checkbox" :value="action.key" />
              {{ effectLabel[action.effect] }} · {{ action.name }} <span v-if="action.audience">（{{ action.audience }}）</span>
            </label>
            <p v-if="item.kind === 'github'">须开放 PR 列表查询。勾选详情后还可读取变更规模。</p>
            <template v-else>
              <p>开放新增或发送后，执行前仍需本人逐次确认目标与正文。</p>
              <p v-if="draft.enabled && !draft.approved_actions.length">{{ skills.length ? '至少选择一个动作或技能。' : '至少选择一个动作。' }}</p>
            </template>
          </fieldset>
          <fieldset v-if="skills.length" :disabled="!draft.enabled || outdated">
            <legend>飞书官方技能（{{ skills.filter(a => draft?.approved_actions.includes(a.key)).length }} / {{ skills.length }}）</legend>
            <p>按需选择。开放 lark-shared 后，模型可根据任务自动选择获批的技能。</p>
            <div class="skill-options">
              <label v-for="skill in skills" :key="skill.key" :title="skill.audience">
                <input v-model="draft.approved_actions" type="checkbox" :value="skill.key" />
                <span>{{ skill.name }}<small>{{ skill.key }}</small></span>
              </label>
            </div>
          </fieldset>
          <fieldset :disabled="!draft.enabled || outdated">
            <legend>开放成员</legend>
            <label><input v-model="allMembers" type="radio" :value="false" /> 仅指定成员</label>
            <label><input v-model="allMembers" type="radio" :value="true" /> 全组织</label>
            <NSelect v-if="!allMembers" v-model:value="draft.member_ids" :options="members" multiple filterable
              :disabled="!draft.enabled || outdated" placeholder="选择一个或多个成员" />
          </fieldset>
          <fieldset>
            <legend>允许处理读取结果的模型</legend>
            <NSelect v-model:value="draft.model_ids" :options="models" multiple filterable :disabled="!draft.enabled || outdated"
              :placeholder="item.kind === 'github' ? '请选择获准处理 PR 的模型' : '留空则禁止将资料带入模型'" />
            <p v-if="item.kind === 'github'">启用 GitHub 须选择至少一个获准处理 PR 信息的模型。</p>
            <p v-else>仅选择获准处理该服务资料的模型。空列表将阻止模型读取资料。</p>
          </fieldset>
          <div class="buttons">
            <NButton @click="load">返回服务列表</NButton>
            <NButton type="primary" :disabled="!valid || !updated || outdated" @click="confirming = true">核对变更</NButton>
          </div>
        </template>
      </template>
      <template v-else-if="!error">
        <p>管理部署方已配置的服务。成员仍需使用自己的账号连接。</p>
        <details v-if="data.configuration_issues?.length">
          <summary>部署配置检查（{{ data.configuration_issues.length }} 项提示）</summary>
          <ul>
            <li v-for="(issue, index) in data.configuration_issues" :key="index">{{ issue }}</li>
          </ul>
          <small>仅检查当前 API 进程的配置格式，未向外部服务发起请求。</small>
        </details>
        <p v-if="!data.items.length">暂无可管理的服务，请先由部署方配置服务。</p>
        <div v-for="service in data.items" :key="service.id" class="policy">
          <div><strong>{{ service.name }}</strong><p>{{ integrationKind[service.kind] }} · {{ service.stale ? '需要复核' : service.enabled ? '已启用' : '已停用' }}</p></div>
          <NButton :aria-label="'配置' + service.name" @click="edit(service)">配置范围</NButton>
        </div>
      </template>
    </div>
  </NModal>
</template>

<style scoped>
.admin { color:var(--text-secondary); overflow-wrap:anywhere; max-height:calc(100dvh - 145px); overflow:auto; }
.skill-options { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(165px,100%),1fr)); gap:4px 6px; }
.skill-options small { display:block; }
.admin p,.admin h3 { margin:5px 0 12px; }
.admin h3,.admin strong,.admin legend,.admin dt { color:var(--text-primary); font-weight:650; }
.admin .error { color:var(--danger); }
details { background:var(--surface); border:1px solid var(--border-soft); padding:12px; border-radius:8px; }
summary { cursor:pointer; color:var(--text-primary); }
li { margin:6px 0; }
.alert { color:var(--warning); background:var(--warning-soft); padding:10px 12px; border-radius:8px; }
.buttons,.policy { display:flex; flex-wrap:wrap; align-items:center; gap:10px; justify-content:flex-end; margin-top:18px; }
.policy { justify-content:space-between; border-top:1px solid var(--border-soft); padding-top:12px; }
.policy p { margin-bottom:0; color:var(--text-muted); }
fieldset { min-width:0; padding:10px 14px; border:1px solid var(--border); border-radius:10px; margin:12px 0; }
fieldset label,.toggle { display:inline-flex; align-items:center; gap:6px; margin:0 14px 6px 0; cursor:pointer; }
fieldset p { color:var(--text-muted); font-size:13px; }
fieldset:disabled { opacity:.65; }
input { accent-color:var(--accent); }
dl { margin:10px 0; }
dd { margin:4px 0; }
small { color:var(--text-muted); }
</style>

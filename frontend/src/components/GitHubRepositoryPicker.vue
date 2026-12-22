<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { NButton, NCheckbox } from 'naive-ui'
import { GitPullRequest } from 'lucide-vue-next'
import { listIntegrationResources, type IntegrationResource } from '../api/integrations'
import type { SourceRef } from '../lib/conversationDrafts'

const props = defineProps<{
  binding: string
  allowDetails: boolean
  suggestDetails: boolean
  disabled: boolean
  modelLabel: string
}>()
const emit = defineEmits<{ attach: [source: SourceRef]; expired: [] }>()
const repositories = ref<IntegrationResource[]>([])
const busy = ref(false), error = ref(''), page = ref(1), more = ref(false)
const selected = ref(''), details = ref(props.allowDetails && props.suggestDetails)
let alive = true

async function load(target: number) {
  if (busy.value || props.disabled || target < 1) return
  busy.value = true
  selected.value = ''
  error.value = ''
  page.value = target
  repositories.value = []
  more.value = false
  try {
    const result = await listIntegrationResources('github', props.binding, target)
    if (!alive) return
    repositories.value = result.items
    more.value = result.has_more
  } catch (e) {
    if (!alive) return
    if ((e as { code?: string }).code === 'INTEGRATION_EXPIRED') emit('expired')
    else error.value = (e as Error).message
  } finally { if (alive) busy.value = false }
}

function attach() {
  const repo = repositories.value.find(entry => entry.id === selected.value)
  if (!repo || props.disabled || busy.value) return
  emit('attach', {
    service: 'GitHub', repository: repo.name,
    connector: {
      service: 'github', binding_id: props.binding, resource_ids: [repo.id],
      actions: props.allowDetails && details.value ? ['list_open_prs', 'get_pr_summary'] : ['list_open_prs'],
    },
  })
}
onMounted(() => load(1))
onBeforeUnmount(() => { alive = false })
</script>

<template>
  <div class="github-choice">
    <div v-if="busy" role="status">正在读取可访问的仓库…</div>
    <div v-else-if="error" role="alert">{{ error }} <NButton text type="primary" :disabled="disabled" @click="load(page)">重试</NButton></div>
    <label v-else-if="repositories.length">本次使用的仓库
      <select v-model="selected" :disabled="disabled">
        <option value="" disabled>选择一个仓库</option>
        <option v-for="repo in repositories" :key="repo.id" :value="repo.id">{{ repo.name }}</option>
      </select>
    </label>
    <p v-else-if="page > 1 || more">本页没有可访问的仓库。</p>
    <p v-else role="status">已授权，暂无可访问的仓库。请核对 GitHub App 的安装范围及你的仓库权限。</p>
    <div v-if="page > 1 || more" class="pages">
      <NButton size="small" :disabled="busy || disabled || page === 1" @click="load(page - 1)">上一页</NButton>
      <span>第 {{ page }} 页</span>
      <NButton size="small" :disabled="busy || disabled || !more" @click="load(page + 1)">下一页</NButton>
    </div>
    <template v-if="repositories.length">
      <div class="scope">
        <strong><GitPullRequest :size="16" />只读 · 开放中的 PR 列表</strong>
        <NCheckbox v-if="allowDetails" v-model:checked="details" :disabled="disabled">允许查看 PR 详情及变更规模</NCheckbox>
        <p v-else>管理员只开放了列表查询。</p>
      </div>
      <p>提交后，{{ modelLabel || '当前模型' }}可在本次任务中按需查询选定仓库。结果保存在本会话，不会修改仓库。</p>
      <NButton type="primary" :disabled="!selected || disabled" @click="attach">用于本次任务</NButton>
    </template>
  </div>
</template>

<style scoped>
.github-choice,.scope,.github-choice label{display:grid;min-width:0;gap:10px}
.github-choice select{font:inherit;color:inherit;min-width:0;width:100%;background:var(--surface);border:1px solid var(--border-soft);border-radius:7px;padding:8px}
.github-choice p,.pages{margin:0;color:var(--text-secondary);font-size:13px}
.scope{border-radius:10px;background:var(--surface-subtle,#f4f8fc);padding:12px}
.scope strong,.pages{display:flex;align-items:center;gap:8px}
.pages{justify-content:space-between}
.github-choice [role=alert]{color:var(--danger,#a34126)}
</style>

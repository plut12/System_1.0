<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef } from 'vue'
import { NAlert, NButton, NModal, NTag, useMessage } from 'naive-ui'
import { RefreshCw } from 'lucide-vue-next'
import { ApiError } from '../api/client'
import { previewResearchExperts, submitResearchExperts, type ResearchPreview, type ResearchScope } from '../api/researchExperts'
import { researchAction } from '../lib/researchExperts'
import { useAuth } from '../stores/auth'

const emit = defineEmits<{ close: []; changed: [] }>()
const auth = useAuth(), toast = useMessage()
const labels = { missing: '待创建', draft: '草稿', published: '已发布', conflict: '冲突', builtin: '复用内置' }
const tones = { missing: 'info', draft: 'warning', published: 'success', conflict: 'error', builtin: 'default' } as const
const scopes = [{ key: 'pilot', label: '先试两位' }, { key: 'all', label: '全部五位' }] as const
const scope = ref<ResearchScope>('pilot')
const preview = shallowRef<ResearchPreview>()
const review = shallowRef<ResearchPreview>()
const busy = ref<'preview' | 'drafts' | 'publish' | ''>('')
const submitting = computed(() => busy.value === 'drafts' || busy.value === 'publish')
const error = ref('')
const action = computed(() => preview.value && researchAction(preview.value))
const draftAgents = computed(() => review.value?.agents.filter(a => a.status === 'draft') ?? [])
const draftSkills = computed(() => review.value?.skills.filter(s => s.status === 'draft') ?? [])
const missingCount = computed(() => [ ...(preview.value?.agents ?? []), ...(preview.value?.skills ?? []) ]
  .filter(row => row.status === 'missing').length)
const skillNames = computed(() => new Map(preview.value?.skills.map(s => [s.key, s.name])))
const controller = new AbortController()
const { signal } = controller

async function refresh(next: ResearchScope) {
  if (busy.value || review.value) return
  scope.value = next
  busy.value = 'preview'
  preview.value = undefined
  error.value = ''
  try {
    const data = await previewResearchExperts(next, signal)
    if (!signal.aborted) preview.value = data
  } catch (e) {
    if (!signal.aborted) error.value = (e as Error).message
  } finally { busy.value = '' }
}

function startReview() {
  if (!busy.value && action.value === 'publish') review.value = preview.value
}

async function submit(operation: 'drafts' | 'publish') {
  // 发布只能使用管理员在确认页核对过的那份预览。草稿提交不能触发发布。
  const target = operation === 'publish' ? review.value : preview.value
  if (busy.value || !target || target !== preview.value || action.value !== operation || signal.aborted) return
  busy.value = operation
  try {
    const result = await submitResearchExperts(operation, target, signal)
    if (signal.aborted) return
    preview.value = result
    emit('changed')
    toast.success(operation === 'drafts' ? '已创建隐藏且停用的草稿，可在管理列表中逐项编辑' : '已发布确认范围内的专家和技能')
  } catch (e) {
    if (signal.aborted) return
    preview.value = undefined
    error.value = e instanceof ApiError && e.status === 409
      ? '预览已失效。请刷新预览后重新核对本组织的定义和依赖。'
      : (e as Error).message + '。请先刷新预览核对实际状态。'
  } finally {
    review.value = undefined
    busy.value = ''
  }
}

onMounted(() => refresh(scope.value))
onBeforeUnmount(() => controller.abort())
</script>

<template>
  <NModal show preset="card" :title="review ? '核对科研专家发布范围' : '科研专家'" style="width: min(800px, calc(100vw - 24px))"
    :closable="!submitting" :mask-closable="!submitting" :close-on-esc="!submitting" @update:show="show => !show && !submitting && emit('close')">
    <section v-if="review" class="research-panel" aria-label="科研专家发布范围">
      <NAlert type="warning" :title="'确认后将在「' + review.organization + '」启用、显示并发布下列草稿'">
        有权成员可立即从能力中心使用这些专家和已开放独立调用的技能。已有发布版本保持不变。分类和场景仍需单独编排。
        <p v-if="draftSkills.some(s => s.key === 'technical-report-evidence-review')">单独调用「技术报告证据核对」时，公开检索默认关闭，须另行申请。R12 专家没有公开检索工具。</p>
      </NAlert>
      <h3>专家 · {{ draftAgents.length }} 位</h3>
      <div v-for="agent in draftAgents" :key="agent.key" class="research-row">
        <strong>{{ agent.code }}　{{ agent.name }}</strong><code>{{ agent.key }}</code>
        <p>可用工具　{{ agent.tool_keys.join('、') }}</p>
      </div>
      <h3>技能 · {{ draftSkills.length }} 项</h3>
      <div class="skill-list">
        <div v-for="skill in draftSkills" :key="skill.key" class="research-row">
          <strong>{{ skill.name }}</strong><code>{{ skill.key }}</code>
        </div>
      </div>
      <small>方案 V{{ review.version }}　预览摘要 {{ review.digest }}</small>
    </section>
    <section v-else class="research-panel" aria-label="科研专家配置预览" :aria-busy="!!busy">
      <div class="research-row">
        <div class="scope-switch" role="group" aria-label="试配范围">
          <button v-for="item in scopes" :key="item.key" :aria-pressed="scope === item.key" :disabled="!!busy"
            @click="scope !== item.key && refresh(item.key)">{{ item.label }}</button>
        </div>
        <NButton size="small" :loading="busy === 'preview'" :disabled="!!busy" @click="refresh(scope)">
          <RefreshCw :size="14" />刷新预览
        </NButton>
      </div>
      <p v-if="busy === 'preview'" role="status">正在核对本组织的专家和技能…</p>
      <NAlert v-if="error" type="error" role="alert">{{ error }}</NAlert>
      <template v-if="preview">
        <div>
          <strong>{{ preview.organization }} · {{ preview.bundled ? 'WorkBuddy 插件版' : '原生文件版 V' + preview.version }}</strong>
          <p v-if="preview.bundled">这里仅核对已发布插件与私有技能。后续升级请使用「目录同步 → 科研写作与审校」。</p>
          <p v-else>本向导保留原生版试配。新建或升级五位独立插件，请使用「目录同步 → 科研写作与审校」。</p>
          <p>使用已授权的项目文件或本次附件。作者交付 Markdown 主稿，可导出 Word 或 PDF。审校专家另存问题单，保留作者原稿。</p>
        </div>
        <NAlert v-if="action === 'blocked'" type="warning" title="当前暂不能批量处理">
          <p v-for="issue in preview.issues" :key="issue">{{ issue }}</p>
          <p>请核对冲突和技能依赖。已单独定制的定义请在管理列表中编辑、预览和发布。</p>
        </NAlert>
        <p v-else-if="action === 'drafts'" class="hint">将创建 {{ missingCount }} 项缺失定义。草稿默认隐藏且停用，已有定义保持原样。创建后可在管理列表中逐项定制。</p>
        <p v-else-if="action === 'publish'" class="hint">可返回管理列表逐项定制草稿。若使用以下标准配置，请先核对发布范围。</p>
        <p v-else class="hint">
          该范围内的文件版专家已发布。
          <template v-if="scope === 'pilot'">试用通过后可切换到「全部五位」。</template>
          <RouterLink v-else-if="auth.can('agents:use')" to="/admin/catalog-layout?module=agents">前往分类与板块，加入科研场景</RouterLink>
        </p>
        <h3>专家 · {{ preview.agents.length }} 位</h3>
        <article v-for="agent in preview.agents" :key="agent.key" :aria-label="agent.name">
          <header>
            <strong>{{ agent.code }}　{{ agent.name }}</strong>
            <NTag size="small" :type="tones[agent.status]">{{ labels[agent.status] }}</NTag>
          </header>
          <p>{{ agent.subtitle || agent.description }}</p>
          <small>关联技能　{{ agent.skills.map(key => skillNames.get(key) || key).join('、') }}</small>
          <details>
            <summary>查看工具、示例和专家指令</summary>
            <code>{{ agent.key }}</code>
            <p>{{ agent.tags.join(' · ') }}</p>
            <p>{{ agent.description }}</p>
            <p>工具　{{ agent.tool_keys.join('、') }}</p>
            <template v-if="agent.research_guide">
              <p>建议材料　{{ agent.research_guide.inputs }}</p>
              <p>预期交付　{{ agent.research_guide.outputs }}</p>
              <p v-for="choice in agent.research_guide.choices" :key="choice.name"><strong>{{ choice.name }}</strong>　{{ choice.instruction }}</p>
            </template>
            <p v-for="example in agent.examples" :key="example">示例　{{ example }}</p>
            <pre>{{ agent.instructions }}</pre>
          </details>
        </article>
        <h3>技能 · {{ preview.skills.length }} 项</h3>
        <details v-for="skill in preview.skills" :key="skill.key" class="skill">
          <summary>{{ skill.name }}　<NTag size="small" :type="tones[skill.status]">{{ labels[skill.status] }}</NTag></summary>
          <code>{{ skill.key }}</code>
          <p>{{ skill.description }}</p>
          <pre>{{ skill.instructions }}</pre>
        </details>
      </template>
    </section>
    <div v-if="review" class="modal-actions">
      <NButton :disabled="!!busy" @click="review = undefined">返回预览</NButton>
      <NButton type="primary" :loading="busy === 'publish'" @click="submit('publish')">确认发布 {{ draftAgents.length + draftSkills.length }} 项</NButton>
    </div>
    <div v-else class="modal-actions">
      <NButton :disabled="submitting" @click="emit('close')">关闭</NButton>
      <NButton v-if="action === 'drafts'" type="primary" :loading="busy === 'drafts'" @click="submit('drafts')">创建隐藏草稿</NButton>
      <NButton v-if="action === 'publish'" type="primary" @click="startReview">核对发布范围</NButton>
    </div>
  </NModal>
</template>

<style scoped>
.research-panel { display: grid; gap: 12px; max-height: 65dvh; overflow: auto; overscroll-behavior: contain; padding: 2px 5px; overflow-wrap: anywhere; }
.research-row, header { display: flex; align-items: center; gap: 5px 10px; flex-wrap: wrap; }
.research-row { justify-content: space-between; }
.scope-switch { display: inline-flex; padding: 3px; border-radius: 9px; background: var(--surface-sunken); }
.scope-switch button { cursor: pointer; color: var(--text-secondary); border: 1px solid transparent; border-radius: 7px; background: transparent; font: inherit; padding: 4px 10px; }
.scope-switch button[aria-pressed="true"] { color: var(--accent); border-color: var(--border-soft); background: var(--surface); font-weight: 600; }
.scope-switch button:focus-visible, summary:focus-visible { outline: 2px solid var(--focus-ring); }
article, .skill-list { border: 1px solid var(--border-soft); border-radius: 10px; padding: 12px 14px; }
h3 { margin: 3px 0 0; font-size: 15px; }
p { color: var(--text-secondary); margin: 4px 0; line-height: 1.6; }
code, small { font-size: 12px; color: var(--text-muted); }
article summary, a { color: var(--accent); }
summary { cursor: pointer; }
article summary { margin-top: 5px; }
.skill { border-bottom: 1px solid var(--border-soft); padding-bottom: 10px; }
.skill-list .research-row + .research-row { margin-top: 8px; }
.hint, pre { background: var(--surface-sunken); border-radius: 8px; padding: 10px; margin: 0; }
pre { white-space: pre-wrap; font: inherit; max-height: 28dvh; overflow: auto; }
</style>

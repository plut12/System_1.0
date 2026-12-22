<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { NAlert, NButton, NModal, NTag, useMessage } from 'naive-ui'
import { Copy, RefreshCw } from 'lucide-vue-next'
import { ApiError, formatTime } from '../api/client'
import { previewCatalogFolders, publishCatalogFolders, type CatalogFolderPreview, type FolderSource } from '../api/catalogFolders'
import CatalogFolderPluginSummary from './CatalogFolderPluginSummary.vue'

const emit = defineEmits<{ close: []; changed: []; zip: [] }>()
const toast = useMessage()
const kinds = { skill: '技能', expert: '专家', team: '专家团' }
const actions = { create: '新增', update: '更新', unchanged: '无变化', missing: '文件缺失，保留现有版本', conflict: '冲突' }
const tones = { create: 'success', update: 'info', unchanged: 'default', missing: 'warning', conflict: 'error' } as const
const preview = shallowRef<CatalogFolderPreview>()
const review = shallowRef<CatalogFolderPreview>()
const source = ref<FolderSource>('folder')
const directoryInput = ref<HTMLInputElement>()
const checking = ref(false), publishing = ref(false)
const checkedAt = ref(''), readError = ref(''), publishError = ref('')
const items = computed(() => (review.value || preview.value)?.items || [])
const changes = computed(() => items.value.filter(item => item.action === 'create' || item.action === 'update'))
const additions = computed(() => changes.value.filter(item => item.action === 'create').length)
const conflicts = computed(() => items.value.filter(item => item.action === 'conflict'
  || item.plugin?.blockers.length || item.skill_package?.blockers.length).length)
const canReview = computed(() => !!preview.value?.can_publish && !!preview.value.digest && !!changes.value.length
  && !conflicts.value && !checking.value && !readError.value && !review.value && !publishing.value)

const controller = new AbortController()
const { signal } = controller
let timer: number | undefined

// 同一时间只有一次预览请求。核对发布范围期间固定本次预览，服务端提交时还会重新校验摘要。
async function refresh() {
  if (checking.value || publishing.value || review.value || signal.aborted) return
  window.clearTimeout(timer)
  checking.value = true
  try {
    const data = await previewCatalogFolders(signal, source.value)
    if (signal.aborted) return
    preview.value = data
    readError.value = ''
    checkedAt.value = formatTime(new Date().toISOString())
  } catch (error) {
    if (!signal.aborted) readError.value = (error as Error).message
  } finally {
    checking.value = false
    if (!signal.aborted && source.value === 'folder') timer = window.setTimeout(refresh, 5000)
  }
}

function startReview() {
  if (!canReview.value) return
  window.clearTimeout(timer)
  publishError.value = ''
  review.value = preview.value
}

function backToPreview() {
  if (publishing.value) return
  review.value = undefined
  void refresh()
}

async function publish() {
  if (!review.value || publishing.value || signal.aborted) return
  publishing.value = true
  try {
    const result = await publishCatalogFolders(review.value.digest, signal, source.value)
    if (signal.aborted) return
    toast.success('已发布 ' + result.published + ' 项目录变更')
    emit('changed')
    emit('close')
  } catch (error) {
    if (signal.aborted) return
    publishError.value = error instanceof ApiError && error.status === 409
      ? '目录或系统中的定义已变化，本次未发布。请重新核对最新预览。'
      : (error as Error).message
    publishing.value = false
    backToPreview()
  }
}

async function copyDirectory() {
  if (!preview.value) return
  try {
    await navigator.clipboard.writeText(preview.value.directory)
    toast.success('已复制服务器目录')
  } catch {
    directoryInput.value?.select()
    toast.info('已选中路径，请手动复制')
  }
}

watch(source, () => {
  preview.value = undefined
  checkedAt.value = readError.value = publishError.value = ''
  void refresh()
}, { flush: 'sync' })
onMounted(refresh)
onBeforeUnmount(() => { window.clearTimeout(timer); controller.abort() })
</script>

<template>
  <NModal show preset="card" :title="review ? '核对发布范围' : '目录同步'" style="width: min(800px, calc(100vw - 24px))"
    :closable="!publishing" :mask-closable="!publishing" :close-on-esc="!publishing"
    @update:show="value => !value && !publishing && emit('close')">
    <section v-if="review" class="folder-panel" aria-label="发布范围">
      <NAlert type="warning" title="确认后将发布到当前组织">
        共 {{ changes.length }} 项，其中新增 {{ additions }} 项，更新 {{ changes.length - additions }} 项。缺失的文件保留现有版本。
        私有技能仅供所属专家包使用。发布不会运行包内脚本或自动启用外部工具。
      </NAlert>
      <code>{{ review.directory }}</code>
      <ul>
        <li v-for="item in changes" :key="item.path">
          <header>
            <NTag :type="tones[item.action]" size="small">{{ actions[item.action] }}</NTag>
            {{ kinds[item.kind] }} · <strong>{{ item.name }}</strong> <code>{{ item.key }}</code>
          </header>
          <CatalogFolderPluginSummary :item="item" />
          <p v-if="source !== 'folder' && item.action === 'update'">{{ item.reason }}</p>
          <p v-if="item.skills.length">关联技能 · {{ item.skills.join('、') }}</p>
        </li>
      </ul>
      <small>核对期间已暂停自动刷新。预览摘要 <code>{{ review.digest }}</code></small>
    </section>
    <section v-else class="folder-panel" aria-label="目录预览" :aria-busy="checking">
      <div class="folder-line">
        <label>专家包来源
          <select aria-label="专家包来源" v-model="source" :disabled="checking || publishing">
            <option value="folder">组织目录</option>
            <optgroup label="内置 WorkBuddy 插件">
              <option value="core">科研写作与审校</option>
              <option value="research">科研项目</option>
              <option value="funding">科研基金与项目经费</option>
              <option value="special">专题资料研究</option>
              <option value="teams">科研协作</option>
            </optgroup>
          </select>
        </label>
        <NButton size="small" :loading="checking" @click="refresh"><RefreshCw :size="14" />刷新预览</NButton>
        <NButton size="small" @click="emit('zip')">ZIP 导入专家</NButton>
      </div>
      <template v-if="source === 'folder'">
      <strong>当前组织的服务器目录</strong>
      <div v-if="preview" class="folder-line">
        <input ref="directoryInput" :value="preview.directory" aria-label="服务器目录" readonly />
        <NButton size="small" @click="copyDirectory"><Copy :size="14" />复制路径</NButton>
      </div>
      <small>每 5 秒刷新预览，确认后才会发布。<template v-if="checkedAt">上次读取 {{ checkedAt }}</template></small>
      <p>WorkBuddy 独立技能放在 <code>skills/&lt;key&gt;/</code>，专家或专家团放在 <code>plugins/&lt;key&gt;/</code>。请保留完整文件夹和专家包的隐藏清单目录。</p>
      <details class="folder-guide">
        <summary>如何放置技能、专家和专家团模板</summary>
        <p>目录标识 key 长 2 至 64 个字符，以小写字母开头，可含小写字母、数字、连字符和下划线。</p>
        <p>独立技能示例见 <code>examples/workbuddy-skills/</code>。每个技能以 <code>SKILL.md</code> 为入口，YAML 文件头可填写 name、display_name、description、version 等字段。正文写使用说明。</p>
        <p>可保留 <code>references/</code>、<code>templates/</code>、<code>assets/</code>、<code>README.md</code>、<code>_icon.png</code> 或 <code>_icon.jpg</code> 及 <code>_skillhub_meta.json</code>。发布前请检查可读资源清单。<code>scripts/</code> 中的脚本仅归档，工具声明不会自动授予权限。</p>
        <p>专家和专家团示例见 <code>examples/workbuddy-catalog/</code>。</p>
        <p>包根目录保留一份 <code>.codebuddy-plugin/plugin.json</code> 或 <code>.workbuddy-plugin/plugin.json</code>。将入口角色和成员写入 <code>agents/*.md</code>，在清单中用 <code>agentName</code> 或 <code>teamInfo</code> 指定入口和成员。</p>
        <p>私有技能放在包内 <code>skills/&lt;技能名&gt;/SKILL.md</code>，头像放在 <code>avatars/</code>。私有技能不会出现在公共技能库。插件包也可放入 <code>experts/&lt;key&gt;/</code>，<code>teams/&lt;key&gt;/</code> 只接收专家团。</p>
        <p>海工可选扩展字段位于清单的 <code>haigong</code> 对象中。<code>publicSkills</code> 填公共目录技能标识数组，<code>teamExecution</code> 可选 parallel（并行）或 sequential（默认串行）。</p>
        <p>仍支持原有目录格式，参见 <code>examples/catalog-folders/</code>。同一标识只保留一份定义。</p>
        <p><code>skills/&lt;key&gt;/SKILL.md</code> 和 <code>experts/&lt;key&gt;/EXPERT.md</code> 使用 YAML 文件头，填写 name，可选 description。正文写指令，专家可用 <code>skills: [key]</code> 关联技能。</p>
        <p><code>teams/&lt;key&gt;/team.json</code> 填写 name、instructions、members 和 execution，可选 skills。execution 使用 parallel 或 sequential，指令也可写入同级 EXPERT.md。</p>
        <p>原格式引用本目录的公共技能和单个专家。子专家按发布时绑定的技能正文处理委派，单个成员的技能正文合计最多 24,000 字。</p>
        <p>请在对话中粘贴材料。目录版本不直接读取附件，也不会执行包内脚本或自动启用外部工具。</p>
      </details>
      </template>
      <div v-else>
        <strong>{{ preview?.directory || '内置 WorkBuddy 插件' }}</strong>
        <p>只核对此分组。确认后发布到当前组织，保留原有布局。文件读取和交付受成员权限限制，私有技能随包冻结。</p>
        <p v-if="source === 'core'">首批五位可在原 ID 上升级，原会话和公共技能保留。新版使用包内技能，四位写作专家增加包内资料读取，审校专家仅交付独立问题单。</p>
        <p v-if="source === 'teams'">每团的负责人可委派六名包内成员，成员仅分析提供的摘录。不会替换同名的单专家。</p>
      </div>
      <p v-if="publishError" role="alert" class="inline-error">{{ publishError }}</p>
      <p v-if="readError" role="alert" class="inline-error">读取失败，暂时无法发布。{{ readError }}</p>
      <template v-if="preview">
        <div v-if="items.length" class="folder-line" role="status">
          <strong>新增 {{ additions }} 项 · 更新 {{ changes.length - additions }} 项</strong>
          <span v-if="conflicts">请先处理 {{ conflicts }} 项冲突</span>
          <span v-else-if="changes.length && !preview.can_publish">暂时无法发布</span>
          <span v-else>共 {{ items.length }} 项</span>
        </div>
        <p v-else>目录中还没有定义，请参照模板添加文件。</p>
        <article v-for="item in items" :key="item.path" :aria-label="item.name || item.key">
          <header>
            <NTag :type="tones[item.action]" size="small">{{ actions[item.action] }}</NTag>
            <span>{{ kinds[item.kind] }}</span>
            <strong>{{ item.name }}</strong>
            <code>{{ item.key }}</code>
          </header>
          <code>{{ item.path }}</code>
          <p v-if="item.reason" :class="{ warning: item.action === 'conflict' }">{{ item.reason }}</p>
          <p v-if="item.description">{{ item.description }}</p>
          <CatalogFolderPluginSummary :item="item" />
          <p v-if="item.skills.length">关联技能 · {{ item.skills.join('、') }}</p>
          <p v-if="item.members.length">成员（{{ item.execution === 'parallel' ? '并行' : '串行' }}）· {{ item.members.join('、') }}</p>
          <details v-if="item.instructions || item.previous_instructions">
            <summary>查看指令正文</summary>
            <template v-if="item.instructions">本次正文<pre>{{ item.instructions }}</pre></template>
            <template v-if="item.previous_instructions">原有正文<pre>{{ item.previous_instructions }}</pre></template>
          </details>
        </article>
      </template>
    </section>
    <div v-if="review" class="modal-actions">
      <NButton :disabled="publishing" @click="backToPreview">返回预览</NButton>
      <NButton type="primary" :loading="publishing" @click="publish">确认发布 {{ changes.length }} 项</NButton>
    </div>
    <div v-else class="modal-actions">
      <NButton @click="emit('close')">关闭</NButton>
      <NButton type="primary" :disabled="!canReview" @click="startReview">核对发布范围</NButton>
    </div>
  </NModal>
</template>

<style scoped>
.folder-panel { max-height: 65dvh; overflow: auto; display: flex; flex-direction: column; gap: 12px; padding: 2px 4px; overflow-wrap: anywhere; }
.folder-panel > * { flex-shrink: 0; }
.folder-line, header { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.folder-line { justify-content: space-between; }
select { font: inherit; color: var(--text-primary); background: var(--surface); padding: 6px; border-radius: 6px; border: 1px solid var(--border); }
input, .folder-guide, pre { color: var(--text-secondary); background: var(--surface-sunken); border-radius: 8px; padding: 10px; }
input { flex: 1; min-width: 0; border: 1px solid var(--border); font-family: monospace; }
article { border-top: 1px solid var(--border-soft); padding-top: 12px; }
header { margin-bottom: 5px; }
small, code, header span { color: var(--text-muted); font-size: 12px; }
p { margin: 6px 0; color: var(--text-secondary); line-height: 1.7; }
.warning { color: var(--warning); }
summary { cursor: pointer; color: var(--accent); }
summary:focus-visible { outline: 2px solid var(--accent); }
details[open] summary { margin-bottom: 8px; }
pre { white-space: pre-wrap; max-height: 28dvh; overflow: auto; margin: 4px 0 10px; }
ul { margin: 0; padding: 0; list-style: none; }
li { padding: 8px 0; border-bottom: 1px solid var(--border-soft); }
</style>

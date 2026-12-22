<!-- 上传 WorkBuddy 能力包供预览，展示定义与命名冲突，并提交确认后的导入。 -->
<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { NAlert, NButton, NInput, NModal, NSwitch, NTag } from 'naive-ui'
import { FileArchive, Upload } from 'lucide-vue-next'
import { formatBytes } from '../api/client'
import { importCapabilityPackage, previewCapabilityPackage, type CapabilityPackageImport, type CapabilityPackagePreview, type PackageUpdateTarget } from '../api/capabilityPackages'

const props = defineProps<{ show: boolean; target?: PackageUpdateTarget }>()
const emit = defineEmits<{ 'update:show': [value: boolean]; imported: [value: CapabilityPackageImport] }>()
const input = ref<HTMLInputElement>(), file = ref<File | null>(null), namespace = ref('')
const preview = ref<CapabilityPackagePreview | null>(null), error = ref(''), enable = ref(true)
const inspecting = ref(false), saving = ref(false)
// 预检或保存期间锁定导入操作。
const busy = computed(() => inspecting.value || saving.value)
// 有阻断原因时禁止直接启用导入项。
const blocked = computed(() => !!preview.value?.blockers.length)
// 检测预检结果是否提示已有包冲突。
const conflict = computed(() => !!preview.value?.package.conflict)
const sourceConflict = computed(() => preview.value?.source_match?.same_archive === false)
let epoch = 0, controller: AbortController | undefined

// 归档文件或命名空间变化时使旧预览失效，避免提交过期确认。
function invalidate() {
  epoch++; controller?.abort(); controller = undefined
  inspecting.value = false; preview.value = null; error.value = ''
}
// 读取新选中的归档并重置先前的预览与错误。
function selectFile(event: Event) {
  if (saving.value) return
  invalidate()
  const selected = (event.target as HTMLInputElement).files?.[0] || null
  file.value = selected
  if (selected && !/\.(zip|tar\.gz|tgz)$/i.test(selected.name)) { error.value = '请选择 ZIP、tar.gz 或 tgz 实现包'; file.value = null }
  else if (selected && selected.size > 16 * 1024 * 1024) { error.value = '实现包不能超过 16 MB'; file.value = null }
}
// 更新目标命名空间，要求重新预览后才能确认导入。
function setNamespace(value: string) { if (!saving.value) { invalidate(); namespace.value = value } }
// 发起归档预览并只接受与当前文件和命名空间匹配的结果。
async function inspect(upgrade?: PackageUpdateTarget) {
  if (!file.value || busy.value) return
  invalidate()
  const operation = epoch, selected = file.value, current = new AbortController()
  controller = current; inspecting.value = true
  try {
    const result = await previewCapabilityPackage(selected, namespace.value, current.signal, upgrade || props.target)
    if (operation !== epoch || !props.show) return
    preview.value = result
    if (result.blockers.length) enable.value = false
  } catch (e) { if (operation === epoch && !current.signal.aborted) error.value = (e as Error).message }
  finally { if (operation === epoch) { inspecting.value = false; controller = undefined } }
}
function inspectUpgrade() {
  const source = preview.value?.source_match
  if (source?.upgrade_available) void inspect({ id: source.skill_id, expected_version: source.expected_version, kind: 'skill' })
}
// 将预览确认的哈希、命名空间和归档一同提交，成功后通知目录刷新。
async function save() {
  if (!file.value || !preview.value || busy.value || conflict.value || sourceConflict.value
      || ((preview.value.update_target || props.target)?.kind !== 'skill' && (enable.value || props.target) && blocked.value)) return
  const operation = epoch, current = new AbortController()
  controller = current; saving.value = true; error.value = ''
  try {
    const result = await importCapabilityPackage(file.value, preview.value, enable.value, current.signal)
    if (operation !== epoch || !props.show) return
    emit('imported', result); emit('update:show', false)
  } catch (e) { if (operation === epoch && !current.signal.aborted) error.value = (e as Error).message }
  finally { if (operation === epoch) { saving.value = false; controller = undefined } }
}
// 仅在导入未提交或已结束时允许关闭弹窗，避免确认操作中途丢失反馈。
function close() { if (!saving.value) emit('update:show', false) }
// 关闭时废弃预检并重置文件、命名空间与启用状态。
watch(() => props.show, value => {
  if (!value) { invalidate(); saving.value = false; file.value = null; namespace.value = ''; enable.value = true; if (input.value) input.value.value = '' }
})
// 卸载时取消在途预检请求。
onUnmounted(() => { epoch++; controller?.abort() })
</script>

<template>
  <NModal :show="show" preset="card" :title="target ? (target.kind === 'skill' ? '导入技能包修订' : '导入专家包修订') : '导入专家 / Skill 实现包'" class="package-import-modal" :style="{ width: '740px', maxWidth: 'calc(100vw - 28px)' }" :closable="!saving" :mask-closable="!saving" :close-on-esc="!saving" @update:show="/* 弹层请求关闭时执行统一清理。 */ value => { if (!value) close() }">
    <div class="package-import-body" :aria-busy="busy">
      <p class="package-import-intro">先预览包中的角色、技能和依赖，再导入到当前组织。导入不会运行模型或包内脚本。</p>
      <label class="package-import-file"><FileArchive :size="25" /><span><strong>{{ file?.name || '选择 ZIP / tar.gz 实现包' }}</strong><small>{{ file ? formatBytes(file.size) : '支持 WorkBuddy 专家、专家团及独立 Skill 包，最大 16 MB' }}</small></span><input ref="input" type="file" accept=".zip,.tar.gz,.tgz" aria-label="选择专家或Skill实现包" :disabled="saving" @change="selectFile" /></label>
      <label v-if="!target" class="package-import-namespace"><span>命名空间 <small>同一组织内保持唯一，留空时从包名生成</small></span><NInput :value="namespace" :disabled="saving" placeholder="例如 thesis-guide" :maxlength="24" :input-props="{ 'aria-label': '导入命名空间' }" @update:value="setNamespace" /></label>
      <p v-if="error" class="inline-error" role="alert">{{ error }}</p>
      <NButton :disabled="!file || saving" :loading="inspecting" @click="inspect()"><Upload :size="15" />{{ preview ? '重新预览' : '预览实现包' }}</NButton>
      <section v-if="preview" class="package-preview" aria-label="实现包预览">
        <header><div><strong>{{ preview.package.name }}</strong><NTag size="small">v{{ preview.package.version }}</NTag></div><span>{{ preview.package.kind === 'team' ? '专家团' : preview.agents.length ? '专家' : 'Skill' }} · {{ preview.package.file_count }} 个文件</span></header>
        <dl><dt>导入标识</dt><dd>{{ preview.package.namespace }}</dd><dt>内容 SHA-256</dt><dd class="package-hash">{{ preview.package.sha256 }}</dd></dl>
        <p v-if="preview.local_directory" class="package-import-note">本机编辑目录 · {{ preview.local_directory }}。首次导入后自动生成，已有本地文件不会被覆盖。</p>
        <p v-else-if="preview.local_directory === '' && !target" class="package-import-note">本组织尚未配置 ZIP 本地目录，原包仍保存在数据库中。</p>
        <p v-else-if="target && preview.local_directory === ''" class="package-import-note">本地草稿会保留。导入修订后可在“本地文件”中生成独立副本。</p>
        <p v-if="preview.update_target" class="package-import-note">目标 {{ preview.update_target.key }} · 源包 v{{ preview.update_target.previous_source_version }} → v{{ preview.package.version }} · 新增 {{ preview.update_target.added_text_files }} 个文本资源、修改 {{ preview.update_target.changed_text_files }} 个、移除 {{ preview.update_target.removed_text_files }} 个。保存后可在版本页发布。</p>
        <NAlert v-if="sourceConflict" title="已有同源技能" type="info">现有源包 v{{ preview.source_match?.source_version }}。
          <NButton v-if="preview.source_match?.upgrade_available" size="small" @click="inspectUpgrade">预览原技能升级</NButton>
          <span v-else>请先在原技能的版本页发布当前定义，再导入修订。</span>
        </NAlert>
        <NAlert v-else-if="conflict" title="命名空间已被其他内容使用" type="error">请选择不同命名空间后重新预览。</NAlert>
        <NAlert v-else-if="preview.package.existing || preview.source_match?.same_archive" title="此包已经导入" type="info">再次导入会复用现有定义。</NAlert>
        <div v-if="preview.agents.length" class="package-preview-list"><h4>角色（{{ preview.agents.length }}）</h4><article v-for="agent in preview.agents" :key="agent.key"><div><strong>{{ agent.name }}</strong><NTag v-if="agent.is_entry" size="small" :bordered="false">主入口</NTag></div><code>{{ agent.key }}</code><p>{{ agent.description }}</p></article></div>
        <div v-if="preview.skills.length" class="package-preview-list"><h4>{{ preview.package.kind === 'skill' ? '技能库' : '专家包内技能' }}（{{ preview.skills.length }}）</h4><article v-for="skill in preview.skills" :key="skill.key"><strong>{{ skill.name }}</strong><code>{{ skill.key }}</code><p>{{ skill.description }}</p></article></div>
        <p v-if="!preview.skills.length" class="package-import-note">此包没有随包 Skill；专家可使用自己的角色指令运行。</p>
        <NAlert v-if="preview.blockers.length" title="尚未适配的依赖" type="warning"><ul><li v-for="item in preview.blockers" :key="item">{{ item }}</li></ul><p>{{ target ? (target.kind === 'skill' ? '可保存草稿，发布前需补齐依赖。' : '请补齐依赖后重新上传。') : '可先保存为停用定义，补齐依赖后再启用。' }}</p></NAlert>
        <NAlert v-if="preview.warnings.length" title="兼容性说明" type="info"><ul><li v-for="item in preview.warnings" :key="item">{{ item }}</li></ul></NAlert>
        <label v-if="!target" class="package-import-enable">{{ preview.package.kind === 'skill' ? '发布后可用' : '导入后启用' }} <NSwitch v-model:value="enable" :disabled="blocked || saving" :aria-disabled="blocked || saving" aria-label="导入后启用" /></label>
      </section>
    </div>
    <div class="modal-actions"><NButton :disabled="saving" @click="close">取消</NButton><NButton type="primary" :loading="saving" :disabled="!preview || inspecting || conflict || sourceConflict || ((preview?.update_target || target)?.kind !== 'skill' && (enable || !!target) && blocked)" @click="save">{{ preview?.update_target || target ? ((preview?.update_target || target)?.kind === 'skill' ? '保存为技能草稿' : '保存为专家草稿') : preview?.package.existing || preview?.source_match?.same_archive ? '确认已有定义' : preview?.package.kind === 'skill' ? '导入为技能草稿' : enable ? '导入并启用' : '导入为停用定义' }}</NButton></div>
  </NModal>
</template>

<style scoped>
.package-import-body{max-height:68dvh;overflow:auto;padding:0 3px 4px;display:grid;gap:16px}
.package-import-intro,.package-import-note{margin:0;color:var(--text-secondary);font-size:13px;line-height:1.8}
.package-import-file{display:flex;align-items:center;gap:14px;padding:20px;border:1px dashed var(--border-accent);border-radius:12px;background:var(--accent-soft);position:relative;cursor:pointer;color:var(--accent)}
.package-import-file>span{min-width:0;flex:1}.package-import-file strong,.package-import-file small{display:block;overflow-wrap:anywhere}.package-import-file small{margin-top:5px;color:var(--text-muted);font-size:12px}.package-import-file input{position:absolute;inset:0;opacity:0;cursor:pointer;width:100%}.package-import-file:focus-within{outline:2px solid var(--accent);outline-offset:2px}
.package-import-namespace{display:grid;gap:7px;font-size:13px}.package-import-namespace small{margin-left:7px;color:var(--text-muted)}
.package-preview{display:grid;gap:15px;border-top:1px solid var(--border);padding-top:18px}.package-preview header{display:flex;justify-content:space-between;gap:12px;align-items:center}.package-preview header>div{display:flex;gap:9px;align-items:center}.package-preview header>span{font-size:12px;color:var(--text-muted)}
.package-preview dl{display:grid;grid-template-columns:90px minmax(0,1fr);gap:7px;font-size:12px;margin:0}.package-preview dt{color:var(--text-muted)}.package-preview dd{margin:0;overflow-wrap:anywhere}.package-hash{font-family:monospace;font-size:11px}
.package-preview-list h4{margin:0 0 8px;font-size:13px}.package-preview-list article{padding:11px 13px;border:1px solid var(--border-soft);border-radius:8px;margin-top:7px}.package-preview-list article>div{display:flex;align-items:center;gap:8px}.package-preview-list code{display:block;font-size:11px;color:var(--text-muted);overflow-wrap:anywhere;margin-top:4px}.package-preview-list p{font-size:12px;line-height:1.7;margin:5px 0 0;color:var(--text-secondary)}
.package-preview ul{padding-left:18px;margin:0}.package-preview li{overflow-wrap:anywhere;margin:4px 0}.package-import-enable{display:flex;align-items:center;gap:12px;font-size:13px}.package-import-body>.n-button{justify-self:start}
@media(max-width:600px){.package-preview header{align-items:flex-start;flex-direction:column}.package-import-namespace small{display:block;margin:4px 0 0}.package-import-file{padding:15px}.package-preview dl{grid-template-columns:70px minmax(0,1fr)}}
</style>

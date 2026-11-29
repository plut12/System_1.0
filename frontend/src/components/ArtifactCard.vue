<!-- 展示执行产物的名称、格式和状态，并为可访问的文件提供预览与下载。 -->
<script setup lang="ts">
import { computed, ref } from 'vue'
import { ArrowUpRight, Check, Download, FileText, File } from 'lucide-vue-next'
import { useMessage } from 'naive-ui'
import { formatBytes } from '../api/client'
import { downloadAttachment, type Attachment } from '../api/conversation'
import { isMarkdownFile } from '../composables/useDocumentPreview'
import { useAuth } from '../stores/auth'

const props = withDefaults(defineProps<{ file: Attachment; active?: boolean; label?: string; previewEnabled?: boolean }>(), { previewEnabled: true })
const emit = defineEmits<{ preview: [file: Attachment] }>()
const auth = useAuth(), toast = useMessage(), downloading = ref(false)
// 仅在预览已启用且文件为 Markdown 时显示预览入口。
const previewable = computed(() => props.previewEnabled !== false && isMarkdownFile(props.file))
// 文件就绪并有读取权限时才开放文件操作。
const available = computed(() => props.file.status === 'ready' && auth.can('files:read'))
// 从扩展名生成格式标签，缺少扩展名时使用通用标签。
const format = computed(() => props.file.name.split('.').pop()?.toUpperCase() || 'FILE')

// 下载当前可访问的任务产物，并向用户反馈失败原因。
async function download() {
  if (!available.value || downloading.value) return
  downloading.value = true
  try { await downloadAttachment(props.file) } catch (e) { toast.error((e as Error).message) }
  finally { downloading.value = false }
}
// 按产物类型和可用状态进入预览或触发相应文件操作。
function open() { if (previewable.value) emit('preview', props.file); else void download() }
</script>

<template>
  <div class="artifact-card" :class="{ 'is-active': active, 'is-unavailable': !available }">
    <button class="artifact-card-open" type="button" :disabled="!available || downloading" :aria-pressed="previewable ? !!active : undefined"
      :aria-label="`${previewable ? '预览文档' : '下载文件'} ${file.name}`" @click="open">
      <span class="artifact-card-icon"><FileText v-if="previewable" :size="21" /><File v-else :size="21" /><small>{{ format }}</small></span>
      <span class="artifact-card-info"><strong :title="file.name">{{ file.name }}</strong><small>{{ !auth.can('files:read') ? '暂无文件读取权限' : file.status !== 'ready' ? '文件当前不可用' : `${label || '交付文件'} · ${formatBytes(file.size_bytes)}` }}</small></span>
      <Check v-if="active" class="artifact-card-arrow" :size="16" /><ArrowUpRight v-else-if="previewable" class="artifact-card-arrow" :size="16" /><Download v-else class="artifact-card-arrow" :size="16" />
    </button>
    <button v-if="previewable" class="artifact-card-download" type="button" :disabled="!available || downloading" :aria-label="`下载文件 ${file.name}`" :title="`下载 ${file.name}`" @click="download"><Download :size="15" /></button>
  </div>
</template>

<style scoped>
.artifact-card{display:flex;min-width:0;max-width:100%;width:330px;border:1px solid var(--border);border-radius:11px;background:var(--surface);transition:border-color .15s,background .15s;overflow:hidden}
.artifact-card:hover,.artifact-card.is-active{border-color:var(--border-accent);background:var(--accent-soft)}
.artifact-card button{font:inherit;background:transparent;border:0;cursor:pointer;color:var(--text-secondary)}
.artifact-card button:disabled{cursor:not-allowed;opacity:.65}.artifact-card button:focus-visible{outline:2px solid var(--focus-ring);outline-offset:-3px}
.artifact-card-open{display:flex;align-items:center;gap:12px;min-width:0;flex:1;padding:13px;text-align:left}
.artifact-card-icon{display:flex;flex-shrink:0;flex-direction:column;align-items:center;justify-content:center;gap:3px;width:36px;min-height:43px;border-radius:7px;color:var(--accent);background:var(--accent-soft)}
.artifact-card-icon small{font-size:8px;font-weight:700;max-width:34px;overflow:hidden;text-overflow:ellipsis}
.artifact-card-info{flex:1;min-width:0}.artifact-card-info strong{display:block;font-size:13px;font-weight:550;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--text-primary)}
.artifact-card-info>small{display:block;font-size:11px;color:var(--text-muted);margin-top:5px;line-height:1.5}.artifact-card-arrow{flex-shrink:0;color:var(--accent)}
.artifact-card-download{display:flex;align-items:center;justify-content:center;flex-shrink:0;width:37px;border-left:1px solid var(--border-soft)!important}.artifact-card-download:hover{background:var(--surface-hover)}
@media(max-width:520px){.artifact-card{width:100%}}
@media(prefers-reduced-motion:reduce){.artifact-card{transition:none}}
</style>

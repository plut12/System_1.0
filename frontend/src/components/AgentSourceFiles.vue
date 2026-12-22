<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { NButton, NInput } from 'naive-ui'
import { FileCode2, Image as ImageIcon, Search, Undo2 } from 'lucide-vue-next'
import { formatBytes } from '../api/client'
import type { AgentContent } from '../api/agentContent'
import { byteLength, fileKind, maxTextBytes } from '../lib/agentEditor'

const props = defineProps<{ source: AgentContent; locked: boolean }>()
const texts = defineModel<Record<string, string>>('texts', { required: true })
const assets = defineModel<Record<string, string>>('assets', { required: true })
const emit = defineEmits<{ instructions: []; reading: [busy: boolean] }>()
const query = ref(''), selected = ref(props.source.files.find(f => f.skill)?.path || props.source.entry_path)
const message = ref(''), reading = ref(false)
const paths = ref<HTMLElement>()
const matches = computed(() => props.source.files.filter(file =>
  [fileKind(file, props.source.entry_path), file.path, file.role, file.skill].join(' ').toLowerCase().includes(query.value.trim().toLowerCase())))
const file = computed(() => matches.value.find(item => item.path === selected.value) || matches.value[0])
const changed = (path: string) => Object.hasOwn(texts.value, path) || Object.hasOwn(assets.value, path)
const value = computed({
  get: () => file.value ? (Object.hasOwn(texts.value, file.value.path) ? texts.value[file.value.path] : file.value.text || '') : '',
  set: (text: string) => {
    const current = file.value
    if (!current || current.text === null) return
    const next = { ...texts.value, [current.path]: text }
    if (text === current.text) delete next[current.path]
    texts.value = next
  },
})
const size = computed(() => byteLength(value.value))
const avatar = computed(() => {
  const path = props.source.avatar_path
  if (!path) return ''
  const data = assets.value[path] || props.source.avatar
  return data ? 'data:image/png;base64,' + data : ''
})
watch(file, async () => {
  message.value = ''
  await nextTick()
  const container = paths.value
  const selected = container?.querySelector<HTMLElement>('[aria-pressed=true]')
  if (!container || !selected) return
  const box = selected.getBoundingClientRect(), viewport = container.getBoundingClientRect()
  if (box.left < viewport.left || box.right > viewport.right) container.scrollLeft += box.left - viewport.left
  if (box.top < viewport.top || box.bottom > viewport.bottom) container.scrollTop += box.top - viewport.top
}, { immediate: true })
function restore() {
  const path = file.value.path
  const next = { ...texts.value }, binary = { ...assets.value }
  delete next[path]
  delete binary[path]
  texts.value = next
  assets.value = binary
  message.value = ''
}
async function upload(event: Event) {
  const input = event.target as HTMLInputElement, picked = input.files?.[0], path = file.value.path
  if (!picked) return
  input.value = ''
  const isAvatar = path === props.source.avatar_path
  if (picked.size > (isAvatar ? 1 : 16) * 1024 * 1024) {
    message.value = isAvatar ? '头像大小不能超过 1 MiB' : '附件大小不能超过 16 MiB'
    return
  }
  reading.value = true
  emit('reading', true)
  try {
    const reader = new FileReader()
    const data = await new Promise<string>((resolve, reject) => {
      reader.onerror = () => reject()
      reader.onload = () => resolve(String(reader.result).split(',')[1])
      reader.readAsDataURL(picked)
    })
    assets.value = { ...assets.value, [path]: data }
    message.value = ''
  } catch { message.value = '读取文件失败，请重新选择' }
  finally { reading.value = false; emit('reading', false) }
}
function select(path: string) { query.value = ''; selected.value = path }
defineExpose({ select })
</script>

<template>
  <div class="source">
    <div class="files">
      <NInput v-model:value="query" size="small" placeholder="搜索文件或用途" clearable
        :input-props="{ 'aria-label': '搜索实现包文件' }"><template #prefix><Search :size="14" /></template></NInput>
      <div ref="paths" class="paths" aria-label="实现包文件列表">
        <button v-for="item in matches" :key="item.path" type="button" :aria-pressed="file?.path === item.path"
          :aria-label="item.path" :title="item.path" :disabled="reading" @click="selected = item.path">
          <component :is="item.text === null ? ImageIcon : FileCode2" :size="15" />
          <span><small>{{ fileKind(item, source.entry_path) }}</small>{{ item.skill || item.role || item.path.split('/').pop() }}</span>
          <i v-if="changed(item.path)" aria-label="已修改" />
        </button>
      </div>
    </div>
    <div v-if="file" class="document">
      <div class="file-bar">
        <strong>{{ file.path }}</strong>
        <NButton v-if="changed(file.path)" size="tiny" text :disabled="locked || reading" @click="restore">
          <Undo2 :size="14" />还原本文件
        </NButton>
      </div>
      <div v-if="file.path === source.entry_path" class="file-note">
        这里只维护 YAML 文件头，可调整角色名称和预载技能。<NButton text type="primary" size="small" @click="emit('instructions')">编辑角色正文</NButton>
      </div>
      <template v-if="file.text !== null">
        <textarea :key="file.path" v-model="value" spellcheck="false" class="file-text"
          :aria-label="'文件内容 ' + file.path" :readonly="locked" />
        <div class="foot" :class="{ warn: size > maxTextBytes }">
          <span>{{ changed(file.path) ? '已修改' : 'UTF-8' }}</span><span>{{ formatBytes(size) }} / 256 KiB</span>
        </div>
      </template>
      <div v-else class="asset">
        <img v-if="avatar && file.path === source.avatar_path" :src="avatar" alt="专家头像预览" />
        <p>{{ changed(file.path) ? '已选择替换文件' : '当前文件 ' + formatBytes(file.size) }}</p>
        <input type="file" :disabled="reading || locked" :aria-label="'替换附件 ' + file.path" @change="upload"
          :accept="file.path === source.avatar_path ? 'image/png,image/jpeg,image/webp' : undefined" />
        <small>{{ file.path === source.avatar_path ? '支持 PNG、JPEG 或 WebP，最大 1 MiB，边长不超过 2048 像素。' : '保存时保留原路径与文件名。' }}</small>
        <p v-if="message" role="alert" class="warn">{{ message }}</p>
      </div>
    </div>
    <p v-else class="empty">没有匹配的文件</p>
  </div>
</template>

<style scoped>
.source { display:grid; grid-template-columns:minmax(155px,25%) minmax(0,1fr); height:clamp(355px,49dvh,580px); border:1px solid var(--border); border-radius:10px; overflow:hidden }
.files,.document { display:flex; flex-direction:column; min-height:0; min-width:0 }
.files { background:var(--surface-sunken); padding:10px; gap:8px; border-right:1px solid var(--border-soft) }
.paths { overflow-y:auto; flex:1; scrollbar-width:thin }
.paths button { display:flex; gap:7px; align-items:center; width:100%; border:0; padding:8px; border-radius:6px; background:transparent; color:var(--text-secondary); font-size:12px; text-align:left }
.paths button span { white-space:nowrap; text-overflow:ellipsis; overflow:hidden }
.paths button:hover { background:var(--surface-hover) }
.paths button[aria-pressed=true] { color:var(--accent); background:var(--accent-soft); font-weight:600 }
.paths button:focus-visible { outline-offset:-2px }
.paths small,.asset small { display:block; font-size:11px; color:var(--text-muted); font-weight:400 }
.paths i { width:6px; height:6px; background:var(--accent); border-radius:50%; margin-left:auto; flex:none }
.file-bar,.foot { display:flex; align-items:center; flex-wrap:wrap; gap:6px; justify-content:space-between; padding:10px 14px; font-size:12px; overflow-wrap:anywhere; border-bottom:1px solid var(--border-soft) }
.file-bar strong { flex:1 }
.file-note,.foot { font-size:12px; padding:6px 14px; color:var(--text-muted) }
.foot { border:0; border-top:1px solid var(--border-soft) }
.warn { color:var(--danger) }
.file-text { width:100%; min-height:100px; flex:1; resize:none; border:0; background:var(--surface); color:var(--text-primary); font:13px/1.8 Consolas,var(--font-ui); padding:14px; outline-offset:-2px; tab-size:2 }
.asset,.empty { display:grid; gap:12px; justify-items:center; text-align:center; margin:auto; padding:12px; max-width:100%; overflow:auto }
.asset img { width:100px; height:100px; object-fit:cover; border-radius:18px }
.asset input { max-width:100%; min-width:0; font-size:12px }
@media(max-width:740px) {
  .source { grid-template-columns:minmax(0,1fr); height:clamp(460px,68dvh,680px) }
  .files { border:0; padding:6px; gap:4px }
  .paths { display:flex; overflow-x:auto; flex:auto }
  .paths button { width:135px; flex:none; padding:5px }
  .source { grid-template-rows:auto minmax(0,1fr) }
  .file-bar { max-height:78px; overflow:auto }
}
</style>

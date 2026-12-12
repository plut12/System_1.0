<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef } from 'vue'
import { NButton } from 'naive-ui'
import { ArrowLeft, FileText, Folder, RefreshCw } from 'lucide-vue-next'
import type { Attachment } from '../api/conversation'
import { referenceDirectoryFile, type DirectoryHandle } from '../lib/browserDirectories'
import { useAuth } from '../stores/auth'

const props = defineProps<{ root: DirectoryHandle; spaceId: string; disabled?: boolean; archived: boolean }>()
const emit = defineEmits<{ reference: [file: Attachment] }>()
const auth = useAuth()
const folders = shallowRef<DirectoryHandle[]>([props.root])
const entries = shallowRef<(DirectoryHandle | FileSystemFileHandle)[]>([])
const folder = computed(() => folders.value[folders.value.length - 1])
const path = computed(() => folders.value.map(dir => dir.name).join(' / '))
const permission = ref<PermissionState>()
const loading = ref(false), reading = ref(''), error = ref('')
let epoch = 0
const canReference = computed(() => !props.disabled && !props.archived && auth.can('files:read') && auth.can('files:write'))

async function list(authorize = false) {
  const current = ++epoch
  entries.value = []
  error.value = ''
  loading.value = true
  try {
    const state = authorize ? await props.root.requestPermission({ mode: 'read' }) : await props.root.queryPermission({ mode: 'read' })
    if (current !== epoch) return
    permission.value = state
    if (state !== 'granted') return
    const children = []
    for await (const child of folder.value.values()) {
      if (current !== epoch) return
      children.push(child)
    }
    if (current === epoch) entries.value = children.sort((a, b) =>
      a.kind === b.kind ? a.name.localeCompare(b.name, 'zh-CN', { numeric: true }) : a.kind === 'directory' ? -1 : 1)
  } catch (e) {
    if (current === epoch) error.value = '无法读取目录，请确认目录仍在原处，并重新授权。' + (e as Error).message
  } finally {
    if (current === epoch) loading.value = false
  }
}
function enter(dir?: DirectoryHandle) {
  folders.value = dir ? [...folders.value, dir] : folders.value.slice(0, -1)
  void list()
}
async function reference(handle: FileSystemFileHandle) {
  if (!canReference.value || reading.value) return
  const current = epoch
  const relative = [...folders.value.slice(1).map(dir => dir.name), handle.name].join('/')
  const ensureCurrent = () => {
    if (current !== epoch || !canReference.value) throw new Error('当前目录或权限已改变')
  }
  reading.value = handle.name
  error.value = ''
  try {
    const file = await handle.getFile()
    ensureCurrent()
    const item = await referenceDirectoryFile(props.spaceId, relative, file, ensureCurrent)
    ensureCurrent()
    emit('reference', item)
  } catch (e) {
    if (current === epoch) error.value = (e as Error).message
  } finally {
    reading.value = ''
  }
}
onMounted(() => list())
onBeforeUnmount(() => { epoch++ })
</script>

<template>
  <section class="browser-directory" aria-label="浏览器本地目录">
    <p>在此浏览原目录。引用文件时，仅将选中的版本保存到工作空间。</p>
    <div class="browser-path">
      <NButton v-if="folders.length > 1" text :disabled="!!reading" aria-label="返回上一级目录" @click="enter()"><ArrowLeft :size="16" /></NButton>
      <strong>{{ path }}</strong>
      <NButton text :disabled="!!reading" aria-label="刷新本地目录" @click="list()"><RefreshCw :size="15" /></NButton>
    </div>
    <p v-if="error" role="alert" class="inline-error">{{ error }}</p>
    <p v-if="loading" role="status">正在读取目录…</p>
    <NButton v-else-if="permission !== 'granted'" size="small" @click="list(true)">授权读取原目录</NButton>
    <p v-else-if="!entries.length && !error">此目录暂无文件</p>
    <ul v-else>
      <li v-for="entry in entries" :key="entry.name">
        <button v-if="entry.kind === 'directory'" type="button" :disabled="!!reading" @click="enter(entry)">
          <Folder :size="16" /><span>{{ entry.name }}</span>
        </button>
        <template v-else>
          <FileText :size="16" /><span>{{ entry.name }}</span>
          <NButton v-if="canReference" text size="small" :loading="reading === entry.name" :disabled="!!reading"
            :aria-label="'引用本地文件 ' + entry.name" @click="reference(entry)">引用</NButton>
        </template>
      </li>
    </ul>
  </section>
</template>
<style scoped>
.browser-directory { margin: 16px 0; overflow-wrap: anywhere; }
.browser-directory p { color: var(--text-secondary); line-height: 1.6; }
.browser-directory .inline-error { color: var(--danger); }
.browser-path, .browser-directory li, .browser-directory li > button:first-child { display: flex; align-items: center; gap: 8px; }
.browser-path strong, .browser-directory li > span { flex: 1; }
.browser-directory ul { list-style: none; padding: 0; }
.browser-directory li { min-height: 38px; border-bottom: 1px solid var(--border-soft); }
.browser-directory li > button:first-child { width: 100%; padding: 8px 0; border: 0; background: none; color: inherit; font: inherit; cursor: pointer; text-align: left; }
.browser-directory svg { flex-shrink: 0; }
</style>

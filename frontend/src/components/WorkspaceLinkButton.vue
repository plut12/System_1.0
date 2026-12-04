<script setup lang="ts">
import { computed, inject, ref } from 'vue'
import { FolderInput } from 'lucide-vue-next'
import { useMessage } from 'naive-ui'
import { api } from '../api/client'
import type { Attachment } from '../api/conversation'
import { refreshWorkspaceNavigation, type WorkspaceEntry, type WorkspaceHost } from '../api/workspaces'
import { useAuth } from '../stores/auth'

const props = defineProps<{ file: Attachment }>()
const emit = defineEmits<{ linked: [file: Attachment] }>()
const host = inject<WorkspaceHost>('project-workspace')
const auth = useAuth(), toast = useMessage(), saving = ref(false)
const space = computed(() => host?.selection.value)
const available = computed(() => space.value && props.file.status === 'ready'
  && props.file.workspace_source_id !== space.value.id && !host?.conversation.value?.project_workspace_archived
  && auth.can('files:read') && auth.can('files:write'))

async function link() {
  const target = space.value, file = props.file
  if (!available.value || !target || saving.value) return
  saving.value = true
  try {
    const entry = await api<WorkspaceEntry>('/workspaces/' + target.id + '/entries', {
      method: 'POST', body: JSON.stringify({kind: 'file', file_id: file.id}),
    })
    if (space.value?.id === target.id && props.file.id === file.id) {
      emit('linked', {...file, workspace_source_id: target.id, workspace_source_name: target.name, workspace_entry_id: entry.id})
      toast.success('已加入工作空间「' + target.name + '」')
    }
    refreshWorkspaceNavigation()
  } catch (error) {
    toast.error((error as Error).message)
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <button v-if="available" type="button" class="icon-button" :disabled="saving"
    :aria-label="'加入当前工作空间 ' + file.name" title="加入当前工作空间" @click="link">
    <FolderInput :size="16" />
  </button>
</template>

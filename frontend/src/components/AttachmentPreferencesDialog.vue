<script setup lang="ts">
import { ref, watch } from 'vue'
import { NButton, NCheckbox, NModal, NRadio, NRadioGroup, useMessage } from 'naive-ui'
import { api } from '../api/client'
import { useAuth } from '../stores/auth'

const show = defineModel<boolean>('show', { required: true })
const auth = useAuth(), toast = useMessage(), saving = ref(false)
const destination = ref<'conversation' | 'space'>('conversation'), readFiles = ref(false)
watch(show, opened => {
  if (opened) {
    destination.value = auth.user?.chat_upload_to_space ? 'space' : 'conversation'
    readFiles.value = !!auth.user?.chat_read_attachments
  }
})
async function savePreferences() {
  saving.value = true
  try {
    await api('/auth/me/attachment-preferences', { method: 'PUT', body: JSON.stringify({
      chat_upload_to_space: destination.value === 'space', chat_read_attachments: readFiles.value,
    }) })
    await auth.refreshUser()
    auth.notifyAuthorizationChange()
    show.value = false
    toast.success('附件设置已保存')
  } catch (error) { toast.error((error as Error).message) }
  finally { saving.value = false }
}
</script>

<template>
  <NModal v-model:show="show" preset="card" title="权限设置" style="width:min(440px,94vw)" :mask-closable="!saving" :closable="!saving" :close-on-esc="!saving">
    <fieldset class="upload-preferences"><legend>新上传的会话附件保存到</legend>
      <NRadioGroup v-model:value="destination" aria-label="附件保存位置" :disabled="saving">
        <NRadio value="conversation">仅当前会话</NRadio><NRadio value="space">会话和文件空间</NRadio>
      </NRadioGroup>
    </fieldset>
    <NCheckbox v-model:checked="readFiles" :disabled="saving">普通问答默认读取附件</NCheckbox>
    <p>每次发送前均可单独选择是否读取。保存位置的修改仅适用于之后上传的附件。</p>
    <template #footer><NButton type="primary" :loading="saving" @click="savePreferences">保存设置</NButton></template>
  </NModal>
</template>

<style scoped>
.upload-preferences{margin:0 0 18px;padding:0;border:0}.upload-preferences legend{margin-bottom:10px;font-weight:600}.upload-preferences .n-radio-group{display:flex;gap:12px;flex-wrap:wrap}
</style>

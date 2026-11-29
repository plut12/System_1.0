<!-- 收集当前密码与新密码并提交修改，向用户反馈校验结果并处理重新登录。 -->
<script setup lang="ts">
import { ref, watch } from 'vue'
import { NButton, NForm, NFormItem, NInput, NModal, useMessage } from 'naive-ui'
import { KeyRound, ShieldCheck } from 'lucide-vue-next'
import { useRouter } from 'vue-router'
import { api } from '../api/client'
import { useAuth } from '../stores/auth'
import { useConversations } from '../stores/conversations'

const props = defineProps<{ show: boolean }>()
const emit = defineEmits<{ 'update:show': [value: boolean] }>()
const auth = useAuth(), chats = useConversations(), router = useRouter(), toast = useMessage()
const currentPassword = ref(''), newPassword = ref(''), confirmation = ref(''), saving = ref(false)
/** 清空密码表单和校验状态，关闭弹窗后不保留敏感输入。 */
function clear() { currentPassword.value = ''; newPassword.value = ''; confirmation.value = '' }
watch(/** 明确声明本监听器的响应式来源，只跟踪相关字段而非整个表单或路由对象。 */ () => props.show, /** 弹窗显示状态变化时清空改密输入，敏感值不跨次打开保留。 */ () => clear())
/** 保存期间阻止关闭，其余情况下清理表单并通知外层更新显示状态。 */
function close(value: boolean) { if (!saving.value) emit('update:show', value) }
/** 验证旧密码及新密码规则后提交，成功时清除已失效登录并要求重新认证。 */
async function submit() {
  if (saving.value) return
  if (!currentPassword.value) { toast.warning('请输入当前密码'); return }
  if (newPassword.value.length < 12 || newPassword.value.length > 128) { toast.warning('新密码需为 12–128 位'); return }
  if (newPassword.value === currentPassword.value) { toast.warning('新密码不能与当前密码相同'); return }
  if (newPassword.value !== confirmation.value) { toast.warning('两次输入的新密码不一致'); return }
  saving.value = true
  try {
    await api('/auth/change-password', { method: 'POST', body: JSON.stringify({ current_password: currentPassword.value, new_password: newPassword.value }) })
    clear(); auth.clear(); chats.items = []; emit('update:show', false)
    toast.success('密码已修改，请使用新密码重新登录')
    await router.replace('/login')
  } catch (e) { toast.error((e as Error).message) }
  finally { saving.value = false }
}
</script>

<template>
  <NModal :show="show" preset="card" title="修改密码" class="form-modal password-settings-modal" :style="{ width: '460px' }" :mask-closable="!saving" :closable="!saving" @update:show="close">
    <div class="settings-intro"><span class="settings-intro-icon"><KeyRound :size="21" /></span><div><strong>保护你的工作账号</strong><p>为账号设置一个新的登录密码。</p></div></div>
    <NForm @submit.prevent="submit">
      <NFormItem label="当前密码"><NInput v-model:value="currentPassword" type="password" show-password-on="click" placeholder="输入当前登录密码" :maxlength="128" :disabled="saving" :input-props="{ 'aria-label': '当前密码', autocomplete: 'current-password' }" /></NFormItem>
      <NFormItem label="新密码"><NInput v-model:value="newPassword" type="password" show-password-on="click" placeholder="12–128 位，请使用不同于当前的密码" :maxlength="128" :disabled="saving" :input-props="{ 'aria-label': '新密码', autocomplete: 'new-password' }" /></NFormItem>
      <NFormItem label="确认新密码"><NInput v-model:value="confirmation" type="password" show-password-on="click" placeholder="再次输入新密码" :maxlength="128" :disabled="saving" :input-props="{ 'aria-label': '确认新密码', autocomplete: 'new-password' }" /></NFormItem>
      <div class="settings-security-note"><ShieldCheck :size="16" /><span>修改成功后，当前账号的所有登录会话将失效，需要重新登录。</span></div>
      <div class="modal-actions"><NButton :disabled="saving" @click="close(false)">取消</NButton><NButton attr-type="submit" type="primary" :loading="saving">确认修改</NButton></div>
    </NForm>
  </NModal>
</template>

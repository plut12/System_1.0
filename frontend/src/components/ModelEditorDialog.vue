<!-- 编辑模型服务地址、类型、生成参数及上下文预算，校验后保存配置。 -->
<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { NButton, NCheckbox, NForm, NFormItem, NInput, NInputNumber, NModal, NSlider, NSwitch, useMessage } from 'naive-ui'
import { KeyRound } from 'lucide-vue-next'
import { api } from '../api/client'
import { modelTypes, type ModelConfig, type ModelProvider, type ModelType } from '../api/models'

const props = defineProps<{ show: boolean; model: ModelConfig | null; initialType: ModelType }>()
const emit = defineEmits<{ 'update:show': [value: boolean]; saved: [model: ModelConfig] }>()
const toast = useMessage(), saving = ref(false)
/** empty: 按当前模型用途建立新的表单值，每次打开都使用独立对象并清空密钥。 */
const empty = () => ({ name: '', model_type: props.initialType, provider: 'ollama' as ModelProvider,
  model_name: '', base_url: 'http://localhost:11434', api_key: '', clear_api_key: false,
  temperature: 0.3 as number | null, max_tokens: 4096 as number | null, context_window_tokens: 32768 as number | null, is_enabled: true, is_default: false })
const form = ref(empty())
const renewFeishu = ref(false)
const feishuRenewal = computed(() => {
  const previous = props.model, next = form.value
  if (!previous?.feishu_renewal || !next.api_key.trim() || !next.is_enabled
      || next.provider !== previous.provider || next.model_type !== previous.model_type
      || next.base_url.trim() !== previous.base_url || next.model_name.trim() !== previous.model_name) return
  return previous.feishu_renewal
})
watch([feishuRenewal, () => form.value.api_key, () => props.show], () => { renewFeishu.value = false })
// 从上下文容量扣除最大输出，求可用输入预算。
const inputBudget = computed(() => form.value.context_window_tokens == null || form.value.max_tokens == null
  ? null : form.value.context_window_tokens - form.value.max_tokens - 1024)
// 聊天模型必须配置足够的上下文容纳预留输出和输入。
const budgetError = computed(() => form.value.model_type !== 'chat' ? '' : inputBudget.value == null
  ? '请填写上下文容量和最大输出' : inputBudget.value < 256
    ? '最大输出必须比上下文容量至少小 1280 token，请降低最大输出或调整上下文容量。' : '')
const sliderTemperature = computed({ get: /** 为温度滑块提供非空显示值，不修改保存时的有效性校验。 */ () => form.value.temperature ?? 0.3, set: /** 把滑块变化同步回温度表单，保持数字输入和滑块一致。 */ (value: number) => { form.value.temperature = value } })
const providers: { value: ModelProvider; label: string }[] = [{ value: 'ollama', label: 'Ollama' }, { value: 'api', label: 'API' }]
/** showGeneration: 只为实际使用生成参数的用途和协议展示输出参数控件。 */
const showGeneration = computed(() => form.value.model_type === 'chat' || (form.value.model_type === 'rerank' && form.value.provider === 'ollama'))
watch(/** 明确声明本监听器的响应式来源，只跟踪相关字段而非整个表单或路由对象。 */ () => props.show, /** 清除密钥或关闭编辑时立即擦除敏感表单值，不回填服务端已保存秘密。 */ value => {
  if (value) {
    const row = props.model
    form.value = row ? { name: row.name, model_type: row.model_type, provider: row.provider,
      model_name: row.model_name, base_url: row.base_url, api_key: '', clear_api_key: false,
      temperature: row.temperature, max_tokens: row.max_tokens, context_window_tokens: row.context_window_tokens || 32768, is_enabled: row.is_enabled, is_default: row.is_default } : empty()
  } else { form.value.api_key = ''; form.value.clear_api_key = false }
})
/** 切换调用协议并仅调整默认根地址，不覆盖用户已填写的自定义地址。 */
function changeProvider(value: ModelProvider) {
  form.value.provider = value
  if (!form.value.base_url || form.value.base_url === 'http://localhost:11434') {
    form.value.base_url = value === 'ollama' ? 'http://localhost:11434' : ''
  }
}
watch(/** 明确声明本监听器的响应式来源，只跟踪相关字段而非整个表单或路由对象。 */ () => form.value.is_enabled, /** 停用模型时同步取消默认选择，保证表单不提交冲突状态。 */ value => { if (!value) form.value.is_default = false })
watch(/** 明确声明本监听器的响应式来源，只跟踪相关字段而非整个表单或路由对象。 */ () => form.value.clear_api_key, /** 清除密钥或关闭编辑时立即擦除敏感表单值，不回填服务端已保存秘密。 */ value => { if (value) form.value.api_key = '' })
/** 保存期间禁止关闭，防止请求结果写入已经丢弃的编辑状态。 */
function close(value: boolean) { if (!saving.value) emit('update:show', value) }
/** 校验名称、地址和参数后创建或更新配置；成功时清空密钥并通知列表刷新。 */
async function save() {
  if (saving.value) return
  const current = form.value
  if (!current.name.trim() || !current.model_name.trim() || !current.base_url.trim()) { toast.warning('请填写显示名称、模型名称和 Base URL'); return }
  try {
    const url = new URL(current.base_url.trim())
    if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password || url.search || url.hash) throw new Error()
  } catch { toast.warning('Base URL 需为不含账号、查询参数或片段的 HTTP(S) 地址'); return }
  const chat = current.model_type === 'chat'
  if (chat && current.temperature === null) { toast.warning('请填写 Temperature'); return }
  if (showGeneration.value && current.max_tokens === null) { toast.warning('请填写最大输出'); return }
  if (budgetError.value) { toast.warning(budgetError.value); return }
  saving.value = true
  const renewal = renewFeishu.value ? feishuRenewal.value?.revision : undefined
  try {
    const model = await api<ModelConfig>(`/model-configs${props.model ? '/' + props.model.id : ''}`, {
      method: props.model ? 'PATCH' : 'POST',
      body: JSON.stringify({ ...current, api_key: current.api_key || null,
        ...(renewal ? { reapprove_feishu_revision: renewal } : {}),
        temperature: chat ? current.temperature : undefined,
        max_tokens: showGeneration.value ? current.max_tokens : undefined,
        context_window_tokens: chat ? current.context_window_tokens : undefined }),
    })
    form.value.api_key = ''
    emit('saved', model); emit('update:show', false)
    toast.success(renewal ? '模型配置已保存，飞书已重新核准此模型' : '模型配置已保存')
  } catch (e) { toast.error((e as Error).message) }
  finally { saving.value = false }
}
</script>

<template>
  <NModal :show="show" preset="card" :title="model ? '编辑模型' : '添加模型'" class="form-modal model-editor-modal" :style="{ width: '760px' }" :mask-closable="!saving" :closable="!saving" @update:show="close">
    <NForm class="model-editor-form" label-placement="left" :label-width="112" @submit.prevent="save">
      <NFormItem label="模型类型">
        <div class="model-choice-group" role="radiogroup" aria-label="模型类型"><label v-for="type in modelTypes" :key="type.value" class="model-choice"><input v-model="form.model_type" type="radio" name="model-type" :value="type.value" :disabled="saving" /><span>{{ type.label }}</span></label></div>
      </NFormItem>
      <NFormItem label="显示名称" required><NInput v-model:value="form.name" :disabled="saving" :maxlength="64" placeholder="如 项目问答模型" :input-props="{ 'aria-label': '显示名称' }" /></NFormItem>
      <NFormItem label="提供方式" required>
        <div class="model-choice-group" role="radiogroup" aria-label="提供方式"><label v-for="provider in providers" :key="provider.value" class="model-choice"><input type="radio" name="model-provider" :checked="form.provider === provider.value" :value="provider.value" :disabled="saving" @change="changeProvider(provider.value)" /><span>{{ provider.label }}</span></label></div>
      </NFormItem>
      <NFormItem label="模型名称" required><NInput v-model:value="form.model_name" :disabled="saving" :maxlength="128" :placeholder="form.provider === 'ollama' ? '如 qwen3:8b / bge-m3:latest' : '填写服务实际提供的模型标识'" :input-props="{ 'aria-label': '模型名称', autocomplete: 'off' }" /></NFormItem>
      <NFormItem label="Base URL" required><div class="model-form-field"><NInput v-model:value="form.base_url" :disabled="saving" :maxlength="2048" :placeholder="form.provider === 'ollama' ? 'http://localhost:11434' : 'https://your-service.example/v1'" :input-props="{ 'aria-label': 'Base URL', autocomplete: 'off' }" /><p class="model-field-hint">{{ form.provider === 'ollama' ? '填写后端可访问的 Ollama 地址；本机服务通常为 http://localhost:11434。' : '使用兼容 API 的服务根地址，例如 https://your-service.example/v1。' }}</p></div></NFormItem>
      <NFormItem label="API Key"><div class="model-form-field"><NInput v-model:value="form.api_key" type="password" show-password-on="click" :disabled="saving || form.clear_api_key" :maxlength="8192" :placeholder="model?.has_api_key ? '已保存，留空保留；输入新值替换' : form.provider === 'ollama' ? '本地免鉴权服务可留空' : '填写服务商提供的 API Key（免鉴权服务可留空）'" :input-props="{ 'aria-label': 'API Key', autocomplete: 'new-password' }" /><div class="model-key-state"><span><KeyRound :size="13" />{{ model?.has_api_key ? '密钥已配置，不会回显' : '密钥加密保存' }}</span><NCheckbox v-if="model?.has_api_key" v-model:checked="form.clear_api_key" :disabled="saving">清除已保存密钥</NCheckbox></div></div></NFormItem>
      <NFormItem v-if="model?.feishu_renewal && (form.api_key.trim() || form.clear_api_key)" label="飞书授权">
        <div class="model-form-field">
          <NCheckbox v-if="feishuRenewal" v-model:checked="renewFeishu" :disabled="saving">
            同时重新核准飞书使用此模型，保留现有连接
          </NCheckbox>
          <p v-if="feishuRenewal" class="model-field-hint">
            {{ feishuRenewal.members ? '原有 ' + feishuRenewal.members + ' 名成员' : '全组织有权限的成员' }}沿用原有 {{ feishuRenewal.actions }} 项动作及技能。模型和服务地址保持不变。
          </p>
          <p v-if="!renewFeishu" class="model-field-hint">保存后，飞书需在「接入管理」重新核准此模型才能继续使用。</p>
        </div>
      </NFormItem>
      <NFormItem v-if="form.model_type === 'chat'" label="Temperature"><div class="model-temperature"><NSlider v-model:value="sliderTemperature" :min="0" :max="2" :step="0.1" :disabled="saving" aria-label="Temperature 滑块" /><NInputNumber v-model:value="form.temperature" :min="0" :max="2" :step="0.1" :precision="1" :disabled="saving" :input-props="{ 'aria-label': 'Temperature' }" /></div></NFormItem>
      <NFormItem v-if="showGeneration" label="最大输出"><NInputNumber v-model:value="form.max_tokens" :min="1" :max="131072" :step="256" :precision="0" :disabled="saving" :input-props="{ 'aria-label': '最大输出' }" /></NFormItem>
      <NFormItem v-if="form.model_type === 'chat'" label="上下文容量"><div class="model-form-field"><NInputNumber v-model:value="form.context_window_tokens" :min="1024" :max="1048576" :step="1024" :precision="0" :disabled="saving" :input-props="{ 'aria-label': '上下文容量' }" /><p class="model-field-hint">保存后用于输入预算，Ollama 调用按此值请求上下文窗口。请填写模型与部署资源实际支持的容量。</p></div></NFormItem>
      <div v-if="form.model_type === 'chat'" class="model-protocol-note" :class="{ 'inline-error': budgetError }" role="status">{{ budgetError || `可用输入预算：${inputBudget?.toLocaleString('zh-CN')} token（已扣除最大输出及 1024 安全余量）。问题、历史消息和知识库片段共用此预算；最大输出不应填写为上下文容量。` }}</div>
      <div v-if="form.model_type === 'rerank'" class="model-protocol-note">{{ form.provider === 'ollama' ? 'Ollama 重排序通过对话模型输出相关性评分，请选择支持对话与 JSON 输出的模型。' : '重排序使用兼容 /rerank 的接口，请确认服务商支持该模型的重排序能力。' }}</div>
      <div class="model-editor-switches"><label><span>启用模型</span><NSwitch v-model:value="form.is_enabled" :disabled="saving" aria-label="启用模型" /></label><label><span>设为默认</span><NSwitch v-model:value="form.is_default" :disabled="saving || !form.is_enabled" aria-label="设为默认" /></label></div>
      <div class="modal-actions"><NButton :disabled="saving" @click="close(false)">取消</NButton><NButton attr-type="submit" type="primary" :loading="saving">保存</NButton></div>
    </NForm>
  </NModal>
</template>

<!-- 读取所选专家的执行器类型，将会话交给学术、文稿或导入专家页面。 -->
<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'
import { NButton, NSpin } from 'naive-ui'
import { manuscriptOptions, type ManuscriptOptions } from '../../api/agents'
import type { Conversation } from '../../stores/conversations'
import type { Attachment } from '../../api/conversation'
import type { InitialExpertSubmission } from '../../lib/conversationDrafts'
import ManuscriptConversationView from './ManuscriptConversationView.vue'
import AcademicConversationView from '../academic/AcademicConversationView.vue'
import ImportedExpertConversationView from './ImportedExpertConversationView.vue'
const props = defineProps<{ conversation: Conversation; initialDraft?: string; initialAttachments?: Attachment[]; initialSubmission?: InitialExpertSubmission; launching?: boolean }>()
const emit = defineEmits<{ 'agent-change': [key: string | null, draft: string, modelId: string | null, attachments: Attachment[], releaseId?: string]; 'initial-submit-consumed': [] }>()
const options = ref<ManuscriptOptions | null>(null), error = ref(''), loading = ref(true)
let alive = true
// 读取专家实际绑定的执行器，按返回结果选择会话组件并处理加载失败。
async function load() {
  loading.value = true; error.value = ''
  try {
    const data = await manuscriptOptions(props.conversation.agent_key || 'manuscript', props.conversation.expert_release_id ? props.conversation.id : undefined)
    if (alive) options.value = data
  }
  catch (e) { if (alive) error.value = (e as Error).message }
  finally { if (alive) loading.value = false }
}
onMounted(load)
// 组件卸载后禁止在途响应继续更新专家界面。
onUnmounted(() => { alive = false })
</script>
<template>
  <NSpin v-if="loading" class="agent-chat-loading" :show="true" />
  <p v-else-if="error" class="inline-error" role="alert">{{ error }} <NButton text @click="load">重试</NButton></p>
  <AcademicConversationView v-else-if="options?.executor_key?.startsWith('academic_')" :conversation="conversation" :initial-draft="initialDraft" :initial-attachments="initialAttachments" :launching="launching" :options="options" @agent-change="/* 切换专家时一并移交草稿、模型和附件。 */ (key, text, model, files, releaseId) => emit('agent-change', key, text, model, files, releaseId)" />
  <ImportedExpertConversationView v-else-if="options?.executor_key === 'workbuddy'" :conversation="conversation" :initial-draft="initialDraft" :initial-attachments="initialAttachments" :initial-submission="initialSubmission" :launching="launching" :options="options" @initial-submit-consumed="emit('initial-submit-consumed')" @agent-change="/* 切换专家时一并移交草稿、模型和附件。 */ (key, text, model, files, releaseId) => emit('agent-change', key, text, model, files, releaseId)" />
  <ManuscriptConversationView v-else-if="options?.executor_key === 'manuscript'" :conversation="conversation" :initial-draft="initialDraft" :initial-attachments="initialAttachments" :launching="launching" @agent-change="/* 切换专家时一并移交草稿、模型和附件。 */ (key, text, model, files, releaseId) => emit('agent-change', key, text, model, files, releaseId)" />
  <p v-else role="alert" class="inline-error">此专家的执行流程尚未接入，请联系管理员。</p>
</template>

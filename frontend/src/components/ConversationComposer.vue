<!-- 管理会话输入、模型与专家选择、附件和语音输入，并向会话页面提交草稿。 -->
<script setup lang="ts">
import { computed, h, inject, nextTick, onMounted, onUnmounted, ref, useId, watch } from 'vue'
import { useRouter } from 'vue-router'
import { NButton, NCheckbox, NInput, NModal, NPagination, NPopover, NSelect, NSpin, NTooltip, useMessage } from 'naive-ui'
import { ArrowUp, Bot, Check, ChevronDown, FilePenLine, FileText, FolderOpen, Layers, ListChecks, MessageCircle, Mic, MicOff, RefreshCw, Settings2, Sparkles, Square, Undo2, X } from 'lucide-vue-next'
import FileMentionMenu from './FileMentionMenu.vue'
import type { WorkspaceHost } from '../api/workspaces'
import WorkspaceControl from './WorkspaceControl.vue'
import WorkspaceLinkButton from './WorkspaceLinkButton.vue'
import IntegrationSourcePicker from './IntegrationSourcePicker.vue'
import type { FeishuWrite, SourceRef } from '../lib/conversationDrafts'
import ComposerAddMenu from './ComposerAddMenu.vue'
import ComposerSkillTag from './ComposerSkillTag.vue'
import ComposerModeOptions from './ComposerModeOptions.vue'
import ExpertPickerModal from './ExpertPickerModal.vue'
import PermissionModeControl from './PermissionModeControl.vue'
import KnowledgePickerModal from './KnowledgePickerModal.vue'
import { api, formatBytes, type Page } from '../api/client'
import type { Attachment, ChatMode, ChatModel, ChatSkill } from '../api/conversation'
import { codeInputError, matchesSkill, sameSkill, skillChoice, skillUnavailableReason, type CapabilityChoice } from '../api/turnCapabilities'
import { enhancePrompt } from '../api/promptEnhancement'
import { useAuth } from '../stores/auth'
import type { KnowledgeBase } from '../api/rag'
import { useSpeechInput } from '../composables/useSpeechInput'
import { textLength } from '../lib/textLength'

const props = withDefaults(defineProps<{
  draft: string; attachments: Attachment[]; modelId: string | null; models: ChatModel[]; scopeKey: string
  busy: boolean; modelSaving: boolean; optionsLoading: boolean; optionsError: string; unavailableModel: boolean
  readAttachments?: boolean
  landing?: boolean
  askFilesEnabled?: boolean
  conversationId?: string
  draftFullAccess?: boolean
  generating: boolean; stopping?: boolean; allowDraftWhileBusy?: boolean
  connectionPicker?: boolean; source?: SourceRef; sourceBlocked?: string; sourcePlan?: boolean
  feishuWrite?: FeishuWrite
  turnPicker?: boolean; turnLabel?: string; codeTask?: boolean
  agent?: { name: string; key?: string; releaseId?: string }
  expertDraft?: boolean
  agentFiles?: boolean; attachmentSubmitLabel?: string; placeholder?: string; hint?: string; agentSettingsLabel?: string; agentFilesUnavailableReason?: string
  agentChangeDisabledReason?: string
  skills?: ChatSkill[]; selectedSkill?: ChatSkill | null
  turnSkill?: CapabilityChoice; canPinSkill?: boolean; customQuery?: boolean
  mode?: ChatMode
  knowledge?: KnowledgeBase[]; knowledgeIds?: string[]
  applyKnowledge?: (ids: string[]) => Promise<void>
}>(), { draftFullAccess: undefined })
const emit = defineEmits<{
  'update:source': [value: SourceRef | undefined]
  'update:feishuWrite': [value: FeishuWrite | undefined]
  'turn-picker': [filter?: 'expert' | 'skill', command?: { draft: string; remaining: string }]
  'remove-turn-skill': []; 'pin-skill': []
  'update:readAttachments': [value: boolean]
  'update:draftFullAccess': [value: boolean]
  'update:draft': [value: string]; 'update:attachments': [value: Attachment[]]; 'model-change': [value: string | null]
  save: []; 'save-only': []; stop: []; 'refresh-models': []; 'upload-state': [value: boolean]
  'agent-settings': []
  'agent-change': [key: string, releaseId: string | undefined, name: string]
  'agent-remove': []
  'skill-change': [value: string | null]
  'mode-change': [mode: ChatMode]
  'knowledge-change': [ids: string[]]
}>()
const auth = useAuth(), router = useRouter(), toast = useMessage()
const permissionBlocked = ref(false)
const workspacePending = ref(false)
const mentionMenu = ref<InstanceType<typeof FileMentionMenu>>()
const expertContext = computed(() => !!props.agent || !!props.expertDraft)
const needsExpert = computed(() => !!props.expertDraft && !props.agent)
const contextPending = computed(() => permissionBlocked.value || workspacePending.value || mentionMenu.value?.resolving
  || needsExpert.value || (expertContext.value && props.optionsLoading))
const contextBarId = useId()
const fileInput = ref<HTMLInputElement>(), uploading = ref(false), uploadName = ref('')
const textInput = ref<HTMLTextAreaElement>()
const skillTag = ref<InstanceType<typeof ComposerSkillTag>>()
const skillPrefix = ref<HTMLElement>()
const activeSkill = computed(() => props.turnSkill || (props.selectedSkill ? skillChoice(props.selectedSkill) : undefined))
const skillDescription = computed(() => props.selectedSkill?.description
  ?? props.skills?.find(item => sameSkill(props.turnSkill?.selection, item))?.description)
const draftLimit = computed(() => props.agent ? 6000 : 20000)
const draftSize = computed(() => textLength(props.draft))
const nearLimit = computed(() => draftSize.value >= draftLimit.value * 0.9)
const lengthWarning = ref('')
let beforeEdit: { text: string; start: number; end: number; direction: HTMLTextAreaElement['selectionDirection'] } | undefined

function rememberEdit(event: Event) {
  const input = event.currentTarget as HTMLTextAreaElement
  beforeEdit = { text: input.value, start: input.selectionStart, end: input.selectionEnd, direction: input.selectionDirection }
}
function exceedsLimit(text: string) {
  const excess = textLength(text) - draftLimit.value
  if (excess <= 0) return false
  lengthWarning.value = `最多 ${draftLimit.value.toLocaleString('en-US')} 字，本次超出 ${excess.toLocaleString('en-US')} 字，请精简后重试。`
  return true
}
function checkInsertion(event: Event, inserted: string) {
  const input = event.currentTarget as HTMLTextAreaElement
  // DOM 选区使用 UTF-16 下标。先替换选区、统一换行，再按服务端的 Unicode 码点口径计数。
  const next = input.value.slice(0, input.selectionStart) + inserted.replace(/\r\n?/g, '\n') + input.value.slice(input.selectionEnd)
  if (exceedsLimit(next)) event.preventDefault()
  else lengthWarning.value = ''
}
function beforeInput(event: InputEvent) {
  if (event.isComposing || event.inputType.includes('Composition')) return
  rememberEdit(event)
  if (!event.cancelable) return
  if (event.inputType === 'insertText' && event.data !== null) checkInsertion(event, event.data)
  else if (event.inputType === 'insertLineBreak') checkInsertion(event, '\n')
}
function onPaste(event: ClipboardEvent) {
  rememberEdit(event)
  if (event.clipboardData && event.cancelable) checkInsertion(event, event.clipboardData.getData('text/plain'))
}
// v-model 在输入法确认后交付完整文本。未提供可取消 beforeinput 的编辑也在此整次验收。
const typedDraft = computed({
  get: () => props.draft,
  set(value: string) {
    const original = beforeEdit
    beforeEdit = undefined
    if (exceedsLimit(value)) {
      const input = textInput.value
      if (input) {
        input.value = original?.text ?? props.draft
        if (original) input.setSelectionRange(original.start, original.end, original.direction)
      }
      return
    }
    if (value !== props.draft) updateDraft(value)
    else if (original) lengthWarning.value = ''
  },
})
watch(() => [props.scopeKey, props.draft, draftLimit.value], () => {
  lengthWarning.value = ''
  beforeEdit = undefined
})
const modelAnchor = ref<HTMLElement>()
const modelMenuId = 'conversation-model-options'
const modelMenuStyle = ref<Record<string, string>>({})
/** 宽菜单从模型按钮向上展开；两侧空间不足时平移到视口内。 */
function positionModelMenu() {
  const rect = modelAnchor.value?.getBoundingClientRect()
  if (!rect) return
  const width = Math.min(360, window.innerWidth - 32)
  const left = Math.max(16, Math.min(rect.right - width, window.innerWidth - width - 16))
  // 下拉框可能自动翻转对齐方向，需按实际弹出位置设置偏移。
  modelMenuStyle.value = {
    '--composer-menu-start': `${left - rect.left}px`,
    '--composer-menu-end': `${left - (rect.right - width)}px`,
    '--composer-menu-center': `${left - (rect.left + (rect.width - width) / 2)}px`,
  }
}
const sourcePicker = ref<InstanceType<typeof IntegrationSourcePicker>>()
const feishuEntry = computed(() => router.currentRoute.value.path === '/' && router.currentRoute.value.query.integration === 'feishu')
const addMenu = ref<InstanceType<typeof ComposerAddMenu>>(), expertPickerOpen = ref(false)
type ToolbarMenu = 'add' | 'mode' | 'workspace' | 'permission'
const toolbarMenu = ref<ToolbarMenu | null>(null)
const modeTrigger = ref<HTMLButtonElement>(), modePanel = ref<HTMLElement>()
const expertActionsOpen = ref(false)
const expertActionsMenu = ref<HTMLElement>(), expertActionsTrigger = ref<HTMLButtonElement>()
const expertMenuPoint = ref<{ x: number; y: number; placement: 'top' | 'top-start' }>({ x: 0, y: 0, placement: 'top-start' })
const knowledgePickerOpen = ref(false)
// 知识库超过三个时只直接展示前两个，其余折叠。
const visibleKnowledgeIds = computed(() => (props.knowledgeIds || []).length > 3 ? props.knowledgeIds!.slice(0, 2) : props.knowledgeIds || [])
const enhancing = ref(false), enhancement = ref<{ original: string; current: string } | null>(null)
const speech = useSpeechInput({
  // 为语音输入提供最新草稿文本。
  draft: () => props.draft, /* 提供当前草稿范围，使识别结果只写回对应会话。 */ scopeKey: () => props.scopeKey,
  // 提交、上传、保存模型或增强文本期间暂停输入操作。
  disabled: () => props.busy || uploading.value || props.modelSaving || enhancing.value,
  // 根据专家会话或普通会话选择草稿字数上限。
  maxLength: () => draftLimit.value,
  // 读取当前选区，供语音识别在光标处插入文本。
  selection: () => textInput.value ? { start: textInput.value.selectionStart, end: textInput.value.selectionEnd } : undefined,
  // 写回识别结果，在输入框刷新后恢复插入点。
  update: (value, cursor) => {
    updateDraft(value)
    // 等待输入框完成更新后设置光标位置。
    void nextTick(() => textInput.value?.setSelectionRange(cursor, cursor))
  },
})
const { active: speechActive, state: speechState, interim: speechInterim, error: speechError } = speech
// 根据识别状态显示启动或停止语音的操作名称。
const speechLabel = computed(() => speechActive.value ? '停止语音输入' : '语音输入')
// 忙碌时禁止开始识别，已开始的识别仍可停止。
const speechDisabled = computed(() => !speechActive.value && (props.busy || uploading.value || props.modelSaving || enhancing.value))
/** 快捷键只作用于当前输入区，避免在其他页面拦截浏览器快捷键。 */
function speechKeydown(event: KeyboardEvent) {
  if (event.isComposing) return
  if ((event.ctrlKey || event.metaKey) && !event.shiftKey && !event.altKey && event.key.toLowerCase() === 'd') {
    event.preventDefault()
    if (!event.repeat && !speechDisabled.value) speech.toggle()
  } else if (event.key === 'Escape' && speechActive.value) { event.preventDefault(); speech.cancel() }
}
let enhancementController: AbortController | undefined, enhancementEpoch = 0
/** 按当前状态提供取消、恢复和增强动作的可访问名称。 */
const enhancementLabel = computed(() => enhancing.value ? '取消增强' : enhancement.value ? '恢复原文' : '增强提示词')
/** 恢复不依赖模型；新的增强必须有有效模型及非空草稿。 */
const enhancementDisabled = computed(() => props.busy || uploading.value || props.modelSaving || speechActive.value || (!enhancing.value && !enhancement.value
  && (!props.draft.trim() || !props.modelId || props.unavailableModel || props.optionsLoading)))
const enhancementTooltipStyle = { background: 'var(--surface)', color: 'var(--text-secondary)', border: '1px solid var(--border-soft)' }
/** 中止旧请求并使已返回但尚未应用的结果失效，保留用户正在编辑的草稿。 */
function cancelEnhancement() {
  enhancementEpoch++
  enhancementController?.abort(); enhancementController = undefined; enhancing.value = false
}
/** 用户继续编辑时取消在途润色；润色后的手动修改仍允许恢复最初原文。 */
function updateDraft(value: string) {
  cancelEnhancement()
  if (!value) enhancement.value = null
  else if (enhancement.value) enhancement.value.current = value
  emit('update:draft', value)
}
/** 调用所选模型完整润色草稿，或无网络请求地恢复准确的原始输入。 */
async function enhanceOrRestore() {
  if (enhancementDisabled.value) return
  if (enhancing.value) { cancelEnhancement(); return }
  if (enhancement.value) {
    const original = enhancement.value.original
    enhancement.value = null; emit('update:draft', original)
    await nextTick(); textInput.value?.focus()
    return
  }
  const original = props.draft, scope = props.scopeKey, model = props.modelId!, mode = props.mode || 'ask'
  const maxLength = draftLimit.value
  const controller = new AbortController(), epoch = ++enhancementEpoch
  enhancementController = controller; enhancing.value = true; modelMenuOpen.value = false
  try {
    const polished = await enhancePrompt({ model_config_id: model, content: original, max_length: maxLength, chat_mode: mode }, controller.signal)
    if (epoch !== enhancementEpoch || controller.signal.aborted || scope !== props.scopeKey || model !== props.modelId
      || original !== props.draft || props.busy) return
    enhancement.value = { original, current: polished }
    enhancementController = undefined; enhancing.value = false
    emit('update:draft', polished)
    await nextTick(); textInput.value?.focus()
  } catch (error) {
    if (epoch === enhancementEpoch && !controller.signal.aborted) toast.error((error as Error).message)
  } finally {
    if (epoch === enhancementEpoch) { enhancementController = undefined; enhancing.value = false }
  }
}
watch(/** 监听外部草稿替换，防止新建会话、发送或推荐问题继承旧的恢复备份。 */ () => props.draft,
  /** 在途请求只适用于其原稿；组件自身的替换通过 current 保留恢复能力。 */ value => {
    if (enhancing.value) cancelEnhancement()
    if (enhancement.value && value !== enhancement.value.current) enhancement.value = null
  })
watch(/** 会话、模型、模式和外部忙碌状态改变时使在途请求失效。 */ () => [props.scopeKey, props.modelId, props.mode, props.busy],
  /** 保留本会话已完成的备份，进入其他会话时则彻底清理。 */ (value, old) => {
    cancelEnhancement()
    if (value[0] !== old[0]) enhancement.value = null
  })
onUnmounted(/** 离开输入区即取消网络请求，避免旧响应修改下一页面。 */ cancelEnhancement)
let resizeObserver: ResizeObserver | undefined
/** 按实际内容重算文本框高度，避免固定行数裁剪输入或产生无效空白。 */
function resizeInput() {
  const input = textInput.value
  if (!input) return
  // 只缩进首行。长文出现滚动条时将标签放在独立行，避免覆盖滚动中的文字。
  const container = input.parentElement!
  container.classList.remove('skill-stacked')
  if (skillPrefix.value) container.style.setProperty('--skill-indent', (skillPrefix.value.offsetWidth + 8) + 'px')
  input.style.height = '0px'
  input.style.height = `${input.scrollHeight}px`
  if (skillPrefix.value && input.scrollHeight > input.clientHeight + 1) container.classList.add('skill-stacked')
}
watch(skillPrefix, (element, old) => {
  if (old) resizeObserver?.unobserve(old)
  if (element) resizeObserver?.observe(element)
  resizeInput()
}, { flush: 'post' })
watch(/** 明确声明本监听器的响应式来源，只跟踪相关字段而非整个表单或路由对象。 */ () => props.draft, /** 草稿变化后等待 DOM 更新，再按内容调整输入框高度。 */ () => { void nextTick(resizeInput) }, { flush: 'post' })
onMounted(/** 挂载后测量文本框并观察宽度变化，只在布局需要时重新计算高度。 */ () => {
  resizeInput()
  let width = 0
  resizeObserver = new ResizeObserver(/** 尺寸变化时更新实际视口或输入宽度，仅在需要时重排并尊重用户的滚动跟随选择。 */ entries => {
    const inputWidth = entries.find(entry => entry.target === textInput.value)?.contentRect.width
    if (entries.some(entry => entry.target === skillPrefix.value) || (inputWidth !== undefined && inputWidth !== width)) {
      width = inputWidth ?? width
      resizeInput()
    }
    if (modelMenuOpen.value) positionModelMenu()
  })
  if (textInput.value) resizeObserver.observe(textInput.value)
  if (skillPrefix.value) resizeObserver.observe(skillPrefix.value)
  if (modelAnchor.value) resizeObserver.observe(modelAnchor.value)
})
onUnmounted(/** 组件卸载时取消所属观察、订阅或计时资源，并阻止旧异步响应继续写入页面。 */ () => resizeObserver?.disconnect())
defineExpose({ focus: () => textInput.value?.focus(), browseExperts, showSkillSettings: () => skillTag.value?.showSettings() })
const pickerOpen = ref(false), filesLoading = ref(false), filesError = ref('')
const addMenuDisabled = computed(() => props.busy || uploading.value || enhancing.value || pickerOpen.value
  || expertPickerOpen.value || expertActionsOpen.value || knowledgePickerOpen.value)
const modeMenuDisabled = computed(() => addMenuDisabled.value || props.modelSaving)

function setToolbarMenu(menu: ToolbarMenu, open: boolean) {
  if (open) {
    modelMenuOpen.value = false
    toolbarMenu.value = menu
    if (menu === 'mode') void nextTick(() => modePanel.value?.querySelector<HTMLButtonElement>('button[aria-pressed="true"]')?.focus())
  } else if (toolbarMenu.value === menu) toolbarMenu.value = null
}

function modeKey(event: KeyboardEvent) {
  const keys = ['ArrowUp', 'ArrowDown', 'Home', 'End']
  if (!keys.includes(event.key)) return
  const buttons = Array.from(modePanel.value?.querySelectorAll<HTMLButtonElement>('button') || [])
  if (!buttons.length) return
  event.preventDefault()
  const index = buttons.indexOf(document.activeElement as HTMLButtonElement)
  const target = event.key === 'Home' ? 0 : event.key === 'End' ? buttons.length - 1
    : (index + (event.key === 'ArrowDown' ? 1 : -1) + buttons.length) % buttons.length
  buttons[target]?.focus()
}
function closeModeMenu() {
  setToolbarMenu('mode', false)
  modeTrigger.value?.focus()
}

function chooseMode(mode: ChatMode) {
  closeModeMenu()
  emit('mode-change', mode)
}
watch([() => props.scopeKey, () => props.agent, modeMenuDisabled], () => { toolbarMenu.value = null })
watch(() => props.expertDraft, () => { toolbarMenu.value = null; expertPickerOpen.value = false })
function markWorkspaceLink(file: Attachment) {
  emit('update:attachments', props.attachments.map(current => current.id === file.id ? file : current))
}
function addWorkspaceFile(file: Attachment) {
  if (props.codeTask) {
    const issue = codeInputError([...props.attachments.filter(item => item.id !== file.id), file])
    if (issue) { toast.warning(issue); return false }
  }
  const existing = props.attachments.find(f => f.id === file.id)
  if (existing) {
    emit('update:attachments',props.attachments.map(f=>f.id === file.id ? file : f))
  } else if (props.attachments.length < limit) emit('update:attachments',[...props.attachments,file])
  else {toast.warning('每条消息最多添加 10 个附件');return false}
  if (!props.codeTask && props.askFilesEnabled && !expertContext.value && props.mode !== 'plan') emit('update:readAttachments',true)
  void nextTick(()=>textInput.value?.focus())
  return true
}
const modelMenuOpen = ref(false)
/** 将技能选择或移除交给父级持久化，输入区不自行改写会话绑定。 */
function chooseSkill(value: string | null) {
  if (modeMenuDisabled.value) return
  emit('skill-change', value)
  void nextTick(() => textInput.value?.focus())
}
function removeSkill() {
  if (modeMenuDisabled.value) return
  if (props.turnSkill) emit('remove-turn-skill')
  else chooseSkill(null)
}
const slash = ref<{ start: number; end: number; query: string }>()
const activeOption = ref(0)
const skillListId = useId()
const workspace = inject<WorkspaceHost>('project-workspace')
const mentionSpace = computed(() => workspace?.selection.value)
const mentionListId = useId()
const mention = ref<{ start: number; end: number; query: string }>()
const canMention = computed(() => auth.can('files:read') && (!expertContext.value || props.agentFiles)
  && !workspace?.conversation.value?.project_workspace_archived)
const canPickSkill = computed(() => !props.codeTask && props.turnPicker && auth.can('skills:use'))
const mentionDisabled = computed(() => !canMention.value || modeMenuDisabled.value || workspacePending.value)
function detectTokens() {
  detectSlash()
  const input = textInput.value
  if (!input || mentionDisabled.value || input !== document.activeElement || input.selectionStart !== input.selectionEnd) {
    mention.value = undefined
    return
  }
  const end = input.selectionStart
  const prefix = input.value.slice(0, end)
  // 中文正文可以紧跟 @；邮箱地址中的 @ 保持为普通文本。
  const match = prefix.match(/(?:^|[^a-zA-Z0-9_.+%@-])@([^@\r\n]{0,200})$/u)
  if (!match) { mention.value = undefined; return }
  mention.value = { start: end - match[1].length - 1, end, query: match[1] }
  slash.value = undefined
  toolbarMenu.value = null
  modelMenuOpen.value = false
}
function closeMention() {
  mention.value = undefined
  textInput.value?.focus()
}
function acceptMention(file: Attachment) {
  const token = mention.value, input = textInput.value
  if (!token || !input || mentionDisabled.value || input.value.slice(token.start, token.end) !== '@' + token.query
    || (file.workspace_source_id && file.workspace_source_id !== mentionSpace.value?.id)) return
  if (!addWorkspaceFile(file)) return
  updateDraft(input.value.slice(0, token.start) + input.value.slice(token.end))
  closeMention()
  void nextTick(() => input.setSelectionRange(token.start, token.start))
}
watch([() => props.scopeKey, () => props.conversationId, () => mentionSpace.value?.id,
  () => auth.viewEpoch, mentionDisabled], () => { mention.value = undefined })
watch(() => props.draft, value => {
  const token = mention.value
  if (token && value.slice(token.start, token.end) !== '@' + token.query) mention.value = undefined
})
const slashSkills = computed(() => (props.skills || []).filter(skill =>
  !skillUnavailableReason(skill, auth.can('agents:use')) && matchesSkill(skill, slash.value?.query || '')))
watch(slashSkills, () => { activeOption.value = 0 })
function detectSlash() {
  const input = textInput.value
  if (!input || !canPickSkill.value || modeMenuDisabled.value || document.activeElement !== input ||
      input.selectionStart !== input.selectionEnd) { slash.value = undefined; return }
  const end = input.selectionStart
  const match = input.value.slice(0, end).match(/(?:^|\s)\/([\p{L}\p{N}_-]*)$/u)
  // Only complete a standalone token. URLs and paths retain their literal text.
  const tail = input.value.slice(end).match(/^([\p{L}\p{N}_-]*)(?=\s|$)/u)
  if (!match || !tail) { slash.value = undefined; return }
  slash.value = { start: end - match[1].length - 1, end: end + tail[1].length, query: match[1] }
  activeOption.value = 0
}
function acceptSlash(skill?: ChatSkill) {
  const token = slash.value, input = textInput.value
  if (!token || !input || modeMenuDisabled.value || !canPickSkill.value || input.value !== props.draft) return
  const before = input.value.slice(0, token.start), after = input.value.slice(token.end)
  const rest = (!before || /\s$/.test(before)) ? after.replace(/^ /, '') : after
  slash.value = undefined
  if (!skill) { emit('turn-picker', undefined, { draft: input.value, remaining: before + rest }); return }
  updateDraft(before + rest)
  chooseSkill(skill.id)
  void nextTick(() => { input.focus(); input.setSelectionRange(before.length, before.length) })
}
function leaveSlash(event: FocusEvent) {
  if (!(event.currentTarget as HTMLElement).contains(event.relatedTarget as Node | null)) {
    slash.value = undefined
    mention.value = undefined
  }
}
watch([() => props.scopeKey, modeMenuDisabled, canPickSkill], () => { slash.value = undefined })
const fileSearch = ref('')
const files = ref<Attachment[]>([]), fileTotal = ref(0), filePage = ref(1), picked = ref<Attachment[]>([])
let filesEpoch = 0
/** options: 把真实模型列表转换为下拉选项，标记默认项和不可用项。 */
const options = computed(() => props.models.map(/** 更新同用途默认模型的展示状态，其他用途的默认项保持各自独立。 */ model => ({ value: model.id,
  label: `${model.name}${!model.is_available ? '（不可用）' : model.is_default ? ' · 默认' : ''}`,
  disabled: !model.is_available })))
const modelPlaceholder = '选择模型'
const unavailableModelLabel = '当前模型不可用'
const currentModelLabel = computed(() => props.modelId
  ? options.value.find(option => option.value === props.modelId)?.label ?? unavailableModelLabel
  : modelPlaceholder)
const renderCurrentModel = () => h('span', { class: 'composer-model-current' }, currentModelLabel.value)
const fallbackModel = (value: string | number) => ({ value, label: unavailableModelLabel })
// 根据已选模型展示其名称及配置摘要。
const selectedModelTitle = computed(() => {
  // 按配置标识定位已选模型。
  const model = props.models.find(item => item.id === props.modelId)
  return model ? `${model.name} · ${model.model_name} · ${model.provider === 'ollama' ? 'Ollama' : 'API'}${model.is_default ? ' · 默认' : ''}` : '选择对话模型'
})
/** renderModelLabel: 渲染模型显示名及 Ollama/API 来源，失效模型仍可明确展示。 */
const renderModelLabel = (option: { label?: string | number; value?: string | number }) => {
  const model = props.models.find(/** 按稳定标识匹配或排除当前目标，避免标题重名造成错选。 */ row => row.id === option.value)
  return h('span', { class: 'composer-model-label', title: model ? `${model.name} · ${model.model_name}` : String(option.label || '') }, [
    h('span', { class: 'composer-model-name' }, [h('span', String(option.label || '')), h('small', model?.model_name || '')]),
    h('span', { class: 'composer-model-provider' }, model?.provider === 'ollama' ? 'Ollama' : 'API'),
    model?.id === props.modelId ? h(Check, { size: 15, class: 'composer-model-check', 'aria-hidden': true }) : null])
}
const limit = 10
/** 根据当前模式、模型和权限区分规划读取与保存附件。 */
const planFiles = computed(() => !expertContext.value && (props.codeTask || props.mode === 'plan') && auth.can('files:read') && auth.can('agents:use') && !!props.modelId && props.attachments.length > 0)
// 缺少模型或规划不接收当前附件时切换到仅保存模式。
const canReadAskFiles = computed(() => !props.codeTask && props.askFilesEnabled && !expertContext.value && props.mode === 'ask' && !!props.modelId && auth.can('files:read') && props.attachments.length > 0)
const chooseAttachmentUse = computed(() => canReadAskFiles.value && !props.turnLabel)
const askFiles = computed(() => canReadAskFiles.value && (!chooseAttachmentUse.value || (props.readAttachments ?? auth.user?.chat_read_attachments ?? false)))
const saveOnly = computed(() => !props.modelId || (props.attachments.length > 0 && !planFiles.value && !askFiles.value))
const inputPlaceholder = computed(() => {
  if (props.busy && props.allowDraftWhileBusy) return '可先写下下一条要求，当前任务结束后再发送…'
  if (props.placeholder) return props.placeholder
  if (needsExpert.value) return '描述你要交给专家的任务…'
  if (props.agent) return `告诉${props.agent.name}你的要求，或继续提出修改意见…`
  if (askFiles.value) return '输入想根据附件核实的问题…'
  if (planFiles.value) return '描述希望依据文件完成的任务…'
  if (props.attachments.length) return '添加文字说明，与附件一起保存…'
  if (!props.modelId) return '记录想法，或先选择一个对话模型…'
  if (activeSkill.value) return '输入本次任务要求…'

  const shortcuts = []
  if (canMention.value) shortcuts.push('@ 添加上下文')
  if (canPickSkill.value) shortcuts.push('/ 调用技能')
  return '今天帮你做些什么？' + shortcuts.join('，')
})
/** submitLabel: 按专家、附件保存、规划和 Skill 状态选择真实的提交动作名称。 */
const submitLabel = computed(() => props.turnLabel ? '运行' + props.turnLabel : expertContext.value ? (props.attachments.length && props.attachmentSubmitLabel || '运行专家') : askFiles.value ? '基于文件提问' : planFiles.value ? '用所选文件规划' : saveOnly.value ? (props.attachments.length ? '保存附件' : '保存想法') : props.mode === 'plan' ? '规划并执行' : props.selectedSkill ? '运行技能' : '发送消息')
/** 仅移除当前待保存附件引用，不删除文件空间中的原文件。 */
function remove(id: string) { emit('update:attachments', props.attachments.filter(/** 按稳定标识匹配或排除当前目标，避免标题重名造成错选。 */ file => file.id !== id)) }
/** 校验数量和大小后逐个上传，跨会话响应只保留文件空间记录，不写入新会话草稿。 */
async function upload(event: Event) {
  const input = event.target as HTMLInputElement, incoming = Array.from(input.files || [])
  input.value = ''
  if (!incoming.length || props.busy || uploading.value) return
  if (props.codeTask) {
    const issue = codeInputError([...props.attachments, ...incoming.map(f => ({ name: f.name, size_bytes: f.size, status: 'ready' }))])
    if (issue) { toast.warning(issue); return }
  }
  if (props.attachments.length + incoming.length > limit) { toast.warning('每条消息最多添加 10 个附件'); return }
  if (incoming.some(/** 检查是否存在超过单文件 20 MiB 上限的上传，整批提交前先拒绝。 */ file => file.size > 20 * 1024 * 1024)) { toast.warning('单个附件不能超过 20 MiB'); return }
  const scope = props.scopeKey
  uploading.value = true; emit('upload-state', true)
  try {
    for (const file of incoming) {
      if (scope !== props.scopeKey) break
      uploadName.value = file.name
      const body = new FormData(); body.append('file', file)
      const saved = await api<Attachment>('/files/chat-attachments', { method: 'POST', body })
      if (scope === props.scopeKey) emit('update:attachments', [...props.attachments, saved])
      else toast.info('上传已完成，当前草稿已切换')
    }
  } catch (e) { toast.error((e as Error).message) }
  finally { uploading.value = false; uploadName.value = ''; emit('upload-state', false) }
}
/** 分页加载有权访问的文件，使用请求代次拒绝已关闭或已切换页面的旧结果。 */
async function loadFiles() {
  const epoch = ++filesEpoch
  filesLoading.value = true; filesError.value = ''
  try {
    const data = await api<Page<Attachment>>(`/files?page=${filePage.value}&q=${encodeURIComponent(fileSearch.value.trim())}`)
    if (epoch !== filesEpoch) return
    files.value = data.items; fileTotal.value = data.total
  } catch (e) { if (epoch === filesEpoch) filesError.value = (e as Error).message }
  finally { if (epoch === filesEpoch) filesLoading.value = false }
}
/** 初始化待选附件并打开文件空间面板，已有附件选择继续保留。 */
async function openFiles() {
  if (!auth.can('files:read') || props.busy || uploading.value) return
  picked.value = [...props.attachments]; fileSearch.value = ''; filePage.value = 1; pickerOpen.value = true
  await loadFiles()
}
/** 切换单个文件的待选状态，限制最多十个附件且不重复添加。 */
function toggle(file: Attachment, checked: boolean) {
  if (!checked) picked.value = picked.value.filter(/** 按稳定标识匹配或排除当前目标，避免标题重名造成错选。 */ row => row.id !== file.id)
  else if (picked.value.length < limit) picked.value = [...picked.value, file]
  else toast.warning('每条消息最多添加 10 个附件')
}
/** 把面板勾选结果交给当前输入区，然后关闭选择器，不提前保存消息。 */
function searchFiles() { filePage.value = 1; void loadFiles() }
// 保留文件选择器当前已选附件，关闭弹窗后打开本地上传入口。
function uploadFromPicker() {
  confirmFiles()
  if (!pickerOpen.value) fileInput.value?.click()
}
// 将本次选择的文件一次性传给输入区，关闭文件选择器。
function confirmFiles() {
  const issue = props.codeTask && picked.value.length && codeInputError(picked.value)
  if (issue) { toast.warning(issue); return }
  emit('update:attachments', [...picked.value]); pickerOpen.value = false
}
/** 同步模型下拉显示状态，忙碌期间不弹出选择菜单。 */
function showModels(value: boolean) {
  modelMenuOpen.value = value
  if (value) {
    toolbarMenu.value = null
    positionModelMenu()
    emit('refresh-models')
  }
}
/** 统一 Enter 和按钮提交的忙碌、空输入及上传检查，再把保存或生成交给父级。 */
function submit() {
  if (!props.busy && !contextPending.value && !uploading.value && !enhancing.value && !speechActive.value && (props.draft.trim() || props.attachments.length)) {
    if (askFiles.value && !props.draft.trim()) return
    enhancement.value = null
    if (chooseAttachmentUse.value && !askFiles.value) emit('save-only')
    else emit('save')
  }
}
/** 处理发送快捷键，输入法组合状态不提交，Shift+Enter 保留换行。 */
function keydown(event: KeyboardEvent) {
  if (event.isComposing || event.keyCode === 229) return
  if (event.key === 'Backspace' && !event.repeat && !event.ctrlKey && !event.metaKey && !event.altKey
      && props.turnSkill && !props.draft && !modeMenuDisabled.value) {
    event.preventDefault()
    removeSkill()
    return
  }
  if (mention.value && mentionMenu.value?.keydown(event)) return
  if (slash.value) {
    const options = slashSkills.value
    if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); slash.value = undefined; return }
    if (options.length && ['ArrowUp', 'ArrowDown'].includes(event.key)) {
      event.preventDefault()
      activeOption.value = (activeOption.value + (event.key === 'ArrowUp' ? -1 : 1) + options.length) % options.length
      document.getElementById(skillListId + '-' + activeOption.value)?.scrollIntoView({block: 'nearest'})
      return
    }
    if ((event.key === 'Enter' || (event.key === 'Tab' && options.length)) && !event.shiftKey) {
      event.preventDefault()
      if (options[activeOption.value]) acceptSlash(options[activeOption.value])
      else slash.value = undefined
      return
    }
  }
  if (!props.codeTask && props.turnPicker && !props.draft && !modeMenuDisabled.value && event.key === '/' && !auth.can('skills:use')) {
    event.preventDefault(); emit('turn-picker'); return
  }
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) { event.preventDefault(); submit() }
}
/** 在当前会话上浏览完整专家目录，草稿和模型继续由原输入区保留。 */
function browseExperts() {
  if (props.busy || props.modelSaving || uploading.value || enhancing.value || props.agentChangeDisabledReason || !auth.can('agents:use') || !auth.can('chat:use')) return
  expertPickerOpen.value = true
}
/** 专家选择和写作设置分开；移除只撤下当前选择，不删除专家定义或原会话。 */
function expertAction(action: 'change' | 'settings' | 'remove') {
  if (props.busy || props.modelSaving || uploading.value || enhancing.value) return
  if (action !== 'settings' && props.agentChangeDisabledReason) { toast.info(props.agentChangeDisabledReason); return }
  expertActionsOpen.value = false
  if (action === 'change') browseExperts()
  else if (action === 'settings') emit('agent-settings')
  else emit('agent-remove')
}
// 处理专家操作菜单的键盘退出及焦点恢复，使键盘导航可继续。
function expertMenuKey(event: KeyboardEvent) {
  if (event.key === 'Escape') {
    event.preventDefault(); event.stopPropagation(); expertActionsOpen.value = false; expertActionsTrigger.value?.focus()
    return
  }
  if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) return
  event.preventDefault()
  const buttons = [...expertActionsMenu.value?.querySelectorAll<HTMLButtonElement>('button:not(:disabled)') || []]
  const current = buttons.indexOf(document.activeElement as HTMLButtonElement)
  const next = event.key === 'Home' ? 0 : event.key === 'End' ? buttons.length - 1
    : (current + (event.key === 'ArrowDown' ? 1 : -1) + buttons.length) % buttons.length
  buttons[next]?.focus()
}
/** 窄屏按视口居中定位，避免标签靠左时宽菜单伸出右侧；纵向仍锚定标签。 */
function positionExpertMenu() {
  const rect = expertActionsTrigger.value?.getBoundingClientRect()
  if (!expertActionsOpen.value || !rect) return
  expertMenuPoint.value = window.innerWidth <= 640
    ? { x: window.innerWidth / 2, y: rect.top, placement: 'top' }
    : { x: rect.left, y: rect.top, placement: 'top-start' }
}
// 菜单打开后重新定位并将焦点移至首个可用操作。
watch(expertActionsOpen, open => {
  positionExpertMenu()
  if (open) /* 让键盘用户直接操作首个可用菜单项。 */ void nextTick(() => expertActionsMenu.value?.querySelector<HTMLButtonElement>('button:not(:disabled)')?.focus())
})
// 挂载时监听视口变化以更新专家菜单位置。
onMounted(() => window.addEventListener('resize', positionExpertMenu))
// 卸载时移除专家菜单的窗口监听。
onUnmounted(() => window.removeEventListener('resize', positionExpertMenu))
// 挂载时监听视口变化以更新模型菜单位置。
onMounted(() => window.addEventListener('resize', positionModelMenu))
// 卸载时移除模型菜单的窗口监听。
onUnmounted(() => window.removeEventListener('resize', positionModelMenu))
// 上下文或可操作状态变化时收起专家操作菜单。
watch([() => props.scopeKey, () => props.busy, () => props.modelSaving, uploading, enhancing], () => {
  expertActionsOpen.value = false
})
// 打开知识库选择面板并获取当前会话可用的知识范围。
function openKnowledge() {
  if (!props.applyKnowledge || props.busy || props.modelSaving || uploading.value || enhancing.value || expertContext.value || props.mode === 'plan'
    || !auth.can('rag:read') || !auth.can('chat:use')) return
  knowledgePickerOpen.value = true
  emit('refresh-models')
}
// 把选定的知识库标识传回会话页面，由上层统一保存检索范围。
async function applyKnowledge(ids: string[]) {
  if (!props.applyKnowledge) throw new Error('当前会话暂不可设置知识库')
  await props.applyKnowledge(ids)
}
watch(/** 明确声明本监听器的响应式来源，只跟踪相关字段而非整个表单或路由对象。 */ () => props.scopeKey, /** 会话变化时关闭文件和模型浮层，并废弃旧文件分页响应。 */ () => { pickerOpen.value = false; modelMenuOpen.value = false; filesEpoch++; filesLoading.value = false })
</script>

<template>
  <div class="composer-area conversation-composer">
    <div class="composer-frame" :class="{ 'composer-frame-layered': landing }">
    <form class="composer chat-composer" @submit.prevent="submit" @keydown="speechKeydown">
      <slot name="context" />
      <div v-if="attachments.length || uploading" class="composer-attachments" :aria-label="askFiles ? '待提问附件' : planFiles ? '待规划读取附件' : '待保存附件'">
        <div v-for="file in attachments" :key="file.id" class="draft-attachment"><span class="attachment-file-icon"><FileText :size="19" /></span><span><strong :title="file.name">{{ file.name }}</strong><small>{{ formatBytes(file.size_bytes) }}<template v-if="file.workspace_source_id"> · {{file.workspace_source_name || '项目引用'}}</template><template v-if="!expertContext"> · {{ codeTask ? '授权后只读' : askFiles ? '随问题读取' : planFiles ? '待规划读取' : turnLabel ? '随任务提交' : '仅保存' }}</template></small></span><WorkspaceLinkButton v-if="!codeTask" :file="file" @linked="markWorkspaceLink"/><button type="button" class="icon-button" :aria-label="`移除附件 ${file.name}`" title="从本条消息移除附件" :disabled="busy || uploading" @click="remove(file.id)"><X :size="14" /></button></div>
        <span v-if="uploading" class="upload-progress" role="status"><NSpin :size="14" /> 正在上传 {{ uploadName }}</span>
      </div>
      <div v-if="chooseAttachmentUse" class="composer-attachment-guidance">
        <NCheckbox :checked="!!askFiles" :disabled="busy || uploading || modelSaving || enhancing" @update:checked="value => emit('update:readAttachments', value)">本次读取附件</NCheckbox>
      </div>
      <div v-else-if="planFiles && !codeTask" class="composer-attachment-guidance" role="status">
        <strong>确认计划后将读取所选文件</strong>
        <button type="button" :disabled="busy || contextPending || uploading || modelSaving || enhancing" @click="emit('save-only')">仅保存到会话</button>
      </div>
      <div v-else-if="attachments.length && !expertContext && !turnLabel" class="composer-attachment-guidance" role="status">
        <strong>附件仅保存，不会交给模型分析</strong>
        <span>{{ askFilesEnabled ? '选择可用模型后可基于文件提问。' : '当前可将原件保存到会话。' }}</span>
        <div><button v-if="auth.can('rag:read')" type="button" :disabled="busy || uploading" @click="router.push('/knowledge')">加入知识库后提问</button><button v-if="auth.can('agents:use')" type="button" :disabled="busy || uploading" @click="browseExperts">选择专家查看能力</button></div>
      </div>
      <IntegrationSourcePicker v-if="(connectionPicker || source || feishuWrite || feishuEntry) && auth.can('agents:use')" ref="sourcePicker"
        :model-value="source" :scope="scopeKey" :draft="draft" :disabled="busy || uploading || modelSaving"
        :feishu-write="feishuWrite" :allow-write="!agent && !expertDraft && !turnLabel && !codeTask"
        @write="emit('update:feishuWrite', $event)" @ask="emit('mode-change', 'ask')"
        :requires-plan="!!sourcePlan" :model-label="selectedModelTitle" :model-id="modelId" :models="models"
        :blocked="sourceBlocked || (attachments.length ? '仅支持一份外部来源，请先移除附件。' : '')"
        @plan="emit('mode-change', 'plan')" @example="updateDraft" @update:model-value="emit('update:source', $event)" />
      <slot name="turn-selection" />
      <div class="skill-input" @focusout="leaveSlash">
      <div v-if="activeSkill" ref="skillPrefix" class="skill-prefix">
        <ComposerSkillTag ref="skillTag" :choice="activeSkill" :pinned="!!selectedSkill"
          :description="skillDescription" :can-pin="canPinSkill" :custom-query="customQuery"
          :disabled="modeMenuDisabled" @pin="emit('pin-skill')" @remove="removeSkill">
          <slot name="skill-settings" />
        </ComposerSkillTag>
      </div>
      <FileMentionMenu v-if="mention" ref="mentionMenu" :list-id="mentionListId" :conversation-id="conversationId"
        :space="mentionSpace" :archived="workspace?.conversation.value?.project_workspace_archived"
        :query="mention.query" :attachments="attachments" :limit="limit" @select="acceptMention" @close="closeMention" />
      <div v-if="slash" class="slash-menu">
        <div :id="skillListId" role="listbox" aria-label="本轮可调用技能" class="slash-options">
          <button v-for="(item, i) in slashSkills" :id="skillListId + '-' + i" :key="item.id" type="button" role="option"
            :aria-selected="i === activeOption" :aria-label="item.name + ' ' + (item.release_no ? '发布 v' + item.release_no : 'v' + item.version)"
            :title="item.description + ' · ' + item.key" tabindex="-1" @mousedown.prevent @click="acceptSlash(item)">
            <Layers :size="16" />
            <span><strong>{{ item.name }}</strong><small>{{ item.description || item.key }}</small></span>
            <Check v-if="sameSkill(activeSkill?.selection, item)" :size="15" aria-label="已选" />
            <small>{{ item.release_no ? '发布 v' + item.release_no : 'v' + item.version }}</small>
          </button>
        </div>
        <p v-if="!slashSkills.length" role="status">{{ optionsLoading ? '正在加载技能…' : optionsError || '没有匹配的可用技能' }}</p>
        <button type="button" class="all-capabilities" @mousedown.prevent @click="acceptSlash()">查看全部能力</button>
      </div>
      <label class="sr-only" for="chat-input">输入内容</label>
      <textarea id="chat-input" ref="textInput" v-model="typedDraft" rows="1"
        :aria-controls="mention ? mentionListId : slash ? skillListId : undefined" :aria-activedescendant="mention ? mentionMenu?.activeId : slash && slashSkills.length ? skillListId + '-' + activeOption : undefined"
        :aria-autocomplete="canMention || canPickSkill ? 'list' : undefined"
        :aria-describedby="nearLimit ? 'chat-input-limit chat-input-count' : 'chat-input-limit'"
        :disabled="busy && !allowDraftWhileBusy"
        :placeholder="inputPlaceholder"
        @beforeinput="beforeInput" @paste="onPaste" @compositionstart="rememberEdit" @keydown="keydown"
        @input="!($event as InputEvent).isComposing && detectTokens()" @click="detectTokens"
        @keyup.left="detectTokens" @keyup.right="detectTokens" @keyup.home="detectTokens" @keyup.end="detectTokens"
      />
      </div>
      <p id="chat-input-limit" role="status" aria-atomic="true" class="composer-limit-warning">{{ lengthWarning }}</p>
      <p v-if="nearLimit" id="chat-input-count" class="composer-character-count">{{ draftSize.toLocaleString('en-US') }} / {{ draftLimit.toLocaleString('en-US') }} 字</p>
      <div class="chat-composer-toolbar">
        <div class="composer-tools">
          <!-- 能力标签紧跟添加按钮；对话模式与专家仍使用原有选择及执行流程。 -->
          <ComposerAddMenu ref="addMenu" :connection-picker="connectionPicker" @connection-picker="sourcePicker?.show()" :code-task="codeTask" :suppress-hint="toolbarMenu !== null || modelMenuOpen" :show="toolbarMenu === 'add'" @update:show="setToolbarMenu('add', $event)" :turn-picker="turnPicker" @turn-picker="emit('turn-picker')" :ask-files-enabled="askFilesEnabled" :disabled="addMenuDisabled" :scope-key="scopeKey" :agent="agent" :expert-draft="expertDraft" :show-agent-settings="!!conversationId && !expertDraft" :agent-files="agentFiles" :agent-settings-label="agentSettingsLabel" :agent-files-unavailable-reason="agentFilesUnavailableReason" :mode="mode" @pick-knowledge="openKnowledge" :skills="skills || []" :active-skill="activeSkill?.selection" :options-loading="optionsLoading" :options-error="optionsError" @upload="fileInput?.click()" @pick-files="openFiles" @agent-settings="emit('agent-settings')" @agent-change="(key, releaseId, name) => emit('agent-change', key, releaseId, name)" @skill-change="chooseSkill" @mode-change="emit('mode-change', $event)" @refresh-options="emit('refresh-models')" @browse-agents="browseExperts" @browse-skills="router.push({path:'/agents',query:{tab:'skills', from:conversationId}})" />
          <!-- 在首页移动原有控件，发送首条消息后继续使用同一份空间与权限状态。 -->
          <Teleport defer :to="'#' + contextBarId" :disabled="!landing">
            <WorkspaceControl :show="toolbarMenu === 'workspace'" :disabled="modeMenuDisabled || (!!codeTask && !workspace?.selection.value)"
              @update:show="setToolbarMenu('workspace', $event)" @reference="addWorkspaceFile"
              @focus-input="textInput?.focus()" @blocked="workspacePending = $event" />
            <PermissionModeControl :show="toolbarMenu === 'permission'" :conversation-id="conversationId" :draft-full-access="draftFullAccess"
              :busy="busy || modelSaving || uploading || enhancing" @update:show="setToolbarMenu('permission', $event)"
              @update:draft-full-access="emit('update:draftFullAccess', $event)" @blocked="permissionBlocked = $event" />
          </Teleport>
          <NPopover v-if="!expertContext" :show="toolbarMenu === 'mode'" @update:show="setToolbarMenu('mode', $event)"
            trigger="click" placement="top-start" raw :show-arrow="false" :disabled="modeMenuDisabled">
            <template #trigger>
              <button ref="modeTrigger" type="button" class="composer-mode-context composer-context-button" :class="{ planning: mode === 'plan' }"
                :aria-label="`切换对话模式，当前${mode === 'plan' ? '规划' : '仅问答'}`" aria-haspopup="dialog" :aria-expanded="toolbarMenu === 'mode'"
                :title="mode === 'plan' ? '规划：确认清单后执行，过程中可补充或停止' : '仅问答：回答问题、分析材料和讨论思路'" :disabled="modeMenuDisabled"
                @keydown.down.prevent="setToolbarMenu('mode', true)">
                <ListChecks v-if="mode === 'plan'" :size="15" /><MessageCircle v-else :size="15" />
                <span>{{ mode === 'plan' ? '规划' : '仅问答' }}</span><ChevronDown :size="12" />
              </button>
            </template>
            <div v-if="toolbarMenu === 'mode'" class="composer-add-menu" @keydown="modeKey" @keydown.esc.stop.prevent="closeModeMenu">
              <section ref="modePanel" class="composer-add-panel" role="dialog" aria-label="选择模式">
                <header class="composer-add-panel-heading"><strong>选择模式</strong></header>
                <ComposerModeOptions :mode="mode" @select="chooseMode" />
              </section>
            </div>
          </NPopover>
          <button v-if="needsExpert" type="button" class="composer-context-button" :disabled="busy || modelSaving || uploading || enhancing"
            aria-haspopup="dialog" @click="browseExperts"><Bot :size="16" /><span>选择专家</span><ChevronDown :size="12" /></button>
          <div v-if="agent" class="composer-agent-context"><div class="composer-agent-badge" role="group" aria-label="当前专家">
            <button ref="expertActionsTrigger" type="button" class="composer-agent-label" @click="expertActionsOpen = !expertActionsOpen" @keydown.down.prevent="expertActionsOpen = true" @keydown.esc.stop.prevent="expertActionsOpen = false" :disabled="busy || modelSaving || uploading || enhancing" :aria-label="`当前专家：${agent.name}，更换或调整`" aria-haspopup="menu" :aria-expanded="expertActionsOpen" :title="agent.name"><FilePenLine :size="16" /><span>{{ agent.name }}</span><ChevronDown :size="12" /></button>
            <NPopover v-model:show="expertActionsOpen" trigger="manual" :placement="expertMenuPoint.placement" :x="expertMenuPoint.x" :y="expertMenuPoint.y" raw :show-arrow="false" :disabled="busy || modelSaving || uploading || enhancing" @clickoutside="expertActionsOpen = false">
              <div ref="expertActionsMenu" class="composer-expert-actions" @keydown="expertMenuKey" role="menu" aria-label="专家操作"><div class="composer-expert-actions-heading"><FilePenLine :size="17" /><strong>{{ agent.name }}</strong></div>
                <button type="button" role="menuitem" :disabled="!!agentChangeDisabledReason || !auth.can('agents:use')" :title="agentChangeDisabledReason" @click="expertAction('change')"><RefreshCw :size="16" /><span>更换专家<small>{{ conversationId && !expertDraft ? '带入当前草稿，在新会话继续' : '更新当前草稿的专家' }}</small></span></button>
                <button v-if="conversationId && !expertDraft" type="button" role="menuitem" @click="expertAction('settings')"><Settings2 :size="16" /><span>{{ agentSettingsLabel || '写作设置' }}<small>{{ agentSettingsLabel ? '查看专家能力和材料用法' : '调整当前会话的写作信息' }}</small></span></button>
                <button type="button" role="menuitem" :disabled="!!agentChangeDisabledReason" :title="agentChangeDisabledReason" @click="expertAction('remove')"><X :size="16" /><span>移除专家<small>{{ conversationId && !expertDraft ? '带入普通问答，原会话保留' : '保留草稿内容' }}</small></span></button>
                <p v-if="conversationId && !expertDraft">{{ agentChangeDisabledReason || '更换或移除后，原会话的资料和稿件仍可查看。' }}</p>
              </div>
            </NPopover>
            <button type="button" class="composer-agent-remove" aria-label="移除当前专家" :title="agentChangeDisabledReason || '移除当前专家'" :disabled="busy || modelSaving || uploading || enhancing || !!agentChangeDisabledReason" @click.stop="expertAction('remove')"><X :size="13" /></button>
          </div></div>
          <slot name="tools" />
          <div v-if="!agent && knowledgeIds?.length" class="composer-skill-context"><span v-for="id in visibleKnowledgeIds" :key="id" class="composer-skill-chip"><FolderOpen :size="15" /><strong>{{ knowledge?.find(/* 按已选标识匹配知识库选项。 */ item => item.id === id)?.name || '知识库已不可用' }}</strong><button type="button" :aria-label="`移除知识库 ${knowledge?.find(/* 按已选标识查找知识库显示信息。 */ item => item.id === id)?.name || ''}`" :disabled="busy" @click="emit('knowledge-change', knowledgeIds.filter(/* 从当前选择中移除点击的知识库。 */ value => value !== id))"><X :size="13" /></button></span><button v-if="(knowledgeIds?.length || 0) > 3" type="button" class="composer-knowledge-more" :disabled="busy" aria-label="查看全部已选知识库" @click="openKnowledge">另 {{ knowledgeIds!.length - 2 }} 个</button></div>
        </div>
        <div class="composer-submit-tools">
          <NTooltip placement="top" :show-arrow="false" :style="enhancementTooltipStyle">
            <template #trigger><button type="button" class="composer-enhance" :class="{ restored: enhancement, pending: enhancing }" :aria-label="enhancementLabel" :aria-busy="enhancing" :disabled="enhancementDisabled" @click="enhanceOrRestore"><NSpin v-if="enhancing" :size="16" /><Undo2 v-else-if="enhancement" :size="17" /><Sparkles v-else :size="18" /></button></template>
            <span role="tooltip">{{ enhancementLabel }}</span>
          </NTooltip>
          <div ref="modelAnchor" class="composer-model-anchor">
            <!-- 搜索时 Select 会隐藏选中标签。用同一名称保留触发区的自然宽度。 -->
            <span class="composer-model-measure" aria-hidden="true">{{ currentModelLabel }}</span>
            <NSelect class="composer-model-select" placement="top-end" :title="selectedModelTitle" :show="modelMenuOpen"
              :value="modelId" :options="options" :render-label="renderModelLabel" :render-tag="renderCurrentModel"
              :fallback-option="fallbackModel" :disabled="busy || modelSaving || enhancing" :loading="optionsLoading || modelSaving"
              :input-props="{ role: 'combobox', 'aria-label': '选择对话模型', 'aria-expanded': modelMenuOpen, 'aria-autocomplete': 'list', 'aria-controls': modelMenuOpen ? modelMenuId : undefined }"
              :menu-props="{ id: modelMenuId, role: 'listbox', class: 'composer-model-menu', style: modelMenuStyle }"
              :consistent-menu-width="false" filterable clearable :placeholder="modelPlaceholder"
              @update:value="value => emit('model-change', value)" @update:show="showModels">
              <template #empty><div class="composer-no-model">暂无可用对话模型<span>请联系管理员在模型库中添加</span></div></template>
              <template #action><button type="button" class="refresh-chat-models" @click="emit('refresh-models')"><RefreshCw :size="13" /> 刷新模型列表</button></template>
            </NSelect>
          </div>
          <NTooltip placement="top" :show-arrow="false" :style="enhancementTooltipStyle">
            <template #trigger><button type="button" class="composer-voice" :class="{ listening: speechActive }" :aria-label="speechLabel" :aria-pressed="speechActive" aria-keyshortcuts="Control+d Meta+d" :disabled="speechDisabled" @click="speech.toggle()"><NSpin v-if="speechState === 'starting' || speechState === 'stopping'" :size="17" /><MicOff v-else-if="speechActive" :size="18" /><Mic v-else :size="18" /></button></template>
            <span role="tooltip">{{ speechLabel }} · Ctrl / ⌘ + D</span>
          </NTooltip>
          <button v-if="generating" type="button" class="composer-submit composer-stop" aria-label="停止生成" title="停止生成" :disabled="stopping" @click="emit('stop')"><NSpin v-if="stopping" :size="15" /><Square v-else :size="14" fill="currentColor" /></button>
          <button v-else type="submit" class="composer-submit" :class="{ 'composer-run': turnLabel || expertContext || saveOnly || selectedSkill || mode === 'plan', 'composer-save': !expertContext && saveOnly }" :aria-label="submitLabel" :title="`${submitLabel} · Enter`" :disabled="busy || contextPending || uploading || modelSaving || enhancing || speechActive || (!draft.trim() && (!attachments.length || askFiles)) || (!turnLabel && !!selectedSkill && !selectedSkill.chat_available)"><NSpin v-if="busy" :size="17" /><ArrowUp v-else :size="21" :stroke-width="2" /><span v-if="turnLabel || expertContext || saveOnly || selectedSkill || mode === 'plan'">{{ turnLabel ? '运行' : expertContext ? (attachments.length && attachmentSubmitLabel || '运行') : askFiles ? '基于文件提问' : saveOnly ? (attachments.length ? '保存附件' : '保存想法') : mode === 'plan' ? '规划' : '运行' }}</span></button>
        </div>
      </div>
      <div v-if="speechActive" class="composer-speech-status" role="status" aria-live="polite"><span class="composer-speech-dot" aria-hidden="true" /><span>{{ speechState === 'starting' ? '正在启用麦克风…' : speechState === 'stopping' ? '正在完成识别…' : '正在聆听，点击麦克风结束' }}<small>{{ speechInterim || '中文语音将写入草稿，可编辑后发送。' }}</small></span><button type="button" @click="speech.cancel()" aria-label="结束语音输入"><X :size="16" /></button></div>
      <p v-if="speechError" class="composer-speech-error" role="alert">{{ speechError }}</p>
      <p v-if="!agent && selectedSkill && !selectedSkill.chat_available" class="composer-skill-unavailable" role="alert">{{ selectedSkill.chat_unavailable_reason }}</p>
      <input ref="fileInput" type="file" class="sr-only" multiple aria-label="上传会话附件"
        :accept="codeTask ? '.csv,.xlsx,.txt,.md' : '.pdf,.docx,.xlsx,.pptx,.txt,.md,.csv,.png,.jpg,.jpeg'" @change="upload" />
    </form>
    <div v-show="landing" :id="contextBarId" class="composer-context-bar" role="group" aria-label="会话工作空间与执行权限"></div>
    </div>
    <p v-if="busy && allowDraftWhileBusy" class="composer-next-draft" role="status">当前任务正在处理；可以准备下一条要求，尚未发送。</p>
    <p v-if="enhancing" class="composer-enhancement-status" role="status">正在增强提示词，再次点击可取消。</p>
    <div v-if="optionsError" class="composer-notice" role="alert">{{ optionsError }} <button type="button" @click="emit('refresh-models')">重试</button></div>
    <p v-else-if="unavailableModel" class="composer-notice" role="status">所选模型已不可用，请重新选择。</p>
    <p class="composer-hint">{{ hint || (agent ? '流程和文稿保存在本会话，完成后可下载 DOCX / PDF。' : askFiles ? '回答可核对原文件和所读位置。' : planFiles ? '文件随本次计划提交，读取结果将在任务卡中显示。' : attachments.length ? '可将附件和文字说明保存到会话。' : modelId ? 'AI 回答请结合资料核验。' : '选择模型开始问答，或直接保存想法。') }}<span>Enter {{ turnLabel || expertContext ? '运行' : saveOnly ? '保存' : '发送' }} · Shift + Enter 换行</span></p>
    <ExpertPickerModal v-model:show="expertPickerOpen" :scope-key="scopeKey" :current-key="agent?.key" :current-release-id="agent && (expertDraft || !conversationId) ? agent.releaseId ?? null : undefined" :selection-note="conversationId && !expertDraft ? '更换后在新会话继续，带入草稿、模型和未发送附件；原会话保留。' : undefined" :disabled="busy || modelSaving || uploading || enhancing || !!agentChangeDisabledReason" @select="(key, releaseId, name) => emit('agent-change', key, releaseId, name)" @closed="addMenu?.focus()" />
    <KnowledgePickerModal v-model:show="knowledgePickerOpen" :scope-key="scopeKey" :disabled="busy || modelSaving || uploading || enhancing || !!agent || mode === 'plan'" :items="knowledge || []" :committed-ids="knowledgeIds || []" :loading="optionsLoading" :options-error="optionsError" :apply-selection="applyKnowledge" @refresh="emit('refresh-models')" @manage="router.push('/knowledge')" @closed="addMenu?.focus()" />
    <NModal v-model:show="pickerOpen" preset="card" title="从文件空间选择" class="form-modal composer-files-modal" :style="{ width: '620px' }">
      <p class="attachment-picker-intro">每条消息最多 10 个附件，单个文件最大 20 MiB。移除附件不会删除文件。</p>
      <form class="attachment-picker-search" @submit.prevent="searchFiles"><NInput v-model:value="fileSearch" clearable placeholder="按文件名搜索全部文件" :input-props="{ 'aria-label': '搜索会话附件' }" @clear="fileSearch = ''; searchFiles()" /><NButton attr-type="submit" :loading="filesLoading">搜索</NButton><NButton v-if="auth.can('files:write')" :disabled="busy || uploading" @click="uploadFromPicker">上传新文件</NButton></form>
      <p v-if="filesError" class="inline-error">{{ filesError }} <NButton text @click="loadFiles">重试</NButton></p>
      <NSpin :show="filesLoading"><div class="attachment-picker-list">
        <label v-for="file in files" :key="file.id" class="attachment-picker-row" :class="{ unavailable: file.status !== 'ready' }"><NCheckbox :checked="picked.some(/** 按文件 ID 判断该项是否已勾选，保持复选框与待选列表一致。 */ row => row.id === file.id)" :disabled="file.status !== 'ready' || (!picked.some(/** 判断待选列表是否已有该文件，达到上限后仍允许取消已有选择。 */ row => row.id === file.id) && picked.length >= limit)" :aria-label="`选择附件 ${file.name}`" @update:checked="/** 把该文件的复选变化交给有数量限制的选择逻辑。 */ value => toggle(file, value)" /><FileText :size="21" /><span><strong>{{ file.name }}</strong><small>{{ formatBytes(file.size_bytes) }}<template v-if="file.workspace_source_id"> · {{file.workspace_source_name || '项目引用'}}</template><template v-if="file.status !== 'ready'"> · 当前不可添加</template></small></span><Check v-if="picked.some(/** 按文件 ID 判断是否显示已选择标记。 */ row => row.id === file.id)" class="attachment-picked" :size="16" /></label>
        <div v-if="!files.length && !filesLoading && !filesError" class="attachment-picker-empty"><FolderOpen :size="32" /><strong>{{ fileSearch ? '没有找到匹配文件' : '文件空间暂无资料' }}</strong><p v-if="auth.can('files:write')">可以调整搜索条件，或点击“上传新文件”添加资料。</p><p v-else>当前没有你可以访问的文件。</p></div>
      </div></NSpin>
      <div class="attachment-picker-footer"><span>已选择 {{ picked.length }} / {{ limit }}</span><NPagination v-if="fileTotal > 20" v-model:page="filePage" :item-count="fileTotal" :page-size="20" simple @update:page="loadFiles" /></div>
      <div class="modal-actions"><NButton @click="pickerOpen = false">取消</NButton><NButton type="primary" :disabled="filesLoading" @click="confirmFiles">确认选择</NButton></div>
    </NModal>
  </div>
</template>

<style scoped>
.skill-input { position: relative; }
.skill-prefix { display: flex; width: fit-content; max-width: calc(100% - 10px); margin: 0 5px 5px; }
@media (pointer: fine) {
  @container composer (min-width: 480px) {
    .skill-input:not(.skill-stacked) .skill-prefix { position: absolute; z-index: 1; top: 2px; max-width: 45%; }
    .skill-input:not(.skill-stacked) .skill-prefix ~ textarea { text-indent: var(--skill-indent); }
  }
}
.slash-menu{position:absolute;z-index:12;left:0;bottom:100%;width:min(410px,100%);padding:5px;background:var(--surface);border:1px solid var(--border);border-radius:10px;box-shadow:0 6px 22px #10202d22}
.slash-options{max-height:min(230px,32dvh);overflow-y:auto}
.slash-menu button{display:flex;align-items:center;gap:8px;width:100%;padding:8px;border:0;border-radius:6px;background:transparent;color:inherit;font:inherit;text-align:left;cursor:pointer}
.slash-options button[aria-selected=true],.slash-menu button:hover{background:var(--surface-hover)}
.slash-options button > span { min-width: 0; flex: 1; }
.slash-options strong,.slash-options span small { display: block; white-space: nowrap; text-overflow: ellipsis; overflow: hidden; }
.slash-options strong { font-size: 13px; font-weight: 550; }
.slash-options button > small, .slash-options svg { flex: none; white-space: nowrap; }
.slash-options svg { color: var(--accent); }
.slash-menu small,.slash-menu p,.slash-menu .all-capabilities{color:var(--text-secondary);font-size:12px}
.composer-limit-warning,.composer-character-count{margin:4px 4px 8px;font-size:12px;line-height:1.5}
.composer-limit-warning{color:var(--text-primary)}
.composer-limit-warning:empty{margin:0}
.composer-character-count{color:var(--text-secondary);text-align:right}
.composer-attachment-guidance{display:flex;align-items:center;flex-wrap:wrap;gap:6px 12px;margin:4px 4px 8px;padding:0;color:var(--text-secondary);font-size:12px;line-height:1.7}
.composer-attachment-guidance strong{color:var(--text-secondary);font-weight:500}.composer-attachment-guidance>div{display:flex;gap:16px;flex-wrap:wrap}.composer-attachment-guidance button{padding:4px 0;border:0;background:transparent;color:var(--accent);font:inherit;text-decoration:underline;text-underline-offset:3px}
.composer-submit.composer-save{width:auto!important;min-width:100px!important;padding:0 12px!important;gap:5px;border-radius:20px}
.composer-submit>span{white-space:nowrap}.composer-submit.composer-save>span{display:inline!important}
.composer-next-draft{margin:8px 4px 0;color:var(--text-muted);font-size:12px;line-height:1.7}
.attachment-picker-search{display:flex;align-items:center;gap:8px;margin-bottom:16px}.attachment-picker-search .n-input{flex:1;min-width:0}
@media(max-width:640px){.attachment-picker-search{flex-wrap:wrap}.attachment-picker-search .n-input{flex-basis:100%}.composer-attachment-guidance button{min-height:44px}.composer-attachment-guidance>div{gap:0 16px}}
</style>

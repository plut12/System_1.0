<script setup lang="ts">
import { computed, nextTick, ref, useId, watch } from 'vue'
import { NPopover } from 'naive-ui'
import { ChevronDown, Pin, WandSparkles, X } from 'lucide-vue-next'
import type { CapabilityChoice } from '../api/turnCapabilities'

const props = defineProps<{
  choice: CapabilityChoice
  pinned: boolean
  canPin?: boolean
  disabled: boolean
  description?: string
  customQuery?: boolean
}>()
const emit = defineEmits<{ remove: []; pin: [] }>()
const open = ref(false)
const button = ref<HTMLButtonElement>()
const panel = ref<HTMLElement>()
const panelId = useId()
const scope = computed(() => props.pinned ? '会话默认' : '仅本条')
const removeLabel = computed(() => props.pinned ? '取消会话默认技能' : '移除本条技能')
const version = computed(() => props.choice.releaseNo
  ? '发布 v' + props.choice.releaseNo : props.choice.selection.version ? 'v' + props.choice.selection.version : '')

watch([() => props.disabled, () => props.choice.selection, () => props.pinned], () => { open.value = false })
watch(open, async shown => {
  if (shown) {
    await nextTick()
    panel.value?.focus({ preventScroll: true })
  }
})
function dismiss() {
  open.value = false
  button.value?.focus({ preventScroll: true })
}
function showSettings() {
  if (!props.disabled) open.value = true
}
function leavePanel(event: FocusEvent) {
  const next = event.relatedTarget
  if (next instanceof Node && !panel.value?.contains(next) && next !== button.value) open.value = false
}
defineExpose({ showSettings })
</script>

<template>
  <div class="composer-skill-tag">
    <NPopover v-model:show="open" trigger="click" placement="top-start" raw :show-arrow="false" :disabled="disabled">
      <template #trigger>
        <button ref="button" type="button" class="skill-name" :disabled="disabled" aria-haspopup="dialog"
          :aria-controls="open ? panelId : undefined" :aria-expanded="open" :aria-label="'技能设置 ' + choice.label"
          :title="[choice.label, version, scope, '点击设置'].filter(Boolean).join(' · ')" @keydown.esc.stop.prevent="dismiss">
          <Pin v-if="pinned" :size="14" aria-hidden="true" />
          <WandSparkles v-else :size="15" aria-hidden="true" />
          <span>{{ choice.label }}</span>
          <small v-if="customQuery">自定义词</small>
          <ChevronDown :size="12" aria-hidden="true" />
        </button>
      </template>
      <section :id="panelId" ref="panel" class="skill-panel" role="dialog" tabindex="-1"
        :aria-label="choice.label + '设置'" @keydown.esc.stop.prevent="dismiss" @focusout="leavePanel">
        <header>
          <strong>{{ choice.label }}</strong>
          <button class="close" type="button" aria-label="关闭技能设置" @click="dismiss"><X :size="16" /></button>
        </header>
        <div class="metadata"><span>{{ scope }}</span><span>{{ version }}</span><span v-if="choice.runtime?.mode === 'tool_guided'">规划执行</span></div>
        <p v-if="description && !choice.runtime?.message_argument">{{ description }}</p>
        <slot />
        <button v-if="canPin && !pinned" type="button" class="pin" :disabled="disabled" @click="open = false; emit('pin')">
          <Pin :size="14" />设为会话默认
        </button>
      </section>
    </NPopover>
    <button type="button" class="remove" :disabled="disabled" :aria-label="removeLabel" :title="removeLabel"
      @click="open = false; emit('remove')"><X :size="13" /></button>
  </div>
</template>

<style scoped>
.composer-skill-tag {
  display: inline-flex; align-items: center; max-width: 100%; border-radius: 20px;
  background: var(--accent-soft); color: var(--accent); vertical-align: top;
}
.composer-skill-tag button, .skill-panel button {
  display: inline-flex; align-items: center; justify-content: center; flex: none; font: inherit;
  border: 0; background: transparent; color: inherit; cursor: pointer; padding: 0; border-radius: 20px;
}
.composer-skill-tag .skill-name { min-width: 0; flex-shrink: 1; gap: 5px; height: 25px; padding: 0 3px 0 9px; font-size: 13px; font-weight: 550; }
.skill-name span { overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
.skill-name svg, .skill-name small { flex: none; }
.skill-name small { font-weight: 400; font-size: 11px; }
.composer-skill-tag .remove { width: 24px; height: 24px; }
.composer-skill-tag button:hover, .skill-panel button:hover, .skill-name[aria-expanded=true] { background: color-mix(in srgb, var(--accent) 10%, transparent); }
button:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: -2px; }
.composer-skill-tag button:disabled { cursor: default; opacity: .7; }
.skill-panel {
  box-sizing: border-box; width: min(338px, calc(100vw - 48px)); max-height: min(460px, 48dvh); overflow: auto;
  padding: 14px; outline: none; border: 1px solid var(--border); border-radius: 14px;
  background: var(--surface); color: var(--text-primary); box-shadow: 0 8px 28px rgb(23 43 67 / 14%); font-size: 13px;
}
.skill-panel header, .metadata { display: flex; align-items: center; gap: 10px; }
.skill-panel header { justify-content: space-between; font-size: 14px; overflow-wrap: anywhere; }
.skill-panel .close { width: 26px; height: 26px; color: var(--text-muted); }
.metadata { font-size: 12px; color: var(--text-muted); }
.metadata span:first-child { color: var(--accent); }
.skill-panel p { margin: 9px 0 0; line-height: 1.6; overflow-wrap: anywhere; color: var(--text-secondary); }
.skill-panel .pin { gap: 6px; margin-top: 10px; padding: 7px 10px; color: var(--accent); background: var(--accent-soft); border-radius: 7px; }
@media (pointer:coarse) {
  .composer-skill-tag .remove, .skill-panel .close { width: 34px; height: 34px; }
  .composer-skill-tag .skill-name { height: 34px; }
}
</style>

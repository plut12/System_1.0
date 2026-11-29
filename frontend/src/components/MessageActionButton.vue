<!-- 为消息操作提供统一按钮，处理悬停、键盘焦点、提示文字和点击事件。 -->
<script setup lang="ts">
import { computed, ref, useId } from 'vue'
import { NTooltip } from 'naive-ui'

const props = defineProps<{ label: string; disabled?: boolean; pressed?: boolean }>()
const emit = defineEmits<{ click: [] }>()
const hovered = ref(false), keyboardFocused = ref(false), tooltipId = useId()
/** showTooltip: 仅在按钮可用且悬浮或键盘聚焦时显示提示。 */
const showTooltip = computed(() => !props.disabled && (hovered.value || keyboardFocused.value))
/** 在键盘聚焦时控制操作提示，避免仅依赖鼠标悬浮才能识别功能。 */
function onFocus(event: FocusEvent) {
  // 鼠标点击和弹窗关闭后的焦点恢复都不应让提示浮层一直保持打开。
  keyboardFocused.value = (event.currentTarget as HTMLElement).matches(':focus-visible')
}
/** 取消提示计时并关闭浮层，离开按钮或卸载时避免悬空提示。 */
function hideTooltip() { hovered.value = false; keyboardFocused.value = false }
/** 处理键盘激活和 Esc，保持提示状态与按钮交互一致。 */
function onKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape') hideTooltip()
  else keyboardFocused.value = true
}
/** 在可用状态触发回答操作，同时关闭提示以免阻挡后续内容。 */
function activate() {
  hideTooltip()
  if (props.disabled) return
  emit('click')
}
</script>

<template>
  <NTooltip trigger="manual" :show="showTooltip" placement="bottom" :show-arrow="false" class="answer-action-tooltip">
    <template #trigger>
      <button type="button" class="answer-action-icon" :class="{ selected: pressed }" :aria-label="label"
        :aria-pressed="pressed" :aria-describedby="showTooltip ? tooltipId : undefined" :disabled="disabled"
        @mouseenter="hovered = true" @mouseleave="hovered = false" @pointerdown="keyboardFocused = false"
        @focus="onFocus" @blur="hideTooltip" @keydown="onKeydown" @click="activate"><slot /></button>
    </template>
    <span :id="tooltipId" role="tooltip">{{ label }}</span>
  </NTooltip>
</template>

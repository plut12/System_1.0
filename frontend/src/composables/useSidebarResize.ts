// 左栏展开宽度与拖动收起阈值分开处理，只有完成的调整才更新已保存宽度。
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef } from 'vue'

const MIN_WIDTH = 240
const MAX_WIDTH = 360
const COLLAPSE_THRESHOLD = 120
const EXPAND_THRESHOLD = 150
const WIDTH_PREFERENCE = 'haigong:desktop-sidebar-width'

interface ResizeGesture {
  handle: HTMLElement
  pointerId: number
  startX: number
  startWidth: number
  width: number
  previewCollapsed: boolean
}

function clampWidth(width: number) {
  return Math.round(Math.min(MAX_WIDTH, Math.max(MIN_WIDTH, width)))
}

function readWidth() {
  try {
    const stored = Number(window.localStorage.getItem(WIDTH_PREFERENCE))
    if (Number.isFinite(stored) && stored > 0) return clampWidth(stored)
  } catch { /* 当前浏览器无法读取偏好时，仍可调整本次布局。 */ }
  return MAX_WIDTH
}

export function useSidebarResize() {
  const width = ref(readWidth()), collapsed = ref(false)
  const gesture = shallowRef<ResizeGesture>()
  const sidebarToggle = ref<HTMLButtonElement>()
  const sidebarWidth = computed(() => gesture.value?.width ?? width.value)
  const sidebarHidden = computed(() => collapsed.value || !!gesture.value?.previewCollapsed)
  const sidebarResizing = computed(() => !!gesture.value)

  function commitWidth(next: number) {
    if (next === width.value) return
    width.value = next
    try { window.localStorage.setItem(WIDTH_PREFERENCE, String(next)) }
    catch { /* 当前布局已经更新。 */ }
  }

  function cancelResize() {
    const active = gesture.value
    if (!active) return
    gesture.value = undefined
    if (active.handle.hasPointerCapture(active.pointerId)) active.handle.releasePointerCapture(active.pointerId)
  }

  function toggleSidebar() {
    cancelResize()
    collapsed.value = !collapsed.value
  }

  function collapseFromHandle() {
    collapsed.value = true
    void nextTick(() => sidebarToggle.value?.focus({ preventScroll: true }))
  }

  function startResize(event: PointerEvent) {
    if (!event.isPrimary || event.button !== 0 || gesture.value) return
    const handle = event.currentTarget as HTMLElement
    event.preventDefault()
    handle.focus({ preventScroll: true })
    handle.setPointerCapture(event.pointerId)
    gesture.value = { handle, pointerId: event.pointerId, startX: event.clientX,
      startWidth: width.value, width: width.value, previewCollapsed: false }
  }

  function moveResize(event: PointerEvent) {
    const active = gesture.value
    if (!active || event.pointerId !== active.pointerId) return
    const rawWidth = active.startWidth + event.clientX - active.startX
    const nextWidth = clampWidth(rawWidth)
    const previewCollapsed = active.previewCollapsed ? rawWidth <= EXPAND_THRESHOLD : rawWidth < COLLAPSE_THRESHOLD
    if (active.width !== nextWidth || active.previewCollapsed !== previewCollapsed)
      gesture.value = { ...active, width: nextWidth, previewCollapsed }
  }

  function finishResize(event: PointerEvent) {
    if (gesture.value?.pointerId !== event.pointerId) return
    moveResize(event)
    const active = gesture.value!
    cancelResize()
    if (active.previewCollapsed) collapseFromHandle()
    else commitWidth(active.width)
  }

  function cancelPointerResize(event: PointerEvent) {
    if (gesture.value?.pointerId === event.pointerId) cancelResize()
  }

  function resizeWithKeyboard(event: KeyboardEvent) {
    if (gesture.value) {
      if (event.key === 'Escape') { event.preventDefault(); cancelResize() }
      return
    }
    const widths: Record<string, number> = {
      ArrowLeft: width.value - 10, ArrowRight: width.value + 10, Home: MIN_WIDTH, End: MAX_WIDTH,
    }
    if (event.key === 'Enter') {
      event.preventDefault()
      collapseFromHandle()
    } else if (Object.hasOwn(widths, event.key)) {
      event.preventDefault()
      commitWidth(clampWidth(widths[event.key]!))
    }
  }

  onMounted(() => window.addEventListener('resize', cancelResize))
  onBeforeUnmount(() => {
    window.removeEventListener('resize', cancelResize)
    cancelResize()
  })

  return { collapsed, sidebarToggle, sidebarWidth, sidebarHidden, sidebarResizing,
    minWidth: MIN_WIDTH, maxWidth: MAX_WIDTH, toggleSidebar, startResize, moveResize,
    finishResize, cancelPointerResize, resizeWithKeyboard }
}

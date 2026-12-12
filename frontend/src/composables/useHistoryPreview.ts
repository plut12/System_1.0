import { onBeforeUnmount, provide, shallowRef, useId, type InjectionKey } from 'vue'

type Anchor = { id: string; x: number; y: number }
export const historyPreviewKey: InjectionKey<ReturnType<typeof provideHistoryPreview>> = Symbol('history-preview')

/** The task list and all workspace branches share one delayed preview. */
export function provideHistoryPreview() {
  const tooltipId = useId()
  const anchor = shallowRef<Anchor>()
  let target: HTMLElement | undefined
  let pendingId: string | undefined
  let timer: number | undefined
  let listeners: AbortController | undefined

  function close(id?: string) {
    if (!pendingId || (id && pendingId !== id)) return
    window.clearTimeout(timer)
    target = undefined
    pendingId = undefined
    anchor.value = undefined
    listeners?.abort()
    listeners = undefined
  }
  function dismiss() { close() }
  function onKey(event: KeyboardEvent) {
    if (event.key === 'Escape') close()
  }
  function onScroll(event: Event) {
    if (event.target === document || (target && event.target instanceof Element && event.target.contains(target))) close()
  }
  function onPointerDown(event: PointerEvent) {
    if (!document.getElementById(tooltipId)?.contains(event.target as Node)) close()
  }
  function reveal() {
    if (!target?.isConnected || !pendingId) return close()
    const rect = target.getBoundingClientRect()
    if (!rect.width || !rect.height) return close()
    // Workspace rows are indented. Anchor both lists outside the sidebar resize handle.
    const edge = target.closest('.desktop-sidebar')?.getBoundingClientRect().right ?? rect.right
    anchor.value = { id: pendingId, x: edge, y: rect.top + rect.height / 2 }
  }
  function enter(id: string, event: PointerEvent | FocusEvent) {
    const element = event.currentTarget as HTMLElement
    const pointer = 'pointerType' in event
    if (pointer ? event.pointerType === 'touch' : !element.matches(':focus-visible')) return
    if (window.matchMedia('(max-width: 760px), (hover: none)').matches) return
    if (pendingId === id && anchor.value) return keep()
    close()
    pendingId = id
    target = element
    listeners = new AbortController()
    const { signal } = listeners
    window.addEventListener('keydown', onKey, { signal })
    window.addEventListener('scroll', onScroll, { signal, capture: true })
    window.addEventListener('resize', dismiss, { signal })
    window.addEventListener('blur', dismiss, { signal })
    window.addEventListener('pointerdown', onPointerDown, { signal, capture: true })
    if (pointer) timer = window.setTimeout(reveal, 500)
    else reveal()
  }
  function keep() { window.clearTimeout(timer) }
  function leave(id: string) {
    if (pendingId !== id) return
    if (!anchor.value) return close()
    keep()
    timer = window.setTimeout(dismiss, 120)
  }
  onBeforeUnmount(dismiss)
  const preview = { tooltipId, anchor, enter, leave, keep, close }
  provide(historyPreviewKey, preview)
  return preview
}

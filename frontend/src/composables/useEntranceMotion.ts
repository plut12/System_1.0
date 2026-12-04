import { onBeforeUnmount, onMounted, type Ref } from 'vue'
import { gsap } from 'gsap'

/** Run once per mount. A preference change also clears any in-flight inline styles. */
export function useEntranceMotion(root: Readonly<Ref<HTMLElement | null>>, animate: () => void) {
  let preference: MediaQueryList | undefined
  let context: gsap.Context | undefined

  function stop() {
    preference?.removeEventListener('change', stop)
    context?.revert()
    context = undefined
  }

  onMounted(() => {
    if (!root.value) return
    preference = window.matchMedia('(prefers-reduced-motion: reduce)')
    if (preference.matches) return
    context = gsap.context(animate, root.value)
    preference.addEventListener('change', stop)
  })
  onBeforeUnmount(stop)
}

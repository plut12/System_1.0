<!-- 按当前权限构建管理后台的分类导航，并承载各管理子页面。 -->
<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { useAuth } from '../stores/auth'
import { availableManagementSections } from '../navigation/management'

const auth = useAuth(), route = useRoute()
/** sections: 复用统一权限目录生成当前用户可访问的管理分类。 */
const sections = computed(() => availableManagementSections(auth.user))
const navigation = ref<HTMLElement | null>(null)
function revealCurrentSection() {
  const bar = navigation.value
  const link = bar?.querySelector<HTMLElement>('[aria-current="page"]')
  if (!bar || !link) return
  const left = bar.getBoundingClientRect().left + bar.clientLeft
  const right = left + bar.clientWidth
  const tab = link.getBoundingClientRect()
  // 仅移动分类条本身，保留页面的纵向位置和键盘焦点。
  if (tab.left < left) bar.scrollLeft += Math.floor(tab.left - left)
  else if (tab.right > right) bar.scrollLeft += Math.ceil(tab.right - right)
}
watch(() => route.path, revealCurrentSection, { flush: 'post' })
let observer: ResizeObserver | undefined
onMounted(() => {
  if (!navigation.value) return
  let width = -1
  observer = new ResizeObserver(([entry]) => {
    if (!entry || entry.contentRect.width === width) return
    width = entry.contentRect.width
    revealCurrentSection()
  })
  observer.observe(navigation.value)
})
onUnmounted(() => observer?.disconnect())
</script>

<template>
  <section class="management-page" aria-labelledby="management-title">
    <header class="management-heading">
      <h1 id="management-title">管理与运维</h1>
      <p>管理团队、智能体与权限，查看使用记录和系统状态。</p>
    </header>
    <nav ref="navigation" class="management-categories" aria-label="管理分类">
      <RouterLink v-for="section in sections" :key="section.path" :to="section.path"
        :class="{ selected: route.path === section.path || route.path.startsWith(section.path + '/') }"
        :aria-current="route.path === section.path || route.path.startsWith(section.path + '/') ? 'page' : undefined">{{ section.title }}</RouterLink>
    </nav>
    <div class="management-content"><RouterView /></div>
  </section>
</template>

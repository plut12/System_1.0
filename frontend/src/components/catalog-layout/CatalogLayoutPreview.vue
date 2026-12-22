<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { Eye, Pin } from 'lucide-vue-next'
import type { Candidate, LayoutBlock, MemberLayout, Surface } from '../../api/catalogLayouts'
import { surfaceNames, typeNames } from '../../lib/catalogLayoutEditor'

const props = defineProps<{
  preview: MemberLayout | null; active: string; surface: Surface; candidates: Candidate[]
  issues: string[]; error: string; loading: boolean
}>()
const current = defineModel<boolean>('current', { required: true })
const emit = defineEmits<{ refresh: [] }>()
const scope = ref('agent'), category = ref('')
// 只在服务端投影返回的 ID 中查找文案。不可用全量管理员清单推断成员可见范围。
const byId = computed(() => new Map(props.candidates.filter(c => c.surface === props.surface)
  .map(c => [props.surface === 'apps' ? c.id.split(':').at(-1)! : c.id, c])))
const blocks = computed(() => props.preview?.blocks.filter(b => b.surface === props.surface) ?? [])
const highlights = computed(() => blocks.value.filter(b => b.kind === 'scene' || b.kind === 'feature'))
function forScope(block: LayoutBlock) {
  return props.surface === 'experts' ? block.items.filter(item => byId.value.get(item.id)?.type === scope.value) : block.items
}
const choices = computed(() => blocks.value.filter(b => b.kind === 'source' || (b.kind === 'category' && forScope(b).length)))
const chosen = computed(() => choices.value.find(b => b.id === category.value))
const visible = computed(() => chosen.value ? forScope(chosen.value) : [])
watch(() => props.active, id => { category.value = id }, { immediate: true })
watch(scope, () => { category.value = '' })
</script>

<template>
  <aside class="cle-panel cle-preview">
    <div class="cle-row cle-heading">
      <h3 class="cle-grow"><Eye :size="16" />成员视图</h3>
      <div class="cle-segment">
        <button :aria-pressed="!current" @click="current = false">草稿</button>
        <button :aria-pressed="current" @click="current = true">现行</button>
      </div>
    </div>
    <div class="cle-form" :aria-busy="loading">
      <small>{{ surfaceNames[surface] }} · 按当前账号权限及时间预览</small>
      <div v-if="error" class="cle-warning">{{ error }} <button class="cle-link" @click="emit('refresh')">重试</button></div>
      <div v-else-if="loading" class="cle-empty">正在更新预览…</div>
      <template v-else-if="preview">
        <div v-if="!preview.custom" class="cle-empty">系统默认目录<br />沿用各来源的原有分类和推荐。</div>
        <template v-else>
          <div v-for="b in highlights" :key="b.id" class="cle-highlight cle-cover" :class="b.cover">
            <h4>{{ b.title }}</h4>
            <p v-if="b.description">{{ b.description }}</p>
            <div v-for="i in b.items.slice(0, b.limit)" :key="i.id">
              {{ byId.get(i.id)?.name || i.id }} <span v-if="i.note"> · {{ i.note }}</span>
            </div>
            <span v-if="b.items.length > b.limit">共 {{ b.items.length }} 项</span>
          </div>
          <div v-if="surface === 'experts'" class="cle-segment">
            <button :aria-pressed="scope === 'agent'" @click="scope = 'agent'">专家</button>
            <button :aria-pressed="scope === 'team'" @click="scope = 'team'">专家团</button>
          </div>
          <div class="cle-row cle-chips">
            <button :aria-pressed="!chosen" @click="category = ''">全部</button>
            <button v-for="b in choices" :key="b.id" :aria-pressed="chosen?.id === b.id" @click="category = b.id">{{ b.title }}</button>
          </div>
          <p v-if="chosen?.description">{{ chosen.description }}</p>
          <p v-if="chosen?.kind === 'source'">按 SkillHub 分类 {{ chosen.source_key }} 搜索与分页。</p>
          <div v-else-if="!chosen" class="cle-empty">
            {{ choices.length ? '选择分类查看内容。「全部」保持原目录。' : '此范围暂无可见分类。「全部」仍可使用。' }}
          </div>
          <div v-for="item in visible" :key="item.id" class="cle-sample">
            <strong>{{ byId.get(item.id)?.name || item.id }}</strong>
            <small v-if="byId.has(item.id)"> {{ typeNames[byId.get(item.id)!.type] }}</small>
            <Pin v-if="item.pinned" :size="13" />
            <p v-if="item.note || byId.get(item.id)?.description">{{ item.note || byId.get(item.id)?.description }}</p>
          </div>
        </template>
      </template>
      <div v-if="!current && issues.length" class="cle-warning">
        <strong>发布前需处理 {{ issues.length }} 项</strong>
        <div v-for="(issue, i) in issues" :key="i">{{ issue }}</div>
      </div>
    </div>
  </aside>
</template>

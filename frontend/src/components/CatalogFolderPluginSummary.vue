<script setup lang="ts">
import { computed } from 'vue'
import type { CatalogFolderItem } from '../api/catalogFolders'

const props = defineProps<{ item: CatalogFolderItem }>()
const bundle = computed(() => props.item.skill_package || props.item.plugin)
</script>

<template>
  <div v-if="bundle" class="plugin-summary">
    <p><strong>WorkBuddy {{ item.skill_package ? '独立技能包' : '插件包' }}</strong> · {{ bundle.name }} · 版本 {{ bundle.version }} · {{ bundle.file_count }} 个文件</p>
    <template v-if="item.skill_package">
      <p>技能图标 · {{ item.skill_package.has_icon ? '包内图标' : '默认图标' }}</p>
      <p v-if="item.skill_package.scripts">脚本 · {{ item.skill_package.scripts }} 个，仅归档，不执行</p>
      <details v-if="item.skill_package.resources.length">
        <summary>可读资源 · {{ item.skill_package.resources.length }} 项</summary>
        <code v-for="path in item.skill_package.resources" :key="path" class="resource">{{ path }}</code>
      </details>
      <p v-else>可读资源 · 0 项</p>
    </template>
    <template v-else-if="item.plugin">
      <p>入口角色 · <code>{{ item.plugin.entry }}</code></p>
      <p v-if="item.kind === 'team'">团队执行 · {{ item.execution === 'parallel' ? '并行' : '串行' }}</p>
      <p v-if="item.plugin.members.length">包内成员 · {{ item.plugin.members.join('、') }}</p>
      <p v-if="item.plugin.skills.length">私有技能 · {{ item.plugin.skills.join('、') }}</p>
      <p v-if="item.tool_keys">宿主工具 · {{ item.tool_keys.join('、') }}</p>
      <p v-for="(permissions, key) in item.skill_permissions" :key="key">
        技能所需权限 · {{ key }} · {{ permissions.join('、') }}
      </p>
      <template v-if="item.research_guide">
        <p v-if="item.research_guide.lead">负责人 · {{ item.research_guide.lead }}</p>
        <p>任务 · {{ item.research_guide.choices.map(c => c.name).join('、') }}</p>
        <p>交付 · {{ item.research_guide.outputs }}</p>
      </template>
    </template>
    <p v-for="(reason, index) in bundle.blockers" :key="'block-' + index" class="blocker">无法发布 · {{ reason }}</p>
    <p v-for="(warning, index) in bundle.warnings" :key="'warn-' + index" class="warning">兼容性提示 · {{ warning }}</p>
    <details>
      <summary>查看{{ item.skill_package ? '技能包' : '插件包' }} SHA-256</summary>
      <code>{{ bundle.sha256 }}</code>
    </details>
  </div>
</template>

<style scoped>
.plugin-summary { margin-top: 8px; padding: 10px 12px; border-radius: 8px; background: var(--surface-sunken); font-size: 13px; color: var(--text-secondary); line-height: 1.65; overflow-wrap: anywhere; }
p { margin: 0 0 4px; }
strong { color: var(--text-primary); }
.resource { display: block; margin-left: 1em; }
.blocker { color: var(--danger); }
.warning { color: var(--warning); }
summary { cursor: pointer; color: var(--accent); }
summary:focus-visible { outline: 2px solid var(--accent); }
</style>

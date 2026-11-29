<!-- 在保存授权变更前展示新增和移除的权限、受影响成员及对现有执行的影响。 -->
<script setup lang="ts">
import { NTag } from 'naive-ui'
import type { AuthorizationPreview } from '../api/authorization'
defineProps<{ preview: AuthorizationPreview }>()
</script>
<template>
  <section class="authorization-preview" aria-label="授权变更预览" aria-live="polite">
    <h3>核对本次变更</h3>
    <p v-if="preview.revision || preview.authz_version" class="muted">基于版本 {{ preview.revision || preview.authz_version }}；保存时将再次核对最新授权。</p>
    <div class="authorization-diff"><strong>新增权限 · {{ preview.added_permissions.length }}</strong><div class="tag-list"><NTag v-for="p in preview.added_permissions" :key="p" type="success" size="small">{{ p }}</NTag><span v-if="!preview.added_permissions.length" class="muted">无</span></div></div>
    <div class="authorization-diff"><strong>移除权限 · {{ preview.removed_permissions.length }}</strong><div class="tag-list"><NTag v-for="p in preview.removed_permissions" :key="p" type="warning" size="small">{{ p }}</NTag><span v-if="!preview.removed_permissions.length" class="muted">无</span></div></div>
    <p v-if="preview.added_roles?.length || preview.removed_roles?.length">新增 {{ preview.added_roles?.length || 0 }} 个角色，移除 {{ preview.removed_roles?.length || 0 }} 个角色。</p>
    <p v-if="preview.member_count !== undefined">关联 {{ preview.member_count }} 位成员，其中 {{ preview.stopped_member_count || 0 }} 位成员的现有执行将终止。</p>
    <p v-if="preview.stops_existing_execution || preview.stopped_member_count" class="authorization-warning">现有执行将终止；恢复权限后需新建任务，已完成的检查点保留。</p>
    <p v-if="preview.affects_self" class="authorization-warning">本次变更影响您自己的权限，保存后可能离开当前页面。</p>
  </section>
</template>

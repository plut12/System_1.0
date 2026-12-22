<script setup lang="ts">
import type { CodeScope } from '../lib/codeTasks'

defineProps<{ scope: CodeScope }>()
</script>

<template>
  <dl class="code-scope" aria-label="沙箱编程授权范围">
    <dt>只读附件</dt>
    <dd>
      <div v-for="file in scope.inputs" :key="file.alias" class="code-file">
        <span><bdi>{{ file.name }}</bdi> · {{ file.size_bytes.toLocaleString() }} 字节</span>
        <small>{{ file.alias }} · SHA-256 <code :title="file.sha256">{{ file.sha256.slice(0, 12) }}…</code></small>
      </div>
    </dd>
    <dt>模型</dt><dd>{{ scope.model }}</dd>
    <dt>模型可见</dt><dd>{{ scope.model_visibility }}</dd>
    <dt>执行范围</dt><dd>Python 无网络，仅使用上述附件和本任务的临时文件。不能访问设备。</dd>
    <dt>交付范围</dt><dd>仅在服务器新建个人文件，最多 {{ scope.max_outputs }} 份</dd>
    <dt>{{ scope.version ? '本版输出' : '允许格式' }}</dt><dd>{{ scope.outputs.join('、') }}</dd>
    <template v-if="scope.checks?.length">
      <dt>指定交付</dt>
      <dd>最终必须交付以下全部文件，不能多交或漏交。
        <div v-for="file in scope.checks" :key="file.name" class="required-file">
          <code>{{ file.name }}</code><span v-if="file.rows != null"> · {{ file.rows }} 行数据（不含表头）</span><span v-if="file.columns != null"> · {{ file.columns }} 列</span>
        </div>
      </dd>
    </template>
    <dt>任务限额</dt><dd>最多 {{ scope.max_runs }} 次，每次 {{ scope.step_seconds }} 秒，累计 {{ scope.max_seconds }} 秒。授权有效期 {{ scope.expires_minutes }} 分钟。</dd>
    <template v-if="scope.version">
      <dt>本次脚本</dt><dd>v{{ scope.version }} · SHA-256 <code>{{ scope.sha256 }}</code></dd>
    </template>
  </dl>
</template>

<style scoped>
.code-scope{display:grid;grid-template-columns:max-content minmax(0,1fr);gap:8px 14px;font-size:13px;line-height:1.65;margin:14px 0}
.code-scope dt,.code-file small{color:var(--text-muted)}.code-scope dd{margin:0;overflow-wrap:anywhere}
.code-file{display:grid}.code-file+.code-file{margin-top:5px}.code-scope code{font-size:12px}
@media(max-width:500px){.code-scope{grid-template-columns:1fr;gap:2px}.code-scope dd{margin-bottom:7px}}
</style>

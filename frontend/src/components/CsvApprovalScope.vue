<script setup lang="ts">
import { computed } from 'vue'

const props = defineProps<{ args: Record<string, unknown> }>()
const sourceNames: Record<string, string> = {
  attachment: '会话附件', workspace_entry: '项目文件', local_node: '设备文件',
}
const source = computed(() => sourceNames[String(props.args.source_kind)] || '来源待核对')
const hash = computed(() => typeof props.args.sha256 === 'string' ? props.args.sha256.slice(0, 12) : '')
</script>

<template>
  <dl class="csv-scope" aria-label="CSV 统计授权范围">
    <dt>工具</dt><dd>CSV 统计 · {{ args.tool_version || '版本待核对' }}</dd>
    <dt>输入</dt><dd>{{ source }} · {{ args.name }}
      <span v-if="typeof args.size_bytes === 'number'"> · {{ args.size_bytes.toLocaleString() }} 字节</span>
      <span v-if="hash"> · SHA-256 <code>{{ hash }}…</code></span>
    </dd>
    <dt>服务器结果</dt><dd>{{ args.project_name || '个人文件' }} / {{ args.output_name || '文件名待核对' }}</dd>
    <dt>设备交付</dt><dd>{{ args.delivery_mode === 'create_only'
      ? `在${args.device_name || '待核对设备'}新建副本，同名时另存`
      : args.delivery_mode === 'server_only' ? '仅服务器' : '交付方式待核对' }}</dd>
    <dt>执行限制</dt><dd>{{ args.network === 'none' ? '无网络' : (args.network || '联网策略待核对') }}
      <span v-if="typeof args.timeout_seconds === 'number'"> · 最长 {{ args.timeout_seconds }} 秒</span>
      <span v-if="typeof args.memory_mib === 'number'"> · 内存 {{ args.memory_mib }} MiB</span>
      <span v-if="typeof args.cpu_cores === 'number'"> · CPU {{ args.cpu_cores }} 核</span>
      <span v-if="typeof args.pids === 'number'"> · 最多 {{ args.pids }} 个进程</span>
    </dd>
  </dl>
</template>

<style scoped>
.csv-scope{display:grid;grid-template-columns:max-content minmax(0,1fr);gap:6px 14px;margin:12px 0;font-size:13px;line-height:1.6}
.csv-scope dt{color:var(--text-secondary)}.csv-scope dd{margin:0;overflow-wrap:anywhere}
</style>

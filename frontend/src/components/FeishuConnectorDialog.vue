<script setup lang="ts">
import { ref } from 'vue'
import { NModal } from 'naive-ui'
import { Blocks, Lightbulb, MessageSquareText, Unlink, Waves, X } from 'lucide-vue-next'
import { connectorStatus, feishuCliSkills, type ConnectorCard } from '../lib/connectorCatalog'
import { effectLabel } from '../api/integrations'
import FeishuMark from './FeishuMark.vue'
import FeishuSkills from './FeishuSkills.vue'

const props = defineProps<{ card: ConnectorCard; chat: boolean; canManage: boolean }>()
const emit = defineEmits<{ close: []; configure: []; use: [example?: number, skill?: string]; disconnect: []; supplement: [] }>()
const account = props.card.service
const skills = feishuCliSkills(account)
const showSkills = ref(!props.card.examples.length && !!skills.length)
const unavailable = account?.auth_mode === 'cli' && !account.cli_ready
</script>

<template>
  <NModal show @update:show="open => !open && emit('close')">
    <section class="feishu-dialog" role="dialog" aria-modal="true" aria-labelledby="feishu-title">
      <button type="button" class="dismiss" aria-label="关闭" @click="emit('close')"><X :size="17" /></button>
      <header>
        <div class="pair" aria-hidden="true">
          <span class="ocean"><Waves :size="40" /></span><i /><i /><i /><FeishuMark class="mark" />
        </div>
        <h2 id="feishu-title">连接 {{ card.name }}</h2>
        <p>{{ card.description }}</p>
        <p v-if="unavailable" role="alert" class="setup">服务端飞书 CLI 未就绪，请联系管理员检查安装。</p>
        <p v-if="account?.connection?.missing_send_scopes?.length" class="setup">已连接，尚缺发送权限。补授权将保留原有任务，消息仍需逐条确认。</p>
        <p v-if="!account" class="setup">{{ card.template?.setup || '请联系管理员配置并开放飞书。' }}</p>
        <div class="controls">
          <button v-if="!account && canManage" type="button" class="primary" @click="emit('configure')">查看接入管理</button>
          <button v-if="account?.actions.length && (chat || account.connection?.status !== 'connected')"
            type="button" class="primary" :disabled="unavailable" @click="emit('use')">
            <MessageSquareText v-if="account.connection?.status === 'connected'" :size="17" />
            {{ !account.connection ? '连接' : account.connection.status === 'expired' ? '重新连接' : '去试试' }}
          </button>
          <button v-if="account?.connection?.missing_send_scopes?.length" type="button" :disabled="unavailable" @click="emit('supplement')">补充发送权限</button>
          <button v-if="account?.connection" type="button" @click="emit('disconnect')"><Unlink :size="16" />解绑</button>
        </div>
        <details v-if="account">
          <summary>{{ connectorStatus(account) }}{{ account.connection ? ' · ' + account.connection.account_label : '' }} · 查看权限</summary>
          <p v-for="action in account.actions" :key="action.key">
            {{ skills.some(s => s.key === action.key) ? '技能' : effectLabel[action.effect] }} · {{ action.name }} <span v-if="action.audience">（{{ action.audience }}）</span>
          </p>
          <p>示例仅带入对话草稿。发送和新增前，每次都需要你核对并确认。</p>
        </details>
      </header>
      <div v-if="skills.length" class="skill-tabs" role="group" aria-label="飞书使用方式">
        <button v-if="card.examples.length" type="button" :aria-pressed="!showSkills" @click="showSkills = false">
          <Lightbulb :size="17" />试试这样用
        </button>
        <button type="button" :aria-pressed="showSkills" @click="showSkills = true">
          <Blocks :size="17" />官方技能 · {{ skills.length }}
        </button>
      </div>
      <FeishuSkills v-if="showSkills" :skills="skills" :disabled="!chat || unavailable" @select="key => emit('use', undefined, key)" />
      <div v-else-if="card.examples.length" class="examples">
        <h3 v-if="!skills.length"><Lightbulb :size="18" />试试这样用</h3>
        <template v-for="example in card.examples" :key="example.index">
          <button v-if="account && chat" type="button" :disabled="unavailable" @click="emit('use', example.index)">
            <span>{{ example.draft }}</span><MessageSquareText :size="17" />
          </button>
          <p v-else>{{ example.draft }}</p>
        </template>
      </div>
    </section>
  </NModal>
</template>

<style scoped>
:global(.n-modal-container:has(.feishu-dialog) .n-modal-mask) { background:rgb(9 18 31 / 45%); backdrop-filter:blur(6px) }
.feishu-dialog {
  --panel:var(--surface); --fg:var(--text-primary); --muted:var(--text-muted); --row:var(--surface-sunken);
  --hover:var(--surface-raised); --line:var(--border-soft); --cta:var(--text-primary);
  position:relative; width:min(630px,calc(100vw - 28px)); max-height:calc(100dvh - 32px);
  overflow:auto; box-sizing:border-box; padding:40px 24px 24px; color:var(--fg); background:var(--panel);
  border:1px solid var(--line); border-radius:23px; box-shadow:0 18px 65px #06132335;
  font-size:14px; line-height:1.65; overflow-wrap:anywhere;
}
.feishu-dialog button { display:flex; align-items:center; gap:6px; border:0; color:inherit; background:none; font:inherit; cursor:pointer }
.feishu-dialog button:not(.primary):enabled:hover { background:var(--hover) }
.feishu-dialog button:disabled { opacity:.6; cursor:default }
.feishu-dialog :is(button,summary):focus-visible { outline:2px solid var(--focus-ring); outline-offset:2px }
.feishu-dialog .dismiss { position:absolute; top:14px; right:14px; padding:7px; border-radius:9px; color:var(--muted) }
header { text-align:center }
.pair,.ocean,.controls { display:flex; align-items:center; justify-content:center }
.pair { gap:6px }
.ocean,.mark { width:66px; height:66px }
.ocean { background:#1e68ce; color:white; margin-right:14px; border-radius:16px }
.mark { margin-left:14px }
i { border-radius:100%; width:6px; height:6px; background:var(--muted); opacity:.36 }
h2 { font-size:20px; margin:18px 0 8px; font-weight:600 }
p { margin:0 auto; max-width:510px }
.setup { margin-top:12px; color:var(--muted) }
.controls { margin-top:19px; gap:12px; flex-wrap:wrap }
.controls:empty { display:none }
.controls button { height:34px; padding:0 22px; justify-content:center; border-radius:8px; border:1px solid var(--line) }
.controls .primary { background:var(--cta); border-color:transparent; color:var(--panel); font-weight:500 }
.controls .primary:hover { background:var(--cta); opacity:.88 }
details { font-size:12px; color:var(--muted); margin-top:10px }
summary { cursor:pointer }
details p { margin-top:5px }
.examples { display:grid; gap:12px; margin-top:22px }
.skill-tabs { display:flex; align-items:center; gap:18px; flex-wrap:wrap; margin:20px 0 13px; border-bottom:1px solid var(--line) }
.skill-tabs button { padding:7px 0; color:var(--muted); border-bottom:2px solid transparent; margin-bottom:-1px }
.skill-tabs button[aria-pressed=true] { font-weight:600; color:var(--fg); border-color:currentColor }
.skill-tabs + .examples { margin-top:0 }
h3 { font-size:16px; display:flex; align-items:center; gap:5px; margin:0 0 2px; font-weight:600 }
.examples button,.examples p { display:flex; justify-content:space-between; padding:12px 16px; text-align:left; background:var(--row); max-width:none; margin:0; border-radius:15px }
.examples button svg { flex:none; color:var(--muted) }
.examples button span::before { content:'“' }
.examples button span::after { content:'”' }
@media (prefers-color-scheme: dark) {
  .feishu-dialog { --panel:#202020; --fg:#f4f4f4; --muted:#b6b6b6; --line:#404040; --row:#292929; --hover:#343434; --cta:#eee; color-scheme:dark }
  :global(.n-modal-container:has(.feishu-dialog) .n-modal-mask) { background:rgb(0 0 0 / 88%) }
}
@media (max-width:480px) {
  .feishu-dialog { padding:32px 16px 16px; border-radius:18px }
  .ocean,.mark { width:52px; height:52px }
  .controls button { padding:0 16px }
  .examples { gap:8px }
  .examples button,.examples p { padding:10px 12px; border-radius:11px }
}
</style>

<!-- 为整个应用提供中文组件、主题、弹窗和消息环境，并在根组件同步登录状态。 -->
<script setup lang="ts">
import { NConfigProvider, NDialogProvider, NMessageProvider, lightTheme, zhCN, dateZhCN } from 'naive-ui'
import { oceanTheme } from './theme'
import { onMounted, onUnmounted } from 'vue'
import { useAuth } from './stores/auth'
const auth = useAuth()
let stopSynchronization: (() => void) | undefined
// 挂载应用时开始监听跨标签页身份变化，并保存停止监听的函数。
onMounted(() => { stopSynchronization = auth.startSynchronization() })
// 卸载应用时注销身份同步监听。
onUnmounted(() => stopSynchronization?.())
</script>
<template>
  <NConfigProvider :theme="lightTheme" :theme-overrides="oceanTheme" :locale="zhCN" :date-locale="dateZhCN">
    <NDialogProvider><NMessageProvider><RouterView :key="auth.viewEpoch" /></NMessageProvider></NDialogProvider>
  </NConfigProvider>
</template>

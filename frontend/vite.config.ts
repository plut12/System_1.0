// 配置 Vite 的 Vue 插件，并将开发环境的 API 和健康检查请求代理到本地后端。
import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

export default defineConfig({
  plugins: [vue()],
  server: { proxy: {
    '/api': { target: 'http://127.0.0.1:18000', timeout: 660000, proxyTimeout: 660000 },
    '/health': 'http://127.0.0.1:18000',
  } },
})

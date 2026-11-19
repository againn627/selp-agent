import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import { VitePWA } from 'vite-plugin-pwa'

export default defineConfig({
  plugins: [
    react(),
    VitePWA({
      registerType: 'autoUpdate',
      includeAssets: ['icon.svg'],
      // 用自定义 SW，才能处理系统通知的点击跳转（notificationclick）。
      strategies: 'injectManifest',
      srcDir: 'src',
      filename: 'sw.ts',
      injectRegister: null,
      manifest: {
        name: 'Selp Agent 远程',
        short_name: 'Selp',
        description: '远程控制 selp-agent',
        theme_color: '#ffffff',
        background_color: '#ffffff',
        display: 'standalone',
        start_url: '/',
        icons: [
          { src: 'icon.svg', sizes: 'any', type: 'image/svg+xml', purpose: 'any maskable' },
        ],
      },
    }),
  ],
  server: {
    proxy: {
      // 开发时把 /remote 与 /api 转发到本机开发后端（6791），方便浏览器调试
      '/remote': { target: 'http://127.0.0.1:6791', changeOrigin: true },
      '/api': { target: 'http://127.0.0.1:6791', changeOrigin: true },
    },
  },
})

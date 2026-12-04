import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import electron from 'vite-plugin-electron'
import renderer from 'vite-plugin-electron-renderer'
import path from 'path'

const enableElectron = process.env.VITE_ELECTRON !== 'false'

export default defineConfig({
  plugins: [
    react(),
    ...(enableElectron ? [
      electron([
        {
          entry: 'electron/main.ts',
          vite: {
            build: {
              outDir: 'dist-electron',
              // Keep optional native accelerators inside ws's guarded require calls.
              commonjsOptions: { ignore: ['bufferutil', 'utf-8-validate'] },
              rollupOptions: { external: ['electron'] },
            },
          },
        },
        {
          entry: ['electron/preload.ts', 'electron/browser-preload.ts'],
          onstart(args) { args.reload() },
          vite: {
            build: {
              outDir: 'dist-electron',
              rollupOptions: { external: ['electron'] },
            },
          },
        },
      ]),
      renderer(),
    ] : []),
  ],
  resolve: {
    alias: { '@': path.resolve(__dirname, 'src') },
  },
  server: {
    // 默认只绑 IPv6 回环 ::1，导致 127.0.0.1/127.0.0.16 等 IPv4 回环地址连不上。
    // 监听所有 IPv4：覆盖回环各地址与局域网，和手机端 `vite --host` 行为一致。
    host: '0.0.0.0',
    port: 5174,
    strictPort: true,
    // 构建产物目录不进监视：electron-builder 会把 Electron 解压到 release/win-unpacked.tmp
    // 再改名成 win-unpacked，只要开发服务还开着这些目录，改名就会因句柄占用失败并卡在重试里。
    watch: {
      ignored: [
        '**/release/**',
        '**/dist-backend/**',
        '**/.packaging/**',
        '**/build/**',
        '**/.selp-agent-data/**',
      ],
    },
    proxy: {
      '/api': process.env.VITE_BACKEND_URL || 'http://127.0.0.1:6791',
    },
  },
})

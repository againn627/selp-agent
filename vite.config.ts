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
          entry: 'electron/preload.ts',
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
    port: 5174,
    strictPort: true,
    proxy: {
      '/api': process.env.VITE_BACKEND_URL || 'http://127.0.0.1:6791',
    },
  },
})

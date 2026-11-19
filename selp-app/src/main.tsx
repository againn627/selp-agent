import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import App from './App'

// injectManifest 策略下手动注册自定义 SW（含通知点击跳转处理）。
if ('serviceWorker' in navigator) {
  window.addEventListener('load', () => {
    void navigator.serviceWorker.register('/sw.js').catch(() => undefined)
  })
}

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App />
  </StrictMode>,
)

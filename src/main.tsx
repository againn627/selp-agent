import React from 'react'
import ReactDOM from 'react-dom/client'
import App from './App'
import TrayMenu from './components/TrayMenu'
import './styles/variables.css'
import './styles/global.css'
import './styles/titlebar.css'
import './styles/sidebar.css'
import './styles/chat.css'
import './styles/input.css'
import './styles/dialog.css'
import './styles/settings.css'
import './styles/workspacePanel.css'
import './styles/memoryActivity.css'
import './styles/sessionSwitcher.css'
import './styles/search.css'
import './styles/background.css'
import './styles/trayMenu.css'

// 托盘右键菜单是一个独立的小窗口，复用同一套构建产物，但只渲染菜单，不加载整个 App。
const isTrayMenu = new URLSearchParams(window.location.search).has('tray-menu')

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    {isTrayMenu ? <TrayMenu /> : <App />}
  </React.StrictMode>,
)

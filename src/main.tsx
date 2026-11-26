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
// 主窗口和托盘窗口加载的是同一个页面，CSS 也是同一份。给托盘窗口的 html 打标记，
// 让 trayMenu.css 里那些全局规则（尤其是 body::before{display:none}）只作用于托盘窗口，
// 否则会把主界面的背景图层一起隐藏，导致主页看不到背景图。
if (isTrayMenu) document.documentElement.setAttribute('data-tray-menu', '1')

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    {isTrayMenu ? <TrayMenu /> : <App />}
  </React.StrictMode>,
)

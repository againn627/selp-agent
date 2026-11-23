import { AppWindow, LogOut } from 'lucide-react'
import '@/styles/trayMenu.css'

/** 托盘图标右键菜单：独立无边框小窗口，风格与应用一致。 */
export default function TrayMenu() {
  return (
    <div className="tray-menu">
      <button type="button" className="tray-menu__item" onClick={() => window.electronAPI?.trayShowWindow()}>
        <AppWindow size={14} strokeWidth={1.7} />
        <span>显示窗口</span>
      </button>
      <div className="tray-menu__sep" />
      <button type="button" className="tray-menu__item tray-menu__item--danger" onClick={() => window.electronAPI?.trayQuit()}>
        <LogOut size={14} strokeWidth={1.7} />
        <span>退出</span>
      </button>
    </div>
  )
}

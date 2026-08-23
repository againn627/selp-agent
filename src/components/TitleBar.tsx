import { useUIStore } from '@/stores/uiStore'
import { Settings } from 'lucide-react'

export default function TitleBar() {
  const settingsOpen = useUIStore((s) => s.settingsOpen)
  const { openSettings, closeSettings } = useUIStore()

  return (
    <div className="titlebar">
      <div className="titlebar__left">
        <img className="titlebar__icon" src="icon.png" alt="" draggable={false} />
        <span className="titlebar__title">Selp Agent</span>
      </div>

      <div className="titlebar__right">
        <button
          className={`titlebar__settings-btn ${settingsOpen ? 'titlebar__settings-btn--active' : ''}`}
          onClick={() => settingsOpen ? closeSettings() : openSettings('models')}
          title="设置"
        >
          <Settings size={17} strokeWidth={1.8} aria-hidden="true" />
        </button>
        <button className="titlebar__btn" onClick={() => window.electronAPI?.minimizeWindow()} title="最小化">
          <svg width="12" height="12" viewBox="0 0 12 12"><rect y="5" width="12" height="2" fill="currentColor"/></svg>
        </button>
        <button className="titlebar__btn" onClick={() => window.electronAPI?.maximizeWindow()} title="最大化">
          <svg width="12" height="12" viewBox="0 0 12 12"><rect x="1" y="1" width="10" height="10" fill="none" stroke="currentColor" strokeWidth="1.5"/></svg>
        </button>
        <button className="titlebar__btn titlebar__btn--close" onClick={() => window.electronAPI?.closeWindow()} title="关闭">
          <svg width="12" height="12" viewBox="0 0 12 12"><path d="M1 1l10 10M11 1L1 11" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round"/></svg>
        </button>
      </div>
    </div>
  )
}

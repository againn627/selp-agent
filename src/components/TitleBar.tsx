import { useUIStore } from '@/stores/uiStore'

export default function TitleBar() {
  const settingsOpen = useUIStore((s) => s.settingsOpen)
  const { openSettings, closeSettings } = useUIStore()

  return (
    <div className="titlebar">
      <div className="titlebar__left">
        <div className="titlebar__icon">S</div>
        <span className="titlebar__title">Selp Agent</span>
      </div>

      <div className="titlebar__right">
        <button
          className={`titlebar__settings-btn ${settingsOpen ? 'titlebar__settings-btn--active' : ''}`}
          onClick={() => settingsOpen ? closeSettings() : openSettings('models')}
          title="设置"
        >
          <svg width="16" height="16" viewBox="0 0 16 16" fill="none">
            <path d="M8 10.5a2.5 2.5 0 100-5 2.5 2.5 0 000 5z" stroke="currentColor" strokeWidth="1.3"/>
            <path d="M8 1v2M8 13v2M3.05 3.05l1.4 1.4M11.55 11.55l1.4 1.4M1 8h2M13 8h2M3.05 12.95l1.4-1.4M11.55 4.45l1.4-1.4" stroke="currentColor" strokeWidth="1.3" strokeLinecap="round"/>
          </svg>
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

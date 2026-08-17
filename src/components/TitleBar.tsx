import { useUIStore } from '@/stores/uiStore'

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
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true">
            <path d="M12 15.25a3.25 3.25 0 100-6.5 3.25 3.25 0 000 6.5z" stroke="currentColor" strokeWidth="1.8"/>
            <path d="M19.4 15a1.7 1.7 0 00.34 1.88l.06.06-2.86 2.86-.06-.06A1.7 1.7 0 0015 19.4a1.7 1.7 0 00-1 .6 1.7 1.7 0 00-.4 1.1V21h-4v-.1A1.7 1.7 0 009 19.4a1.7 1.7 0 00-1.88.34l-.06.06-2.86-2.86.06-.06A1.7 1.7 0 004.6 15a1.7 1.7 0 00-.6-1 1.7 1.7 0 00-1.1-.4H3v-4h.1A1.7 1.7 0 004.6 9a1.7 1.7 0 00-.34-1.88l-.06-.06L7.06 4.2l.06.06A1.7 1.7 0 009 4.6a1.7 1.7 0 001-.6 1.7 1.7 0 00.4-1.1V3h4v.1A1.7 1.7 0 0015 4.6a1.7 1.7 0 001.88-.34l.06-.06 2.86 2.86-.06.06A1.7 1.7 0 0019.4 9a1.7 1.7 0 00.6 1 1.7 1.7 0 001.1.4h.1v4h-.1A1.7 1.7 0 0019.4 15z" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"/>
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

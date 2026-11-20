import { useUIStore } from '@/stores/uiStore'
import { Minus, PanelLeft, PanelRight, Square, X } from 'lucide-react'
import { useWorkspaceStore } from '@/stores/workspaceStore'
import { useEffect, useState } from 'react'

export default function TitleBar() {
  const [isDevelopment, setIsDevelopment] = useState(!window.electronAPI && import.meta.env.DEV)
  useEffect(() => {
    let disposed = false
    void window.electronAPI?.getAppInfo().then(info => { if (!disposed) setIsDevelopment(info.isDevelopment) })
    return () => { disposed = true }
  }, [])
  const sidebarCollapsed = useUIStore((s) => s.sidebarCollapsed)
  const toggleSidebar = useUIStore((s) => s.toggleSidebar)
  const previewVisible = useWorkspaceStore((state) => state.visible)
  const showPreview = useWorkspaceStore((state) => state.show)
  const hidePreview = useWorkspaceStore((state) => state.hide)

  return (
    <div className="titlebar">
      <div className="titlebar__left">
        <button className="titlebar__sidebar-toggle" onClick={toggleSidebar}
          title={sidebarCollapsed ? '展开侧栏' : '收起侧栏'}
          aria-label={sidebarCollapsed ? '展开侧栏' : '收起侧栏'}>
          <PanelLeft size={17} strokeWidth={1.6} />
        </button>
        <img className="titlebar__icon" src="icon.png" alt="" draggable={false} />
        <span className="titlebar__title">Selp Agent</span>
        {isDevelopment && <span className="titlebar__dev-badge">开发版</span>}
      </div>

      <div className="titlebar__right">
        <button className={`titlebar__preview-btn${previewVisible ? ' titlebar__preview-btn--active' : ''}`}
          onClick={previewVisible ? hidePreview : showPreview}
          title={previewVisible ? '收起预览区' : '展开预览区'} aria-label={previewVisible ? '收起预览区' : '展开预览区'} aria-pressed={previewVisible}>
          <PanelRight size={17} strokeWidth={1.6} />
        </button>
        <button className="titlebar__btn" onClick={() => window.electronAPI?.minimizeWindow()} title="最小化">
          <Minus size={14} strokeWidth={1.6} />
        </button>
        <button className="titlebar__btn" onClick={() => window.electronAPI?.maximizeWindow()} title="最大化">
          <Square size={13} strokeWidth={1.6} />
        </button>
        <button className="titlebar__btn titlebar__btn--close" onClick={() => window.electronAPI?.closeWindow()} title="关闭">
          <X size={14} strokeWidth={1.6} />
        </button>
      </div>
    </div>
  )
}

import { useEffect, useRef, useState } from 'react'
import { ArrowLeft, ArrowRight, Copy, ExternalLink, FolderOpen, Plus, RotateCw, X } from 'lucide-react'
import { useWorkspaceStore, type WorkspaceTab } from '@/stores/workspaceStore'

interface PreviewWebview extends HTMLElement {
  canGoBack: () => boolean
  canGoForward: () => boolean
  goBack: () => void
  goForward: () => void
  reload: () => void
  getURL: () => string
}

function WebPreview({ tab }: { tab: WorkspaceTab }) {
  const host = useRef<HTMLDivElement>(null)
  const view = useRef<PreviewWebview | null>(null)
  const [address, setAddress] = useState(tab.target)
  const [error, setError] = useState('')
  const [navigation, setNavigation] = useState({ back: false, forward: false })
  const rename = useWorkspaceStore((state) => state.rename)

  useEffect(() => {
    if (!host.current || !window.electronAPI) return
    const webview = document.createElement('webview') as PreviewWebview
    webview.className = 'workspace-preview__webview'
    webview.setAttribute('partition', 'persist:selp-preview')
    webview.setAttribute('src', tab.target)
    const updateNavigation = () => {
      setAddress(webview.getURL() || tab.target)
      setNavigation({ back: webview.canGoBack(), forward: webview.canGoForward() })
      setError('')
    }
    const onTitle = (event: Event) => {
      const title = (event as Event & { title?: string }).title
      if (title) rename(tab.id, title)
    }
    const onFailure = (event: Event) => {
      const failure = event as Event & { errorCode?: number; errorDescription?: string }
      if (failure.errorCode !== -3) setError(failure.errorDescription || '网页加载失败')
    }
    webview.addEventListener('did-navigate', updateNavigation)
    webview.addEventListener('did-navigate-in-page', updateNavigation)
    webview.addEventListener('page-title-updated', onTitle)
    webview.addEventListener('did-fail-load', onFailure)
    host.current.appendChild(webview)
    view.current = webview
    return () => { webview.remove(); view.current = null }
  }, [tab.id, tab.target, rename])

  return <div className="workspace-preview">
    <div className="workspace-preview__toolbar">
      <button title="后退" disabled={!navigation.back} onClick={() => view.current?.goBack()}><ArrowLeft size={16} /></button>
      <button title="前进" disabled={!navigation.forward} onClick={() => view.current?.goForward()}><ArrowRight size={16} /></button>
      <button title="刷新" onClick={() => view.current?.reload()}><RotateCw size={16} /></button>
      <span className="workspace-preview__address" title={address}>{address}</span>
      <button title="在浏览器打开" onClick={() => void window.electronAPI?.openWorkspaceExternal(address)}><ExternalLink size={16} /></button>
    </div>
    {error && <div className="workspace-preview__error">{error} <button onClick={() => void window.electronAPI?.openWorkspaceExternal(address)}>在浏览器打开</button></div>}
    <div className="workspace-preview__web-host" ref={host}>
      {!window.electronAPI && <iframe title={tab.title} src={tab.target} sandbox="allow-forms allow-scripts allow-same-origin" />}
    </div>
  </div>
}

function textAtLine(content: string, line: number): { before: string; current: string; after: string } | null {
  let start = 0
  for (let currentLine = 1; currentLine < line; currentLine++) {
    const next = content.indexOf('\n', start)
    if (next < 0) return null
    start = next + 1
  }
  const end = content.indexOf('\n', start)
  return {
    before: content.slice(0, start),
    current: content.slice(start, end < 0 ? content.length : end),
    after: content.slice(end < 0 ? content.length : end),
  }
}

function FilePreview({ tab, active }: { tab: WorkspaceTab; active: boolean }) {
  const [file, setFile] = useState<{ kind: 'image' | 'pdf' | 'text' | 'unsupported'; content: string } | null>(null)
  const [error, setError] = useState('')
  const scrollArea = useRef<HTMLDivElement>(null)
  const targetLine = useRef<HTMLSpanElement>(null)
  const lineParts = file?.kind === 'text' && tab.line ? textAtLine(file.content, tab.line) : null
  useEffect(() => {
    let disposed = false
    void window.electronAPI?.readWorkspaceFile(tab.target)
      .then((result) => { if (!disposed) setFile(result) })
      .catch((reason) => { if (!disposed) setError(reason instanceof Error ? reason.message : String(reason)) })
    return () => { disposed = true }
  }, [tab.target])
  useEffect(() => {
    if (!active || !lineParts) return
    const frame = requestAnimationFrame(() => {
      const area = scrollArea.current
      const target = targetLine.current
      if (!area || !target) return
      area.scrollTop += target.getBoundingClientRect().top - area.getBoundingClientRect().top - area.clientHeight / 2 + target.clientHeight / 2
    })
    return () => cancelAnimationFrame(frame)
  }, [active, file, tab.line, tab.jumpVersion])
  return <div className="workspace-preview">
    <div className="workspace-preview__toolbar">
      <span className="workspace-preview__address" title={tab.target}>{tab.target}</span>
      {tab.line && <span className="workspace-preview__line-label">第 {tab.line} 行{file?.kind === 'text' && !lineParts ? '（超出范围）' : ''}</span>}
      <button title="复制路径" onClick={() => void navigator.clipboard.writeText(tab.target)}><Copy size={16} /></button>
      <button title="在资源管理器中显示" onClick={() => void window.electronAPI?.revealWorkspaceFile(tab.target)}><FolderOpen size={16} /></button>
    </div>
    <div className="workspace-preview__file" ref={scrollArea}>
      {error ? <div className="workspace-preview__empty">{error}</div>
        : !file ? <div className="workspace-preview__empty">正在读取文件...</div>
          : file.kind === 'image' ? <img src={file.content} alt={tab.title} />
            : file.kind === 'pdf' ? <iframe src={file.content} title={tab.title} />
              : file.kind === 'text' ? <pre>{lineParts
                ? <>{lineParts.before}<span className="workspace-preview__target-line" ref={targetLine}>{lineParts.current || '\u200b'}</span>{lineParts.after}</>
                : file.content}</pre>
                : <div className="workspace-preview__empty">暂不支持预览此文件。<button onClick={() => void window.electronAPI?.revealWorkspaceFile(tab.target)}>在资源管理器中显示</button></div>}
    </div>
  </div>
}

export default function WorkspacePanel() {
  const { tabs, activeId, visible, close, select, open } = useWorkspaceStore()
  const [width, setWidth] = useState(400)
  const startResize = (event: React.MouseEvent) => {
    event.preventDefault()
    const startX = event.clientX
    const startWidth = width
    const onMove = (move: MouseEvent) => {
      const sidebarWidth = window.innerWidth >= 1140 ? 270 : 0
      const maximum = Math.min(620, window.innerWidth - sidebarWidth - 460)
      setWidth(Math.max(360, Math.min(maximum, startWidth + startX - move.clientX)))
    }
    const onUp = () => { window.removeEventListener('mousemove', onMove); window.removeEventListener('mouseup', onUp) }
    window.addEventListener('mousemove', onMove)
    window.addEventListener('mouseup', onUp)
  }

  return <aside className="workspace-panel" style={{ width, display: visible ? 'flex' : 'none' }} aria-label="预览区">
    <div className="workspace-panel__resize" onMouseDown={startResize} title="拖动调整预览区宽度" />
    <div className="workspace-panel__tabs">
      {tabs.map((tab) => <div key={tab.id} className={`workspace-panel__tab ${tab.id === activeId ? 'workspace-panel__tab--active' : ''}`}>
        <button className="workspace-panel__tab-label" onClick={() => select(tab.id)} title={tab.target}>{tab.title}</button>
        <button className="workspace-panel__tab-close" onClick={() => close(tab.id)} aria-label={`关闭 ${tab.title}`}><X size={14} /></button>
      </div>)}
      <button className="workspace-panel__add" title="打开文件" aria-label="打开文件" onClick={() => {
        void window.electronAPI?.selectAttachments('file').then((paths) => paths.forEach(open))
      }}><Plus size={18} /></button>
    </div>
    <div className="workspace-panel__contents">
      {tabs.length === 0 && <div className="workspace-panel__empty">点击上方＋打开文件，或点击对话中的链接在此预览</div>}
      {tabs.map((tab) => <div key={tab.id} className="workspace-panel__content" style={{ display: tab.id === activeId ? 'flex' : 'none' }}>
        {tab.kind === 'web' ? <WebPreview tab={tab} /> : <FilePreview tab={tab} active={visible && tab.id === activeId} />}
      </div>)}
    </div>
  </aside>
}

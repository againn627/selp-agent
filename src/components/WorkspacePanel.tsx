import { useEffect, useRef, useState } from 'react'
import { ArrowLeft, ArrowRight, Globe, Hand, Maximize, Minimize, Copy, Code2, Eye, ExternalLink, FileText, FolderOpen, Play, Plus, RotateCw, Square, X } from 'lucide-react'
import { useBrowserStore } from '@/stores/browserStore'
import { useUIStore } from '@/stores/uiStore'
import { useSessionStore } from '@/stores/sessionStore'
import { useAppStore } from '@/stores/appStore'
import { useChatStore } from '@/stores/chatStore'
import { useWorkspaceStore, type WorkspaceTab } from '@/stores/workspaceStore'
import type { WorkspaceFilePreview } from '@/types'
import { MarkdownContent } from './ChatBubble'

function WebPreview({ tab, active }: { tab: WorkspaceTab; active: boolean }) {
  const host = useRef<HTMLDivElement>(null)
  const [address,setAddress] = useState(tab.target)
  const [error,setError] = useState('')
  const browser = useBrowserStore()
  const ui = useUIStore()
  const currentSession = useSessionStore(s=>s.currentSessionId)
  const projectId = useAppStore(s=>s.currentProjectHashId) || 'default'
  const current = browser.tabs.find(t=>t.id===tab.id)
  // 暂停和占用都按会话算：别的会话在跑时，这里的标签照旧可用。
  const heldHere = browser.paused && (browser.pausedSession === '*' || browser.pausedSession === currentSession)
  const runningHere = !!currentSession && browser.activeSessions.includes(currentSession)
  const statusKind = heldHere ? 'paused' : runningHere ? 'running' : 'ready'
  const statusText = browser.status || (heldHere ? '用户已接管' : runningHere ? 'Agent 操作中' : '浏览器就绪')
  useEffect(()=>setAddress(tab.target),[tab.target])
  const command = (action:string,url?:string) => {
    void window.electronAPI?.browserCommand('navigate',{action,tab_id:tab.id,url},projectId,currentSession||'').catch(reason=>setError(String(reason)))
  }
  useEffect(()=>{
    const target=host.current
    if(!target||!window.electronAPI||!active)return
    let frame=0
    const layout=()=>{
      cancelAnimationFrame(frame)
      // Native WebContentsView sits above renderer content regardless of z-index.
      // Include local-state dialogs (such as ChangeReview), not just UI-store modals.
      const overlay = Array.from(document.querySelectorAll(
        '[aria-modal="true"], .dialog-overlay, .settings-overlay, .image-preview__overlay, .copy-context-menu, .sidebar-menu-backdrop',
      )).some(element => element.getClientRects().length > 0)
      const blocked=ui.settingsOpen||ui.projectDialogOpen||ui.providerDialogOpen||!!ui.confirmDialog||overlay
      if(blocked){void window.electronAPI?.browserLayout(null);return}
      frame=requestAnimationFrame(()=>{
        const r=target.getBoundingClientRect()
        void window.electronAPI?.browserLayout({x:r.x,y:r.y,width:r.width,height:r.height},tab.id)
      })
    }
    const resize=new ResizeObserver(layout)
    resize.observe(target)
    const mutations=new MutationObserver(layout)
    mutations.observe(document.body,{childList:true,subtree:true,attributes:true,attributeFilter:['class','style','hidden','aria-modal']})
    window.addEventListener('resize',layout)
    layout()
    return()=>{cancelAnimationFrame(frame);resize.disconnect();mutations.disconnect();window.removeEventListener('resize',layout);if(active)void window.electronAPI?.browserLayout(null)}
  },[active,tab.id,ui.settingsOpen,ui.projectDialogOpen,ui.providerDialogOpen,ui.confirmDialog])
  return <div className="workspace-preview">
    <div className="workspace-preview__toolbar" role="group" aria-label="网页导航">
      <div className="workspace-preview__navigation">
        <button title="后退" aria-label="后退" disabled={!current?.back} onClick={()=>command('back')}><ArrowLeft size={15}/></button>
        <button title="前进" aria-label="前进" disabled={!current?.forward} onClick={()=>command('forward')}><ArrowRight size={15}/></button>
        <button title="刷新" aria-label="刷新" onClick={()=>command('reload')}><RotateCw size={15}/></button>
      </div>
      <form className="workspace-preview__address-form" onSubmit={event=>{event.preventDefault();setError('');command('open',/^https?:\/\//i.test(address)?address:`https://${address}`)}}><input aria-label="网页地址" className="workspace-preview__address-input" value={address} onChange={event=>setAddress(event.target.value)}/></form>
      <button title="在外部浏览器打开" aria-label="在外部浏览器打开" onClick={()=>void window.electronAPI?.openWorkspaceExternal(tab.target)}><ExternalLink size={15}/></button>
    </div>
    <div className="workspace-preview__controls">
      <div className={`workspace-preview__status workspace-preview__status--${statusKind}`} role="status" title={statusText}>
        <span className="workspace-preview__status-dot" aria-hidden="true" />
        <span className="workspace-preview__status-text">{statusText}</span>
      </div>
      <div className="workspace-preview__control-actions">
        <button className={`workspace-preview__control${heldHere ? ' workspace-preview__control--resume' : ''}`} title={heldHere ? '恢复 Agent 的浏览器操作' : '暂停 Agent，由你操作浏览器'} onClick={()=>void window.electronAPI?.browserControl(heldHere?'resume':'takeover',currentSession||'')}>
          {heldHere ? <Play size={13} aria-hidden="true" /> : <Hand size={13} aria-hidden="true" />}
          <span>{heldHere?'交还 Agent':'接管'}</span>
        </button>
        <button className="workspace-preview__control workspace-preview__control--stop" title="停止浏览器操作和关联任务" onClick={()=>{void window.electronAPI?.browserControl('stop',currentSession||'');if(currentSession)void useChatStore.getState().stopMessage(currentSession)}}>
          <Square size={11} aria-hidden="true" /><span>停止</span>
        </button>
      </div>
    </div>
    {error&&<div className="workspace-preview__error">{error}</div>}
    <div className="workspace-preview__web-host" ref={host}>{!window.electronAPI&&<iframe title={tab.title} src={tab.target}/>}</div>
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
  const [file, setFile] = useState<WorkspaceFilePreview | null>(null)
  const [reloadVersion, setReloadVersion] = useState(0)
  const scrollArea = useRef<HTMLDivElement>(null)
  const targetLine = useRef<HTMLSpanElement>(null)
  const isMarkdown = /\.(md|markdown)$/i.test(tab.target)
  const [sourceMode, setSourceMode] = useState(!!tab.line)
  const renderMarkdown = isMarkdown && !sourceMode
  useEffect(() => { setSourceMode(!!tab.line) }, [tab.target, tab.line, tab.jumpVersion])
  const lineParts = file?.kind === 'text' && tab.line ? textAtLine(file.content, tab.line) : null
  useEffect(() => {
    if (!active) return
    let disposed = false
    setFile(null)
    if (!window.electronAPI) {
      setFile({ kind: 'error', content: '请在桌面应用中打开本地文件。' })
      return
    }
    void window.electronAPI.readWorkspaceFile(tab.target)
      .then((result) => { if (!disposed) setFile(result) })
      .catch(() => { if (!disposed) setFile({ kind: 'error', content: '文件读取失败，请重新读取或关闭预览。' }) })
    return () => { disposed = true }
  }, [tab.target, tab.jumpVersion, active, reloadVersion])
  const revealFile = () => {
    void window.electronAPI?.revealWorkspaceFile(tab.target)
      .catch(() => useUIStore.getState().showNotice('文件可能已被移动或清理，无法在资源管理器中显示。'))
  }
  useEffect(() => {
    if (!active || !lineParts || renderMarkdown) return
    const frame = requestAnimationFrame(() => {
      const area = scrollArea.current
      const target = targetLine.current
      if (!area || !target) return
      area.scrollTop += target.getBoundingClientRect().top - area.getBoundingClientRect().top - area.clientHeight / 2 + target.clientHeight / 2
    })
    return () => cancelAnimationFrame(frame)
  }, [active, file, tab.line, tab.jumpVersion, renderMarkdown])
  return <div className="workspace-preview">
    <div className="workspace-preview__toolbar">
      <span className="workspace-preview__address" title={tab.target}>{tab.target}</span>
      {tab.line && <span className="workspace-preview__line-label">第 {tab.line} 行{file?.kind === 'text' && !lineParts ? '（超出范围）' : ''}</span>}
      {isMarkdown && file?.kind === 'text' && <button
        title={sourceMode ? '切换到 Markdown 预览' : '查看 Markdown 源码'}
        aria-label={sourceMode ? '切换到 Markdown 预览' : '查看 Markdown 源码'}
        aria-pressed={sourceMode}
        onClick={() => setSourceMode(value => !value)}
      >{sourceMode ? <Eye size={16} /> : <Code2 size={16} />}</button>}
      <button title="复制路径" onClick={() => void navigator.clipboard.writeText(tab.target)}><Copy size={16} /></button>
      <button title="在资源管理器中显示" disabled={file?.kind === 'missing'} onClick={revealFile}><FolderOpen size={16} /></button>
    </div>
    <div className="workspace-preview__file" ref={scrollArea}>
      {!file ? <div className="workspace-preview__empty">正在读取文件...</div>
        : file.kind === 'missing' || file.kind === 'error' ? <div className="workspace-preview__empty" role="status">
            <p>{file.content}</p>
            <button type="button" onClick={() => setReloadVersion(value => value + 1)}>重新读取</button>
            <button type="button" onClick={() => useWorkspaceStore.getState().close(tab.id)}>关闭预览</button>
          </div>
          : file.kind === 'image' ? <img src={file.url || file.content} alt={tab.title} />
            : file.kind === 'pdf' ? <iframe src={file.url || file.content} title={tab.title} />
              : file.kind === 'text' ? renderMarkdown
                ? <MarkdownContent content={file.content} basePath={tab.target} className="workspace-preview__markdown" />
                : <pre>{lineParts
                ? <>{lineParts.before}<span className="workspace-preview__target-line" ref={targetLine}>{lineParts.current || '\u200b'}</span>{lineParts.after}</>
                : file.content}</pre>
                : <div className="workspace-preview__empty">{file.content || '暂不支持预览此文件。'}<button onClick={revealFile}>在资源管理器中显示</button></div>}
    </div>
  </div>
}

export default function WorkspacePanel() {
  const { tabs: allTabs, activeId, visible, close, select, open } = useWorkspaceStore()
  const browser = useBrowserStore()
  const sessionId = useSessionStore(s=>s.currentSessionId)||''
  const projectId = useAppStore(s=>s.currentProjectHashId)||'default'
  const tabs = allTabs.filter(tab=>tab.kind==='file'||browser.tabs.some(web=>web.id===tab.id&&web.projectId===projectId&&web.sessionId===sessionId))
  const [wide,setWide] = useState(false)
  const [width, setWidth] = useState(400)
  const [wideWidth, setWideWidth] = useState<number | null>(null)
  const panelRef = useRef<HTMLElement>(null)
  const startResize = (event: React.PointerEvent<HTMLDivElement>) => {
    if (event.button !== 0) return
    event.preventDefault()
    const handle = event.currentTarget
    const pointerId = event.pointerId
    handle.setPointerCapture(pointerId)
    const startX = event.clientX
    const startWidth = panelRef.current?.getBoundingClientRect().width ?? width
    const onMove = (move: PointerEvent) => {
      if (move.pointerId !== pointerId) return
      const workspace = panelRef.current?.parentElement
      const sidebarWidth = workspace?.querySelector('.sidebar')?.getBoundingClientRect().width ?? 0
      const maximum = (workspace?.clientWidth ?? window.innerWidth) - sidebarWidth - 320
      const nextWidth = Math.max(360, Math.min(maximum, startWidth + startX - move.clientX))
      if (wide) setWideWidth(nextWidth)
      else setWidth(nextWidth)
    }
    const onUp = (up: PointerEvent) => {
      if (up.pointerId !== pointerId) return
      handle.removeEventListener('pointermove', onMove)
      handle.removeEventListener('pointerup', onUp)
      handle.removeEventListener('pointercancel', onUp)
      handle.removeEventListener('lostpointercapture', onUp)
      if (handle.hasPointerCapture(pointerId)) handle.releasePointerCapture(pointerId)
    }
    handle.addEventListener('pointermove', onMove)
    handle.addEventListener('pointerup', onUp)
    handle.addEventListener('pointercancel', onUp)
    handle.addEventListener('lostpointercapture', onUp)
  }

  return <aside ref={panelRef} className="workspace-panel" style={{ width: wide ? wideWidth ?? '55vw' : width, display: visible ? 'flex' : 'none' }} aria-label="预览区">
    <div className="workspace-panel__resize" onPointerDown={startResize} title="拖动调整预览区宽度" />
    <div className="workspace-panel__tabs">
      <div className="workspace-panel__tab-list">
      {tabs.map((tab) => <div key={tab.id} className={`workspace-panel__tab ${tab.id === activeId ? 'workspace-panel__tab--active' : ''}`}>
        <button className="workspace-panel__tab-label" onClick={() => select(tab.id)} title={tab.target}>
          {tab.kind === 'web' ? <Globe size={13} aria-hidden="true" /> : <FileText size={13} aria-hidden="true" />}
          <span>{tab.title}</span>
        </button>
        <button className="workspace-panel__tab-close" onClick={() => close(tab.id)} aria-label={`关闭 ${tab.title}`}><X size={14} /></button>
      </div>)}
      </div>
      <div className="workspace-panel__actions" role="group" aria-label="预览区操作">
      <button className="workspace-panel__add" title="新建网页" aria-label="新建网页" onClick={()=>{void window.electronAPI?.browserCommand('tabs',{action:'create',url:'about:blank'},projectId,sessionId)}}><Globe size={15}/></button>
      <button className="workspace-panel__add" title={wide ? '还原预览区' : '放大预览区'} aria-label={wide ? '还原预览区' : '放大预览区'} aria-pressed={wide} onClick={()=>{setWide(value=>!value);setWideWidth(null)}}>{wide ? <Minimize size={15}/> : <Maximize size={15}/>}</button>
      <button className="workspace-panel__add" title="打开文件" aria-label="打开文件" onClick={() => {
        void window.electronAPI?.selectAttachments('file').then((paths) => paths.forEach(open))
      }}><Plus size={16} /></button>
      </div>
    </div>
    <div className="workspace-panel__contents">
      {tabs.length === 0 && <div className="workspace-panel__empty">点击上方＋打开文件，或点击对话中的链接在此预览</div>}
      {tabs.map((tab) => <div key={tab.id} className="workspace-panel__content" style={{ display: tab.id === activeId ? 'flex' : 'none' }}>
        {tab.kind === 'web' ? <WebPreview tab={tab} active={visible && tab.id === activeId} /> : <FilePreview tab={tab} active={visible && tab.id === activeId} />}
      </div>)}
    </div>
  </aside>
}

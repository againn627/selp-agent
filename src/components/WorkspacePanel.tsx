import { useEffect, useRef, useState } from 'react'
import { ArrowLeft, ArrowRight, Globe, Hand, Maximize2, Minimize2, Copy, ExternalLink, FileText, FolderOpen, Play, Plus, RotateCw, Square, X } from 'lucide-react'
import { useBrowserStore } from '@/stores/browserStore'
import { useUIStore } from '@/stores/uiStore'
import { useSessionStore } from '@/stores/sessionStore'
import { useAppStore } from '@/stores/appStore'
import { useChatStore } from '@/stores/chatStore'
import { useWorkspaceStore, type WorkspaceTab } from '@/stores/workspaceStore'

function WebPreview({ tab, active }: { tab: WorkspaceTab; active: boolean }) {
  const host = useRef<HTMLDivElement>(null)
  const [address,setAddress] = useState(tab.target)
  const [error,setError] = useState('')
  const browser = useBrowserStore()
  const ui = useUIStore()
  const currentSession = useSessionStore(s=>s.currentSessionId)
  const projectId = useAppStore(s=>s.currentProjectHashId) || 'default'
  const current = browser.tabs.find(t=>t.id===tab.id)
  const statusKind = browser.paused ? 'paused' : browser.owner ? 'running' : 'ready'
  const statusText = browser.status || (browser.paused ? '用户已接管' : browser.owner ? 'Agent 操作中' : '浏览器就绪')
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
      frame=requestAnimationFrame(()=>{
        const overlay=document.querySelector('.image-preview__overlay, .app-modal-overlay')
        const blocked=ui.settingsOpen||ui.projectDialogOpen||ui.providerDialogOpen||!!ui.confirmDialog||!!overlay
        if(!active||blocked){void window.electronAPI?.browserLayout(null);return}
        const r=target.getBoundingClientRect()
        void window.electronAPI?.browserLayout({x:r.x,y:r.y,width:r.width,height:r.height},tab.id)
      })
    }
    const resize=new ResizeObserver(layout)
    resize.observe(target)
    const mutations=new MutationObserver(layout)
    mutations.observe(document.body,{childList:true,subtree:true})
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
        <button className={`workspace-preview__control${browser.paused ? ' workspace-preview__control--resume' : ''}`} title={browser.paused ? '恢复 Agent 的浏览器操作' : '暂停 Agent，由你操作浏览器'} onClick={()=>void window.electronAPI?.browserControl(browser.paused?'resume':'takeover')}>
          {browser.paused ? <Play size={13} aria-hidden="true" /> : <Hand size={13} aria-hidden="true" />}
          <span>{browser.paused?'交还 Agent':'接管'}</span>
        </button>
        <button className="workspace-preview__control workspace-preview__control--stop" title="停止浏览器操作和关联任务" onClick={()=>{void window.electronAPI?.browserControl('stop');if(browser.owner)void useChatStore.getState().stopMessage(browser.owner)}}>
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
  const { tabs: allTabs, activeId, visible, close, select, open } = useWorkspaceStore()
  const browser = useBrowserStore()
  const sessionId = useSessionStore(s=>s.currentSessionId)||''
  const projectId = useAppStore(s=>s.currentProjectHashId)||'default'
  const tabs = allTabs.filter(tab=>tab.kind==='file'||browser.tabs.some(web=>web.id===tab.id&&web.projectId===projectId&&web.sessionId===sessionId))
  const [wide,setWide] = useState(false)
  const [width, setWidth] = useState(400)
  const startResize = (event: React.MouseEvent) => {
    event.preventDefault()
    const startX = event.clientX
    const startWidth = width
    const onMove = (move: MouseEvent) => {
      const sidebarWidth = window.innerWidth >= 1140 ? 270 : 0
      const maximum = window.innerWidth - sidebarWidth - 320
      setWidth(Math.max(360, Math.min(maximum, startWidth + startX - move.clientX)))
    }
    const onUp = () => { window.removeEventListener('mousemove', onMove); window.removeEventListener('mouseup', onUp) }
    window.addEventListener('mousemove', onMove)
    window.addEventListener('mouseup', onUp)
  }

  return <aside className="workspace-panel" style={{ width: wide ? 'calc(100vw - 330px)' : width, display: visible ? 'flex' : 'none' }} aria-label="预览区">
    <div className="workspace-panel__resize" onMouseDown={startResize} title="拖动调整预览区宽度" />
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
      <button className="workspace-panel__add" title={wide ? '还原预览区' : '放大预览区'} aria-label={wide ? '还原预览区' : '放大预览区'} aria-pressed={wide} onClick={()=>setWide(value=>!value)}>{wide ? <Minimize2 size={15}/> : <Maximize2 size={15}/>}</button>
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

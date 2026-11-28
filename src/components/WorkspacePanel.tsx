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
import { DESKTOP_VIEWPORT, MOBILE_VIEWPORT, clippedPreviewBounds, previewViewport, type PreviewPreset } from '../../shared/browserViewport'

type PreviewLayout = Parameters<NonNullable<Window['electronAPI']>['browserLayout']>
let pendingPreviewLayout: PreviewLayout | undefined
let previewLayoutInFlight = false

// 所有标签共用一个发送队列，切换标签或隐藏面板也会覆盖尚未发送的旧位置。
function syncPreviewLayout(...request: PreviewLayout) {
  pendingPreviewLayout = request
  if (previewLayoutInFlight) return
  previewLayoutInFlight = true
  void (async () => {
    try {
      while (pendingPreviewLayout) {
        const next = pendingPreviewLayout
        pendingPreviewLayout = undefined
        try { await window.electronAPI?.browserLayout(...next) }
        catch (error) { console.warn('浏览器预览同步失败', error) }
      }
    } finally { previewLayoutInFlight = false }
  })()
}

const previewOverlaySelector = '[aria-modal="true"], .dialog-overlay, .settings-overlay, .image-preview__overlay, .copy-context-menu, .sidebar-menu-backdrop'

function affectsPreviewOverlay(records: MutationRecord[], overlays: Element[]) {
  return records.some(record => {
    if (record.type === 'attributes') {
      const target = record.target as Element
      return target.matches(previewOverlaySelector) || overlays.some(overlay => target.contains(overlay))
    }
    return [...record.addedNodes, ...record.removedNodes].some(node => node instanceof Element &&
      (node.matches(previewOverlaySelector) || node.querySelector(previewOverlaySelector) ||
        overlays.some(overlay => node.contains(overlay))))
  })
}

function WebPreview({ tab, active, resizeRevision, onPreset }: { tab: WorkspaceTab; active: boolean; resizeRevision: number; onPreset: (width: number) => void }) {
  const host = useRef<HTMLDivElement>(null)
  const [address,setAddress] = useState(tab.target)
  const [error,setError] = useState('')
  const [selection, setSelection] = useState<{preset: PreviewPreset; revision: number}>({preset:'desktop', revision:resizeRevision})
  const preset = selection.revision === resizeRevision ? selection.preset : 'auto'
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
  // Hide only on navigation/unmount. Changing a preset must not move the live
  // page to its background host for a frame and interrupt an in-flight capture.
  useEffect(()=>{
    if(active)return()=>syncPreviewLayout(null)
  },[active,tab.id])
  const command = async (action:string,url?:string) => {
    try {
      await window.electronAPI?.browserControl('takeover',current?.sessionId || currentSession || '')
      await window.electronAPI?.browserCommand('navigate',{action,tab_id:tab.id,url},projectId,currentSession||'')
    } catch (reason) { setError(String(reason)) }
  }
  useEffect(()=>{
    const target=host.current
    if(!target||!window.electronAPI||!active)return
    const panel=target.closest('.workspace-panel')
    let frame=0
    let disposed=false
    let blocked=false
    let previousRequest=''
    let overlays=Array.from(document.querySelectorAll(previewOverlaySelector))
    const schedule=()=>{
      // 保留已安排的帧，避免高频 DOM 更新让尺寸同步一直延后。
      if(disposed||blocked||frame)return
      frame=requestAnimationFrame(()=>{
        frame=0
        const r=target.getBoundingClientRect()
        const available={width:target.clientWidth,height:target.clientHeight}
        const area={x:r.x,y:r.y,...available}
        const bounds=panel?clippedPreviewBounds(area,panel.getBoundingClientRect()):area
        if(!bounds||bounds.width<=0||bounds.height<=0){
          previousRequest=''
          syncPreviewLayout(null)
          return
        }
        const preview={
          viewport:previewViewport(preset,available),
        }
        const key=[bounds.x,bounds.y,bounds.width,bounds.height,preview.viewport.width,preview.viewport.height].join(',')
        if(key===previousRequest)return
        previousRequest=key
        syncPreviewLayout(bounds,tab.id,preview)
      })
    }
    const layout=()=>schedule()
    const checkOverlays=()=>{
      // 原生视图位于 HTML 之上，仅弹层相关变化才重新检查遮挡状态。
      overlays=Array.from(document.querySelectorAll(previewOverlaySelector))
      const next=ui.settingsOpen||ui.projectDialogOpen||ui.providerDialogOpen||!!ui.confirmDialog||
        overlays.some(element=>element.getClientRects().length>0)
      if(next){
        if(!blocked){cancelAnimationFrame(frame);frame=0;previousRequest='';syncPreviewLayout(null)}
        blocked=true
      }else{
        blocked=false
        layout()
      }
    }
    const resize=new ResizeObserver(layout)
    resize.observe(target)
    // The inner body changes size immediately; the outer panel moves it during
    // the width transition. Observe both to keep native and HTML coordinates aligned.
    if(panel)resize.observe(panel)
    const mutations=new MutationObserver(records=>{
      if(affectsPreviewOverlay(records,overlays))checkOverlays()
    })
    mutations.observe(document.body,{childList:true,subtree:true,attributes:true,attributeFilter:['class','style','hidden','aria-modal']})
    window.addEventListener('resize',layout)
    checkOverlays()
    return()=>{disposed=true;cancelAnimationFrame(frame);resize.disconnect();mutations.disconnect();window.removeEventListener('resize',layout)}
  },[active,tab.id,preset,ui.settingsOpen,ui.projectDialogOpen,ui.providerDialogOpen,ui.confirmDialog])
  return <div className="workspace-preview">
    <div className="workspace-preview__toolbar" role="group" aria-label="网页导航">
      <div className="workspace-preview__navigation">
        <button title="后退" aria-label="后退" disabled={!current?.back} onClick={()=>command('back')}><ArrowLeft size={15} strokeWidth={1.6}/></button>
        <button title="前进" aria-label="前进" disabled={!current?.forward} onClick={()=>command('forward')}><ArrowRight size={15} strokeWidth={1.6}/></button>
        <button title="刷新" aria-label="刷新" onClick={()=>command('reload')}><RotateCw size={15} strokeWidth={1.6}/></button>
      </div>
      <form className="workspace-preview__address-form" onSubmit={event=>{event.preventDefault();setError('');command('open',/^https?:\/\//i.test(address)?address:`https://${address}`)}}><input aria-label="网页地址" className="workspace-preview__address-input" value={address} onChange={event=>setAddress(event.target.value)}/></form>
      <button title="在外部浏览器打开" aria-label="在外部浏览器打开" onClick={()=>void window.electronAPI?.openWorkspaceExternal(tab.target)}><ExternalLink size={15} strokeWidth={1.6}/></button>
    </div>
    <div className="workspace-preview__controls">
      <div className={`workspace-preview__status workspace-preview__status--${statusKind}`} role="status" title={statusText}>
        <span className="workspace-preview__status-dot" aria-hidden="true" />
        <span className="workspace-preview__status-text">{statusText}</span>
      </div>
      <div className="workspace-preview__control-actions">
        <select className="workspace-preview__scale" aria-label="页面尺寸" title="选择快捷尺寸；继续拖动分栏即可自动适配，不刷新页面" value={preset} onChange={event=>{
          const next=event.target.value as PreviewPreset
          setSelection({preset:next,revision:resizeRevision})
          if(next!=='auto')onPreset(next==='desktop'?DESKTOP_VIEWPORT.width:MOBILE_VIEWPORT.width)
        }}>
          <option value="auto">自动适配</option>
          <option value="desktop">桌面 1440×900</option>
          <option value="mobile">手机 390×844</option>
        </select>
        <button className={`workspace-preview__control${heldHere ? ' workspace-preview__control--resume' : ''}`} title={heldHere ? '恢复 Agent 的浏览器操作' : '暂停 Agent，由你操作浏览器'} onClick={()=>void window.electronAPI?.browserControl(heldHere?'resume':'takeover',currentSession||'')}>
          {heldHere ? <Play size={13} strokeWidth={1.6} aria-hidden="true" /> : <Hand size={13} strokeWidth={1.6} aria-hidden="true" />}
          <span>{heldHere?'交还 Agent':'接管'}</span>
        </button>
        <button className="workspace-preview__control workspace-preview__control--stop" title="停止浏览器操作和关联任务" onClick={()=>{void window.electronAPI?.browserControl('stop',currentSession||'');if(currentSession)void useChatStore.getState().stopMessage(currentSession)}}>
          <Square size={11} strokeWidth={1.6} aria-hidden="true" /><span>停止</span>
        </button>
      </div>
    </div>
    {error&&<div className="workspace-preview__error">{error}</div>}
    <div className="workspace-preview__web-host" ref={host}>
      {window.electronAPI
        ? <div aria-hidden="true" className="workspace-preview__surface" style={{width:'100%',height:'100%'}} />
        : <iframe title={tab.title} src={tab.target}/>}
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
  const [file, setFile] = useState<WorkspaceFilePreview | null>(null)
  const [reloadVersion, setReloadVersion] = useState(0)
  const scrollArea = useRef<HTMLDivElement>(null)
  const targetLine = useRef<HTMLSpanElement>(null)
  const isMarkdown = /\.(md|markdown)$/i.test(tab.target)
  const isHtml = /\.html?$/i.test(tab.target)
  const [sourceMode, setSourceMode] = useState(!!tab.line)
  const renderMarkdown = isMarkdown && !sourceMode
  const renderHtml = isHtml && !sourceMode
  useEffect(() => { setSourceMode(!!tab.line) }, [tab.target, tab.line, tab.jumpVersion])
  const lineParts = file?.kind === 'text' && tab.line ? textAtLine(file.content, tab.line) : null
  // 路径分段：目录淡、文件名深，长路径优先保住文件名（WorkBuddy 的做法）。
  const slash = Math.max(tab.target.lastIndexOf('/'), tab.target.lastIndexOf('\\'))
  const pathDir = slash >= 0 ? tab.target.slice(0, slash + 1) : ''
  const pathName = slash >= 0 ? tab.target.slice(slash + 1) : tab.target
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
    if (!active || !lineParts || renderMarkdown || renderHtml) return
    const frame = requestAnimationFrame(() => {
      const area = scrollArea.current
      const target = targetLine.current
      if (!area || !target) return
      area.scrollTop += target.getBoundingClientRect().top - area.getBoundingClientRect().top - area.clientHeight / 2 + target.clientHeight / 2
    })
    return () => cancelAnimationFrame(frame)
  }, [active, file, tab.line, tab.jumpVersion, renderMarkdown, renderHtml])
  return <div className="workspace-preview">
    <div className="workspace-preview__toolbar">
      <span className="workspace-preview__address" title={tab.target}><span className="workspace-preview__address-dir">{pathDir}</span><span className="workspace-preview__address-name">{pathName}</span></span>
      {tab.line && <span className="workspace-preview__line-label">第 {tab.line} 行{file?.kind === 'text' && !lineParts ? '（超出范围）' : ''}</span>}
      {(isMarkdown || isHtml) && file?.kind === 'text' && <button
        title={sourceMode ? (isHtml ? '切换到网页预览' : '切换到 Markdown 预览') : '查看源码'}
        aria-label={sourceMode ? (isHtml ? '切换到网页预览' : '切换到 Markdown 预览') : '查看源码'}
        aria-pressed={sourceMode}
        onClick={() => setSourceMode(value => !value)}
      >{sourceMode ? <Eye size={16} strokeWidth={1.6} /> : <Code2 size={16} strokeWidth={1.6} />}</button>}
      <button title="复制路径" onClick={() => void navigator.clipboard.writeText(tab.target)}><Copy size={16} strokeWidth={1.6} /></button>
      <button title="在资源管理器中显示" disabled={file?.kind === 'missing'} onClick={revealFile}><FolderOpen size={16} strokeWidth={1.6} /></button>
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
                : renderHtml
                  ? <iframe srcDoc={file.content} title={tab.title} sandbox="allow-scripts allow-forms allow-modals" />
                  : <pre className="workspace-preview__code">{file.content.split('\n').map((text, i) => {
                    const lineNo = i + 1
                    const isTarget = tab.line === lineNo
                    return <span
                      key={lineNo}
                      className={`code-line${isTarget ? ' workspace-preview__target-line' : ''}`}
                      ref={isTarget ? targetLine : undefined}
                    >{text}</span>
                  })}</pre>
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
  const [width, setWidth] = useState(()=>Math.max(360,Math.min(960,window.innerWidth-640)))
  const [wideWidth, setWideWidth] = useState<number | null>(null)
  const [resizeRevisions,setResizeRevisions] = useState<Record<string,number>>({})
  // 拖拽时关掉宽度过渡，否则面板会追着鼠标慢慢缩、手感发黏。
  const [dragging, setDragging] = useState(false)
  const panelRef = useRef<HTMLElement>(null)
  const maximumWidth = () => {
    const workspace=panelRef.current?.parentElement
    const sidebarWidth=workspace?.querySelector('.sidebar')?.getBoundingClientRect().width??0
    return Math.max(360,(workspace?.clientWidth??window.innerWidth)-sidebarWidth-320)
  }
  const presetWidth = (requested:number) => {
    const next=Math.max(360,Math.min(maximumWidth(),requested+1))
    if(wide)setWideWidth(next)
    else setWidth(next)
  }
  const releasePreset = () => {
    if(activeId)setResizeRevisions(previous=>({...previous,[activeId]:(previous[activeId]||0)+1}))
  }
  const startResize = (event: React.PointerEvent<HTMLDivElement>) => {
    if (event.button !== 0) return
    event.preventDefault()
    setDragging(true)
    const handle = event.currentTarget
    const pointerId = event.pointerId
    handle.setPointerCapture(pointerId)
    const startX = event.clientX
    const startWidth = panelRef.current?.getBoundingClientRect().width ?? width
    let moved=false
    const onMove = (move: PointerEvent) => {
      if (move.pointerId !== pointerId) return
      if(move.clientX===startX&&!moved)return
      if(!moved){moved=true;releasePreset()}
      const maximum = maximumWidth()
      const nextWidth = Math.max(360, Math.min(maximum, startWidth + startX - move.clientX))
      if (wide) setWideWidth(nextWidth)
      else setWidth(nextWidth)
    }
    const onUp = (up: PointerEvent) => {
      if (up.pointerId !== pointerId) return
      setDragging(false)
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

  const panelWidth = wide ? (wideWidth != null ? `${wideWidth}px` : '55vw') : `${width}px`
  return <>
  {/* The transparent target overlaps the chat edge, outside the clipped panel
      and the native browser surface. It adds no visible space to the layout. */}
  <div className={`workspace-panel__resize-anchor${visible ? '' : ' workspace-panel__resize-anchor--hidden'}`}>
    <div className="workspace-panel__resize" onPointerDown={startResize} title="拖动调整预览区宽度" role="separator" aria-orientation="vertical" aria-label="调整预览区宽度" />
  </div>
  <aside
    ref={panelRef}
    className={`workspace-panel${visible ? '' : ' workspace-panel--hidden'}${dragging ? ' workspace-panel--dragging' : ''}`}
    style={{ '--panel-width': panelWidth } as React.CSSProperties}
    aria-label="预览区"
    aria-hidden={!visible}
  >
    {/* 内层固定成面板宽度：外层宽度收起时只裁切+平移这层，内容不会被挤压重排。 */}
    <div className="workspace-panel__body">
    <div className="workspace-panel__tabs">
      <div className="workspace-panel__tab-list">
      {tabs.map((tab) => <div key={tab.id} className={`workspace-panel__tab ${tab.id === activeId ? 'workspace-panel__tab--active' : ''}`}>
        <button className="workspace-panel__tab-label" onClick={() => select(tab.id)} title={tab.target}>
          {tab.kind === 'web' ? <Globe size={13} strokeWidth={1.6} aria-hidden="true" /> : <FileText size={13} strokeWidth={1.6} aria-hidden="true" />}
          <span>{tab.title}</span>
        </button>
        <button className="workspace-panel__tab-close" onClick={() => close(tab.id)} aria-label={`关闭 ${tab.title}`}><X size={14} strokeWidth={1.6} /></button>
      </div>)}
      </div>
      <div className="workspace-panel__actions" role="group" aria-label="预览区操作">
      <button className="workspace-panel__add" title="新建网页" aria-label="新建网页" onClick={()=>{void window.electronAPI?.browserCommand('tabs',{action:'create',url:'about:blank'},projectId,sessionId)}}><Globe size={15} strokeWidth={1.6}/></button>
      <button className="workspace-panel__add" title={wide ? '还原预览区' : '放大预览区'} aria-label={wide ? '还原预览区' : '放大预览区'} aria-pressed={wide} onClick={()=>{releasePreset();setWide(value=>!value);setWideWidth(null)}}>{wide ? <Minimize size={15} strokeWidth={1.6}/> : <Maximize size={15} strokeWidth={1.6}/>}</button>
      <button className="workspace-panel__add" title="打开文件" aria-label="打开文件" onClick={() => {
        void window.electronAPI?.selectAttachments('file').then((paths) => paths.forEach(open))
      }}><Plus size={16} strokeWidth={1.6} /></button>
      </div>
    </div>
    <div className="workspace-panel__contents">
      {tabs.length === 0 && <div className="workspace-panel__empty">点击上方＋打开文件，或点击对话中的链接在此预览</div>}
      {tabs.map((tab) => <div key={tab.id} className="workspace-panel__content" style={{ display: tab.id === activeId ? 'flex' : 'none' }}>
        {tab.kind === 'web' ? <WebPreview tab={tab} active={visible && tab.id === activeId} resizeRevision={resizeRevisions[tab.id]||0} onPreset={presetWidth} /> : <FilePreview tab={tab} active={visible && tab.id === activeId} />}
      </div>)}
    </div>
    </div>
  </aside>
  </>
}

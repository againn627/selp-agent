import { useEffect, useLayoutEffect, useId, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { ArrowLeft, ArrowRight, Globe, Hand, Maximize, Minimize, Copy, Code2, Eye, ExternalLink, FileText, FolderOpen, Play, Plus, RotateCw, Square, X } from 'lucide-react'
import { useBrowserStore } from '@/stores/browserStore'
import { useUIStore } from '@/stores/uiStore'
import { useSessionStore } from '@/stores/sessionStore'
import { useAppStore } from '@/stores/appStore'
import { useChatStore } from '@/stores/chatStore'
import { useWorkspaceStore, type WorkspaceTab } from '@/stores/workspaceStore'
import type { WorkspaceFilePreview } from '@/types'
import { MarkdownContent } from './ChatBubble'
import HtmlPreview from './HtmlPreview'
import { DESKTOP_VIEWPORT, MOBILE_VIEWPORT, clippedPreviewBounds, previewScale, previewViewport, previewZoomOffset, type PreviewPreset, type ViewportSize } from '../../shared/browserViewport'
import { installPreviewPan, previewPanHandler } from '../../shared/previewPan'
import { useAnnotationStore } from '@/stores/annotationStore'
import { applyMarkers } from '@/utils/annotationDom'

function WorkspaceButton({ title, children, ...props }: React.ButtonHTMLAttributes<HTMLButtonElement>) {
  const [anchor, setAnchor] = useState<DOMRect | null>(null)
  const tooltipRef = useRef<HTMLDivElement>(null)
  const id = useId()
  useLayoutEffect(() => {
    const tooltip = tooltipRef.current
    if (!anchor || !tooltip) return
    const { width, height } = tooltip.getBoundingClientRect()
    const left = Math.max(8, Math.min(window.innerWidth - width - 8, anchor.left + anchor.width / 2 - width / 2))
    const preferredTop = anchor.top - height - 6 >= 8 ? anchor.top - height - 6 : anchor.bottom + 6
    tooltip.style.left = `${left}px`
    tooltip.style.top = `${Math.max(8, Math.min(window.innerHeight - height - 8, preferredTop))}px`
    tooltip.style.visibility = 'visible'
  }, [anchor, title])
  const hint = (node: HTMLButtonElement) => {
    if (!title) return
    setAnchor(node.getBoundingClientRect())
  }
  return <><button {...props} aria-label={props['aria-label'] || title} aria-describedby={anchor ? id : undefined}
    onMouseEnter={event => { hint(event.currentTarget); props.onMouseEnter?.(event) }}
    onMouseLeave={event => { setAnchor(null); props.onMouseLeave?.(event) }}
    onFocus={event => { hint(event.currentTarget); props.onFocus?.(event) }}
    onBlur={event => { setAnchor(null); props.onBlur?.(event) }}
    onClick={event => { setAnchor(null); props.onClick?.(event) }}>
    {children}
  </button>{anchor && title && createPortal(<div ref={tooltipRef} id={id} role="tooltip" className="workspace-tooltip"
    style={{ visibility: 'hidden' }}>{title}</div>, document.body)}</>
}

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
  const [available, setAvailable] = useState<ViewportSize>({ width: 0, height: 0 })
  const [manualScale, setManualScale] = useState<number | null>(null)
  const viewport = previewViewport(preset, available)
  const fit = available.width && available.height ? previewScale(viewport, available) : 1
  const scale = manualScale ?? fit
  const zoomState = useRef({ viewport, available, scale, fit })
  zoomState.current = { viewport, available, scale, fit }
  const pendingScroll = useRef<{ x: number; y: number } | null>(null)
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
  useEffect(() => { setManualScale(null); pendingScroll.current = null }, [preset])
  useLayoutEffect(() => {
    const node = host.current
    if (!node) return
    const measure = () => setAvailable({ width: node.clientWidth, height: node.clientHeight })
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(node)
    return () => observer.disconnect()
  }, [])
  useLayoutEffect(() => {
    const node = host.current
    if (!node) return
    if (manualScale === null) { node.scrollLeft = 0; node.scrollTop = 0 }
    else if (pendingScroll.current) {
      node.scrollLeft = pendingScroll.current.x
      node.scrollTop = pendingScroll.current.y
    }
    pendingScroll.current = null
  }, [scale, available, manualScale])
  useEffect(() => {
    const node = host.current
    if (!node || !active) return
    const pan = previewPanHandler(node)
    const stopLocalPan = installPreviewPan(pan, node)
    const unsubscribePan = window.electronAPI?.onBrowserPan(event => {
      if (event.tabId === tab.id) pan(event.gesture)
    })
    const zoom = (delta: number, x: number, y: number) => {
      const current = zoomState.current
      if (!current.available.width || !current.available.height || !delta) return
      const next = Math.max(Math.min(0.1, current.fit), Math.min(8, current.scale * Math.exp(-Math.max(-500, Math.min(500, delta)) * 0.002)))
      if (next === current.scale) return
      const scroll = pendingScroll.current || { x: node.scrollLeft, y: node.scrollTop }
      pendingScroll.current = {
        x: previewZoomOffset(current.viewport.width, current.available.width, current.scale, next, scroll.x, x),
        y: previewZoomOffset(current.viewport.height, current.available.height, current.scale, next, scroll.y, y),
      }
      zoomState.current = { ...current, scale: next }
      setManualScale(next)
    }
    const reset = () => { pendingScroll.current = null; setManualScale(null) }
    const unsubscribe = window.electronAPI?.onBrowserZoom(event => {
      if (event.tabId !== tab.id) return
      if (event.direction === 'reset') { reset(); return }
      zoom(event.direction === 'in' ? -100 : 100, node.clientWidth / 2, node.clientHeight / 2)
    })
    const wheel = (event: WheelEvent) => {
      if (!event.ctrlKey) return
      event.preventDefault()
      const rect = node.getBoundingClientRect()
      const unit = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? node.clientHeight : 1
      zoom(event.deltaY * unit, event.clientX - rect.left, event.clientY - rect.top)
    }
    const key = (event: KeyboardEvent) => {
      if (event.ctrlKey && event.key === '1') { event.preventDefault(); reset() }
    }
    node.addEventListener('wheel', wheel, { passive: false })
    node.addEventListener('keydown', key)
    return () => { unsubscribe?.(); unsubscribePan?.(); stopLocalPan(); node.removeEventListener('wheel', wheel); node.removeEventListener('keydown', key) }
  }, [active, tab.id])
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
          scale,
          offset: { x: target.scrollLeft, y: target.scrollTop },
        }
        const key=[bounds.x,bounds.y,bounds.width,bounds.height,preview.viewport.width,preview.viewport.height,preview.scale,preview.offset.x,preview.offset.y].join(',')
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
    target.addEventListener('scroll',layout)
    checkOverlays()
    return()=>{disposed=true;cancelAnimationFrame(frame);resize.disconnect();mutations.disconnect();window.removeEventListener('resize',layout);target.removeEventListener('scroll',layout)}
  },[active,tab.id,preset,scale,ui.settingsOpen,ui.projectDialogOpen,ui.providerDialogOpen,ui.confirmDialog])
  return <div className="workspace-preview">
    <div className="workspace-preview__toolbar" role="group" aria-label="网页导航">
      <div className="workspace-preview__navigation">
        <WorkspaceButton title="后退" aria-label="后退" disabled={!current?.back} onClick={()=>command('back')}><ArrowLeft size={15} strokeWidth={1.6}/></WorkspaceButton>
        <WorkspaceButton title="前进" aria-label="前进" disabled={!current?.forward} onClick={()=>command('forward')}><ArrowRight size={15} strokeWidth={1.6}/></WorkspaceButton>
        <WorkspaceButton title="刷新" aria-label="刷新" onClick={()=>command('reload')}><RotateCw size={15} strokeWidth={1.6}/></WorkspaceButton>
      </div>
      <form className="workspace-preview__address-form" onSubmit={event=>{event.preventDefault();setError('');command('open',/^https?:\/\//i.test(address)?address:`https://${address}`)}}><input aria-label="网页地址" className="workspace-preview__address-input" value={address} onChange={event=>setAddress(event.target.value)}/></form>
      <WorkspaceButton title="在外部浏览器打开" aria-label="在外部浏览器打开" onClick={()=>void window.electronAPI?.openWorkspaceExternal(tab.target)}><ExternalLink size={15} strokeWidth={1.6}/></WorkspaceButton>
    </div>
    <div className="workspace-preview__controls">
      <div className={`workspace-preview__status workspace-preview__status--${statusKind}`} role="status" title={`${statusText} · Ctrl + 滚轮缩放 · Ctrl + 拖动平移 · Ctrl + 1 适应窗口`}>
        <span className="workspace-preview__status-dot" aria-hidden="true" />
        <span className="workspace-preview__status-text">{statusText} · {Math.round(scale * 100)}%</span>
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
        <WorkspaceButton className={`workspace-preview__control${heldHere ? ' workspace-preview__control--resume' : ''}`} title={heldHere ? '恢复 Agent 的浏览器操作' : '暂停 Agent，由你操作浏览器'} onClick={()=>void window.electronAPI?.browserControl(heldHere?'resume':'takeover',currentSession||'')}>
          {heldHere ? <Play size={13} strokeWidth={1.6} aria-hidden="true" /> : <Hand size={13} strokeWidth={1.6} aria-hidden="true" />}
          <span>{heldHere?'交还 Agent':'接管'}</span>
        </WorkspaceButton>
        <WorkspaceButton className="workspace-preview__control workspace-preview__control--stop" title="停止浏览器操作和关联任务" onClick={()=>{void window.electronAPI?.browserControl('stop',currentSession||'');if(currentSession)void useChatStore.getState().stopMessage(currentSession)}}>
          <Square size={11} strokeWidth={1.6} aria-hidden="true" /><span>停止</span>
        </WorkspaceButton>
      </div>
    </div>
    {error&&<div className="workspace-preview__error">{error}</div>}
    <div className="workspace-preview__web-host" ref={host}>
      {window.electronAPI
        ? <div aria-hidden="true" className="workspace-preview__surface" style={{width:Math.max(available.width,viewport.width * scale),height:Math.max(available.height,viewport.height * scale)}} />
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
  const loadedPath = useRef(tab.target)
  const targetLine = useRef<HTMLSpanElement>(null)
  const isMarkdown = /\.(md|markdown)$/i.test(tab.target)
  const isHtml = /\.html?$/i.test(tab.target)
  const [sourceMode, setSourceMode] = useState(!!tab.line)
  const renderMarkdown = isMarkdown && !sourceMode
  const renderHtml = isHtml && !sourceMode
  const annotations = useAnnotationStore((state) => state.annotations)
  const annotationVersion = useAnnotationStore((state) => state.version)
  const fileRef = useRef<HTMLDivElement>(null)
  useEffect(() => { setSourceMode(!!tab.line) }, [tab.target, tab.line, tab.jumpVersion])
  const lineParts = file?.kind === 'text' && tab.line ? textAtLine(file.content, tab.line) : null
  // 路径分段：目录淡、文件名深，长路径优先保住文件名（WorkBuddy 的做法）。
  const slash = Math.max(tab.target.lastIndexOf('/'), tab.target.lastIndexOf('\\'))
  const pathDir = slash >= 0 ? tab.target.slice(0, slash + 1) : ''
  const pathName = slash >= 0 ? tab.target.slice(slash + 1) : tab.target
  useEffect(() => {
    if (!active) return
    let disposed = false
    if (loadedPath.current !== tab.target) {
      loadedPath.current = tab.target
      setFile(null)
    }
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
  const openFile = () => {
    void window.electronAPI?.openWorkspaceFile(tab.target)
      .catch(() => useUIStore.getState().showNotice('无法打开文件，请检查文件是否存在或是否已设置默认程序。', 'error'))
  }
  // 加载该文件的备注，并在文本/源码预览上绘制高亮。
  useEffect(() => { if (active) void useAnnotationStore.getState().loadFile(tab.target) }, [active, tab.target])
  useEffect(() => {
    if (!active) return
    applyMarkers(fileRef.current, annotations, (ann) => ann.target_path === tab.target)
  }, [active, tab.target, file, sourceMode, annotations, annotationVersion])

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
      {(isMarkdown || isHtml) && file?.kind === 'text' && <WorkspaceButton
        title={sourceMode ? (isHtml ? '切换到网页预览' : '切换到 Markdown 预览') : '查看源码'}
        aria-label={sourceMode ? (isHtml ? '切换到网页预览' : '切换到 Markdown 预览') : '查看源码'}
        aria-pressed={sourceMode}
        onClick={() => setSourceMode(value => !value)}
      >{sourceMode ? <Eye size={16} strokeWidth={1.6} /> : <Code2 size={16} strokeWidth={1.6} />}</WorkspaceButton>}
      <WorkspaceButton title="复制路径" onClick={() => { void navigator.clipboard.writeText(tab.target).then(() => useUIStore.getState().showNotice('路径已复制', 'info')).catch(() => useUIStore.getState().showNotice('复制路径失败', 'error')) }}><Copy size={16} strokeWidth={1.6} /></WorkspaceButton>
      <WorkspaceButton title="使用默认程序打开" disabled={!file || file.kind === 'missing' || file.kind === 'error'} onClick={openFile}><ExternalLink size={16} strokeWidth={1.6} /></WorkspaceButton>
      <WorkspaceButton title="在资源管理器中显示" disabled={file?.kind === 'missing'} onClick={revealFile}><FolderOpen size={16} strokeWidth={1.6} /></WorkspaceButton>
    </div>
    <div className="workspace-preview__file" ref={scrollArea}
      onClick={(event) => {
        const mark = (event.target as Element)?.closest?.('.annotation-marker[data-annotation-id]') as HTMLElement | null
        if (!mark?.dataset.annotationId) return
        event.preventDefault()
        const found = annotations.find((a) => a.id === mark.dataset.annotationId)
        if (found) useAnnotationStore.getState().highlight(found.id)
      }}>
      {!file ? <div className="workspace-preview__empty">正在读取文件...</div>
        : file.kind === 'missing' || file.kind === 'error' ? <div className="workspace-preview__empty" role="status">
            <p>{file.content}</p>
            <WorkspaceButton type="button" onClick={() => setReloadVersion(value => value + 1)}>重新读取</WorkspaceButton>
            <WorkspaceButton type="button" onClick={() => useWorkspaceStore.getState().close(tab.id)}>关闭预览</WorkspaceButton>
          </div>
          : file.kind === 'image' ? <img src={file.url || file.content} alt={tab.title} />
            : file.kind === 'pdf' ? <iframe src={file.url || file.content} title={tab.title} />
              : file.kind === 'text' ? renderMarkdown
                ? <div className="workspace-preview__annot-host" ref={fileRef} data-annotation-source="file" data-target-path={tab.target}>
                    <MarkdownContent content={file.content} basePath={tab.target} className="workspace-preview__markdown" annotation={{}} />
                  </div>
                : renderHtml
                  ? <HtmlPreview content={file.content} title={tab.title} />
                  : <pre className="workspace-preview__code" ref={fileRef as never} data-annotation-source="file" data-target-path={tab.target}>{file.content.split('\n').map((text, i) => {
                    const lineNo = i + 1
                    const isTarget = tab.line === lineNo
                    return <span
                      key={lineNo}
                      className={`code-line${isTarget ? ' workspace-preview__target-line' : ''}`}
                      ref={isTarget ? targetLine : undefined}
                    >{text}</span>
                  })}</pre>
                : <div className="workspace-preview__unsupported" role="status">
                    <div className="workspace-preview__file-icon"><FileText size={32} strokeWidth={1.4} /></div>
                    <h3>暂不支持内置预览</h3>
                    <p className="workspace-preview__file-name" title={tab.target}>{pathName}</p>
                    <p>{file.content || '可以使用系统默认程序打开文件，或查看文件所在目录。'}</p>
                    <div className="workspace-preview__file-actions">
                      <WorkspaceButton className="btn btn--secondary" onClick={revealFile}><FolderOpen size={15} />查看目录</WorkspaceButton>
                      <WorkspaceButton className="btn btn--primary" onClick={openFile}><ExternalLink size={15} />打开</WorkspaceButton>
                    </div>
                  </div>}
    </div>
  </div>
}

export default function WorkspacePanel() {
  const { tabs: allTabs, activeId, visible, close, closeMany, select, open } = useWorkspaceStore()
  const browser = useBrowserStore()
  const sessionId = useSessionStore(s=>s.currentSessionId)||''
  const projectId = useAppStore(s=>s.currentProjectHashId)||'default'
  const tabs = allTabs.filter(tab=>tab.kind==='file'||browser.tabs.some(web=>web.id===tab.id&&web.projectId===projectId&&web.sessionId===sessionId))
  const [menu, setMenu] = useState<{ x: number; y: number; tabId?: string; list: boolean } | null>(null)
  const menuRef = useRef<HTMLDivElement>(null)
  const tabListRef = useRef<HTMLDivElement>(null)
  const menuTrigger = useRef<HTMLElement | null>(null)
  const menuTarget = tabs.find(tab => tab.id === (menu?.tabId || activeId))
  const closeTabs = (ids: string[]) => {
    setMenu(null)
    void closeMany(ids).catch(error => useUIStore.getState().showNotice(String(error), 'error'))
  }
  useEffect(() => {
    if (!visible) setMenu(null)
    const node = Array.from(tabListRef.current?.children || []).find(child => (child as HTMLElement).dataset.tabId === activeId)
    node?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
  }, [activeId, visible, tabs.length])
  useEffect(() => { setMenu(null) }, [projectId, sessionId])
  useLayoutEffect(() => {
    const node = menuRef.current
    if (!menu || !node) return
    const bounds = node.getBoundingClientRect()
    node.style.left = `${Math.max(8, Math.min(menu.x, window.innerWidth - bounds.width - 8))}px`
    node.style.top = `${Math.max(8, Math.min(menu.y, window.innerHeight - bounds.height - 8))}px`
    node.querySelector<HTMLButtonElement>('button:not(:disabled)')?.focus({ preventScroll: true })
    return () => { if (node.contains(document.activeElement)) menuTrigger.current?.focus({ preventScroll: true }) }
  }, [menu])
  useEffect(() => {
    if (!menu) return
    const outside = (event: PointerEvent) => { if (!menuRef.current?.contains(event.target as Node)) setMenu(null) }
    const dismiss = () => setMenu(null)
    document.addEventListener('pointerdown', outside, true)
    window.addEventListener('resize', dismiss)
    window.addEventListener('blur', dismiss)
    return () => {
      document.removeEventListener('pointerdown', outside, true)
      window.removeEventListener('resize', dismiss)
      window.removeEventListener('blur', dismiss)
    }
  }, [menu])
  const [wide,setWide] = useState(false)
  const [width, setWidth] = useState(()=>Math.max(360,Math.min(960,window.innerWidth-720)))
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
  {menu && createPortal(<div ref={menuRef} className="copy-context-menu workspace-tab-menu" role="menu" aria-label={menu.list ? '全部页签' : '页签操作'}
    style={{ left: menu.x, top: menu.y }}
    onContextMenu={event => event.preventDefault()}
    onKeyDown={event => {
      if (event.key === 'Escape' || event.key === 'Tab') { event.preventDefault(); setMenu(null) }
      if (['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) {
        event.preventDefault()
        const buttons = Array.from(menuRef.current?.querySelectorAll<HTMLButtonElement>('button:not(:disabled)') || [])
        const index = buttons.indexOf(document.activeElement as HTMLButtonElement)
        const next = event.key === 'Home' ? 0 : event.key === 'End' ? buttons.length - 1
          : (index + (event.key === 'ArrowDown' ? 1 : -1) + buttons.length) % buttons.length
        buttons[next]?.focus()
      }
    }}>
    {menu.list && <>
      <div className="workspace-tab-menu__heading">全部页签 <span>{tabs.length}</span></div>
      <div className="workspace-tab-menu__list">
        {tabs.length === 0 && <div className="workspace-tab-menu__empty">没有打开的页签</div>}
        {tabs.map(tab => <div className={`workspace-tab-menu__row${tab.id === activeId ? ' is-active' : ''}`} key={tab.id}>
          <WorkspaceButton className="workspace-tab-menu__select" role="menuitem" title={tab.target} onClick={() => { select(tab.id); setMenu(null) }}>
            {tab.kind === 'web' ? <Globe size={14} /> : <FileText size={14} />}
            <span><strong>{tab.title}</strong><small>{tab.target}</small></span>
          </WorkspaceButton>
          <WorkspaceButton className="workspace-tab-menu__close" role="menuitem" title={`关闭 ${tab.title}`} onClick={() => close(tab.id)}><X size={14} /></WorkspaceButton>
        </div>)}
      </div>
      <div className="workspace-tab-menu__divider" />
    </>}
    <WorkspaceButton role="menuitem" disabled={!menuTarget} onClick={() => menuTarget && closeTabs([menuTarget.id])}>关闭{menu.list ? '当前页签' : '此页签'}</WorkspaceButton>
    <WorkspaceButton role="menuitem" disabled={!menuTarget || tabs.length < 2} onClick={() => closeTabs(tabs.filter(tab => tab.id !== menuTarget?.id).map(tab => tab.id))}>关闭其它页签</WorkspaceButton>
    <WorkspaceButton role="menuitem" disabled={!tabs.length} onClick={() => closeTabs(tabs.map(tab => tab.id))}>全部关闭</WorkspaceButton>
  </div>, document.body)}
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
      <div className="workspace-panel__tab-list" ref={tabListRef} role="tablist" aria-label="预览页签">
      {tabs.map((tab) => <div key={tab.id} data-tab-id={tab.id} className={`workspace-panel__tab ${tab.id === activeId ? 'workspace-panel__tab--active' : ''}`}
        onContextMenu={event => {
          event.preventDefault()
          menuTrigger.current = event.currentTarget.querySelector('button')
          setMenu({ x: event.clientX, y: event.clientY, tabId: tab.id, list: false })
        }}>
        <WorkspaceButton className="workspace-panel__tab-label" role="tab" aria-selected={tab.id === activeId} onClick={() => select(tab.id)} title={tab.target}>
          {tab.kind === 'web' ? <Globe size={13} strokeWidth={1.6} aria-hidden="true" /> : <FileText size={13} strokeWidth={1.6} aria-hidden="true" />}
          <span>{tab.title}</span>
        </WorkspaceButton>
        <WorkspaceButton className="workspace-panel__tab-close" onClick={() => close(tab.id)} aria-label={`关闭 ${tab.title}`}><X size={14} strokeWidth={1.6} /></WorkspaceButton>
      </div>)}
      </div>
      <WorkspaceButton className="workspace-panel__add" title="新建网页" aria-label="新建网页" onClick={()=>{void window.electronAPI?.browserCommand('tabs',{action:'create',url:'about:blank'},projectId,sessionId)}}><Plus size={16} strokeWidth={1.6}/></WorkspaceButton>
      <div className="workspace-panel__actions" role="group" aria-label="预览区操作">
      <WorkspaceButton className="workspace-panel__add" title="全部页签与关闭操作" aria-label="全部页签与关闭操作" aria-haspopup="menu" aria-expanded={!!menu?.list} onClick={event => {
        if (menu?.list) { setMenu(null); return }
        const rect = event.currentTarget.getBoundingClientRect()
        menuTrigger.current = event.currentTarget
        setMenu({ x: rect.right - 300, y: rect.bottom + 6, list: true })
      }}><svg width="17" height="17" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><circle cx="5" cy="12" r="1.8"/><circle cx="12" cy="12" r="1.8"/><circle cx="19" cy="12" r="1.8"/></svg></WorkspaceButton>
      <WorkspaceButton className="workspace-panel__add" title={wide ? '还原预览区' : '放大预览区'} aria-label={wide ? '还原预览区' : '放大预览区'} aria-pressed={wide} onClick={()=>{releasePreset();setWide(value=>!value);setWideWidth(null)}}>{wide ? <Minimize size={15} strokeWidth={1.6}/> : <Maximize size={15} strokeWidth={1.6}/>}</WorkspaceButton>
      <WorkspaceButton className="workspace-panel__add" title="打开文件" aria-label="打开文件" onClick={() => {
        void window.electronAPI?.selectAttachments('file').then((paths) => paths.forEach(open))
      }}><FolderOpen size={16} strokeWidth={1.6} /></WorkspaceButton>
      </div>
    </div>
    <div className="workspace-panel__contents">
      {tabs.length === 0 && <div className="workspace-panel__empty">点击上方＋新建网页，点击文件夹打开文件，或点击对话中的链接在此预览</div>}
      {tabs.map((tab) => <div key={tab.id} className="workspace-panel__content" style={{ display: tab.id === activeId ? 'flex' : 'none' }}>
        {tab.kind === 'web' ? <WebPreview tab={tab} active={visible && tab.id === activeId} resizeRevision={resizeRevisions[tab.id]||0} onPreset={presetWidth} /> : <FilePreview tab={tab} active={visible && tab.id === activeId} />}
      </div>)}
    </div>
    </div>
  </aside>
  </>
}

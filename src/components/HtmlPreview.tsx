import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { previewScale, previewZoomOffset, type ViewportSize } from '../../shared/browserViewport'
import { installPreviewPan, previewPanHandler } from '../../shared/previewPan'

const INITIAL_VIEWPORT = { width: 1920, height: 1080 }

// srcDoc 保持隔离域，通过受限消息传递手势，不开启 allow-same-origin。
function installPreviewBridge(channel: string) {
  document.addEventListener('wheel', event => {
    if (!event.ctrlKey) return
    event.preventDefault()
    event.stopImmediatePropagation()
    parent.postMessage({ channel, kind: 'zoom', delta: event.deltaY, mode: event.deltaMode, x: event.clientX, y: event.clientY }, '*')
  }, { capture: true, passive: false })
  document.addEventListener('keydown', event => {
    if (!event.ctrlKey || event.key !== '1') return
    event.preventDefault()
    event.stopImmediatePropagation()
    parent.postMessage({ channel, kind: 'fit' }, '*')
  }, true)
  // 只在加载完成时测量内容，避免 vh 布局与画布尺寸反复互相撑大。
  window.addEventListener('load', () => requestAnimationFrame(() => {
    parent.postMessage({ channel, kind: 'size', width: Math.max(document.documentElement.scrollWidth, document.body?.scrollWidth || 0),
      height: Math.max(document.documentElement.scrollHeight, document.body?.scrollHeight || 0) }, '*')
  }), { once: true })
}

function previewDocument(content: string, channel: string) {
  const script = `<script>(${installPreviewBridge.toString()})(${JSON.stringify(channel)});` +
    `(${installPreviewPan.toString()})(gesture => parent.postMessage({ channel: ${JSON.stringify(channel)}, kind: 'pan', ...gesture }, '*'))<` + '/script>'
  if (/<head\b[^>]*>/i.test(content)) return content.replace(/<head\b[^>]*>/i, match => match + script)
  if (/<html\b[^>]*>/i.test(content)) return content.replace(/<html\b[^>]*>/i, match => `${match}<head>${script}</head>`)
  return script + content
}

export default function HtmlPreview({ content, title }: { content: string; title: string }) {
  const channel = useMemo(() => crypto.randomUUID(), [content])
  // 缩放和调整面板大小都不会修改 srcDoc，保留页面脚本、输入和播放状态。
  const srcDoc = useMemo(() => previewDocument(content, channel), [content, channel])
  const host = useRef<HTMLDivElement>(null)
  const frame = useRef<HTMLIFrameElement>(null)
  const [viewport, setViewport] = useState<ViewportSize>(INITIAL_VIEWPORT)
  const [available, setAvailable] = useState<ViewportSize>({ width: 0, height: 0 })
  const [manualScale, setManualScale] = useState<number | null>(null)
  const pendingScroll = useRef<{ x: number; y: number } | null>(null)
  const fit = available.width && available.height ? previewScale(viewport, available) : 1
  const scale = manualScale ?? fit
  const state = useRef({ viewport, available, scale, fit })
  state.current = { viewport, available, scale, fit }

  useEffect(() => {
    setViewport(INITIAL_VIEWPORT)
    setManualScale(null)
    pendingScroll.current = null
  }, [srcDoc])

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
  }, [scale, viewport, available, manualScale])

  useEffect(() => {
    const node = host.current
    if (!node) return
    const pan = previewPanHandler(node)
    const stopLocalPan = installPreviewPan(pan, node)
    const zoom = (delta: number, mode: number, x: number, y: number) => {
      const current = state.current
      if (!current.available.width || !current.available.height || !delta) return
      const unit = mode === 1 ? 16 : mode === 2 ? current.viewport.height : 1
      const next = Math.max(Math.min(0.1, current.fit), Math.min(8,
        current.scale * Math.exp(-Math.max(-500, Math.min(500, delta * unit)) * 0.002)))
      if (next === current.scale) return
      pendingScroll.current = {
        x: previewZoomOffset(current.viewport.width, current.available.width, current.scale, next, node.scrollLeft, x),
        y: previewZoomOffset(current.viewport.height, current.available.height, current.scale, next, node.scrollTop, y),
      }
      state.current = { ...current, scale: next }
      setManualScale(next)
    }
    const receive = (event: MessageEvent) => {
      if (event.source !== frame.current?.contentWindow || event.data?.channel !== channel) return
      const data = event.data
      if (data.kind === 'pan' && ['start', 'move', 'end'].includes(data.phase) && [data.x, data.y].every(Number.isFinite)) pan(data)
      if (data.kind === 'fit') setManualScale(null)
      if (data.kind === 'size' && Number.isFinite(data.width) && Number.isFinite(data.height)) {
        setViewport({ width: Math.min(16384, Math.max(INITIAL_VIEWPORT.width, Math.ceil(data.width))),
          height: Math.min(65536, Math.max(INITIAL_VIEWPORT.height, Math.ceil(data.height))) })
      }
      if (data.kind === 'zoom' && [data.delta, data.mode, data.x, data.y].every(Number.isFinite)) {
        const rect = node.getBoundingClientRect(), child = frame.current!.getBoundingClientRect()
        zoom(data.delta, data.mode, child.left - rect.left + data.x * state.current.scale,
          child.top - rect.top + data.y * state.current.scale)
      }
    }
    const wheel = (event: WheelEvent) => {
      if (!event.ctrlKey) return
      event.preventDefault()
      const rect = node.getBoundingClientRect()
      zoom(event.deltaY, event.deltaMode, event.clientX - rect.left, event.clientY - rect.top)
    }
    const key = (event: KeyboardEvent) => {
      if (event.ctrlKey && event.key === '1') { event.preventDefault(); setManualScale(null) }
    }
    window.addEventListener('message', receive)
    node.addEventListener('wheel', wheel, { passive: false })
    node.addEventListener('keydown', key)
    return () => {
      window.removeEventListener('message', receive)
      node.removeEventListener('wheel', wheel)
      node.removeEventListener('keydown', key)
      stopLocalPan()
    }
  }, [channel])

  return <div className="workspace-html-preview">
    <div className="workspace-html-preview__scroll" ref={host}>
      <div className="workspace-html-preview__canvas" style={{ width: Math.max(available.width, viewport.width * scale), height: Math.max(available.height, viewport.height * scale) }}>
        <div className="workspace-html-preview__page" style={{ width: viewport.width * scale, height: viewport.height * scale }}>
          <iframe ref={frame} srcDoc={srcDoc} title={title} sandbox="allow-scripts allow-forms allow-modals"
            style={{ width: viewport.width, height: viewport.height, transform: `scale(${scale})` }} />
        </div>
      </div>
    </div>
    <div className="workspace-html-preview__hint" aria-hidden="true">{Math.round(scale * 100)}% · Ctrl + 滚轮缩放 · Ctrl + 拖动平移 · Ctrl + 1 适应窗口</div>
  </div>
}

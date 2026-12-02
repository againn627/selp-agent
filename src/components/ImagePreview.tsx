import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { Minus, Plus, X } from 'lucide-react'
import '@/styles/imagePreview.css'

interface Props {
  path: string
  name: string
  preview?: string
  /** 网络图片：preview 已是完整地址，直接展示，不读取本地文件。 */
  remote?: boolean
  onClose: () => void
}

type Size = { width: number; height: number }
type Point = { x: number; y: number }
const PADDING = 32

function zoomPosition(image: Size, viewport: Size, scale: number, nextScale: number, scroll: Point, anchor: Point): Point {
  const axis = (imageSize: number, viewSize: number, offset: number, point: number) => {
    const previousCanvas = Math.max(viewSize, imageSize * scale + PADDING)
    const nextCanvas = Math.max(viewSize, imageSize * nextScale + PADDING)
    const imagePoint = (offset + point - (previousCanvas - imageSize * scale) / 2) / scale
    const nextOffset = imagePoint * nextScale + (nextCanvas - imageSize * nextScale) / 2 - point
    return Math.max(0, Math.min(nextCanvas - viewSize, nextOffset))
  }
  return { x: axis(image.width, viewport.width, scroll.x, anchor.x), y: axis(image.height, viewport.height, scroll.y, anchor.y) }
}

export default function ImagePreview({ path, name, preview, remote, onClose }: Props) {
  const [image, setImage] = useState(preview || '')
  const [error, setError] = useState(false)
  const [natural, setNatural] = useState<Size>({ width: 0, height: 0 })
  const [viewport, setViewport] = useState<Size>({ width: 0, height: 0 })
  const [scale, setScale] = useState(1)
  const [fitMode, setFitMode] = useState(true)
  const [dragging, setDragging] = useState(false)
  const bodyRef = useRef<HTMLDivElement>(null)
  const pendingScroll = useRef<Point | null>(null)
  const pan = useRef<{ pointerId: number; x: number; y: number } | null>(null)
  const closeRef = useRef<HTMLButtonElement>(null)
  const onCloseRef = useRef(onClose)
  onCloseRef.current = onClose
  const fitScale = natural.width && viewport.width
    ? Math.min(1, Math.max(1, viewport.width - PADDING) / natural.width, Math.max(1, viewport.height - PADDING) / natural.height) : 1
  const minScale = Math.min(0.1, fitScale)

  useEffect(() => {
    let disposed = false
    setImage(preview || '')
    setError(false)
    if (!preview) setNatural({ width: 0, height: 0 })
    setFitMode(true)
    pendingScroll.current = null
    pan.current = null
    setDragging(false)
    if (remote) return () => { disposed = true }
    if (!window.electronAPI) {
      setError(true)
      return
    }
    void window.electronAPI.readAttachmentPreview(path, true)
      .then((result) => {
        if (disposed) return
        if (result) setImage(result)
        else setError(true)
      })
      .catch(() => { if (!disposed) setError(true) })
    return () => { disposed = true }
  }, [path, preview, remote])

  useLayoutEffect(() => {
    const body = bodyRef.current
    if (!body) return
    const measure = () => setViewport({ width: body.clientWidth, height: body.clientHeight })
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(body)
    return () => observer.disconnect()
  }, [])

  useLayoutEffect(() => {
    const body = bodyRef.current
    if (!body) return
    if (fitMode && natural.width && viewport.width) {
      setScale(fitScale)
      body.scrollLeft = 0
      body.scrollTop = 0
    } else if (pendingScroll.current) {
      body.scrollLeft = pendingScroll.current.x
      body.scrollTop = pendingScroll.current.y
      pendingScroll.current = null
    }
  }, [scale, fitMode, fitScale, natural.width, viewport.width])

  const zoom = useCallback((requested: number, anchor?: Point) => {
    const body = bodyRef.current
    if (!body || !natural.width || !viewport.width) return
    const next = Math.max(minScale, Math.min(8, requested))
    if (next === scale) return
    pendingScroll.current = zoomPosition(natural, viewport, scale, next,
      { x: body.scrollLeft, y: body.scrollTop }, anchor || { x: viewport.width / 2, y: viewport.height / 2 })
    setFitMode(false)
    setScale(next)
  }, [natural, viewport, scale, minScale])

  useEffect(() => {
    const body = bodyRef.current
    if (!body) return
    const wheel = (event: WheelEvent) => {
      if (!natural.width || !event.deltaY) return
      // 原生非 passive 监听，避免滚轮缩放时同时滚动预览或聊天页面。
      event.preventDefault()
      const unit = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? viewport.height : 1
      const delta = Math.max(-500, Math.min(500, event.deltaY * unit))
      const rect = body.getBoundingClientRect()
      zoom(scale * Math.exp(-delta * 0.002), { x: event.clientX - rect.left, y: event.clientY - rect.top })
    }
    body.addEventListener('wheel', wheel, { passive: false })
    return () => body.removeEventListener('wheel', wheel)
  }, [natural.width, viewport.height, scale, zoom])

  const fit = () => {
    pendingScroll.current = null
    setFitMode(true)
    setScale(fitScale)
    if (bodyRef.current) { bodyRef.current.scrollLeft = 0; bodyRef.current.scrollTop = 0 }
  }
  const stopPan = () => { pan.current = null; setDragging(false) }
  const canPan = natural.width * scale + PADDING > viewport.width || natural.height * scale + PADDING > viewport.height

  useEffect(() => {
    const previousFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null
    closeRef.current?.focus()
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onCloseRef.current()
    }
    window.addEventListener('keydown', onKeyDown)
    return () => {
      window.removeEventListener('keydown', onKeyDown)
      previousFocus?.focus()
    }
  }, [])

  return createPortal(
    <div className="image-preview__overlay" onMouseDown={(event) => {
      if (event.target === event.currentTarget) onClose()
    }}>
      <section className="image-preview__dialog" role="dialog" aria-modal="true" aria-labelledby="image-preview-title">
        <div className="image-preview__header">
          <span className="image-preview__name" id="image-preview-title" title={path}>{name}</span>
          <div className="image-preview__controls">
            <button type="button" disabled={!natural.width || scale <= minScale} onClick={() => zoom(scale / 1.25)} title="缩小" aria-label="缩小图片"><Minus size={16} /></button>
            <span className="image-preview__scale" aria-live="polite">{natural.width ? `${Math.round(scale * 100)}%` : '—'}</span>
            <button type="button" disabled={!natural.width || scale >= 8} onClick={() => zoom(scale * 1.25)} title="放大" aria-label="放大图片"><Plus size={16} /></button>
            <button className="image-preview__text-button" type="button" disabled={!natural.width} onClick={() => zoom(1)} title="按原始像素显示">100%</button>
            <button className="image-preview__text-button" type="button" disabled={!natural.width} onClick={fit} title="适应窗口">适应</button>
          </div>
          <button ref={closeRef} type="button" onClick={onClose} aria-label="关闭图片预览"><X size={18} /></button>
        </div>
        <div ref={bodyRef} className={`image-preview__body${canPan && natural.width ? ' is-pannable' : ''}${dragging ? ' is-dragging' : ''}`}
          onDoubleClick={fit}
          onPointerDown={(event) => {
            if (event.button !== 0 || !canPan || !natural.width) return
            event.preventDefault()
            event.currentTarget.setPointerCapture(event.pointerId)
            pan.current = { pointerId: event.pointerId, x: event.clientX, y: event.clientY }
            setDragging(true)
          }}
          onPointerMove={(event) => {
            const previous = pan.current
            if (!previous || previous.pointerId !== event.pointerId) return
            event.currentTarget.scrollLeft -= event.clientX - previous.x
            event.currentTarget.scrollTop -= event.clientY - previous.y
            pan.current = { pointerId: event.pointerId, x: event.clientX, y: event.clientY }
          }}
          onPointerUp={(event) => {
            if (pan.current?.pointerId !== event.pointerId) return
            if (event.currentTarget.hasPointerCapture(event.pointerId)) event.currentTarget.releasePointerCapture(event.pointerId)
            stopPan()
          }}
          onPointerCancel={stopPan}
          onLostPointerCapture={stopPan}>
          {image ? <div className="image-preview__canvas" style={{
            width: Math.max(viewport.width, natural.width * scale + PADDING),
            height: Math.max(viewport.height, natural.height * scale + PADDING),
          }}>
            <img src={image} alt={name} draggable={false}
              style={{ width: natural.width * scale || undefined, height: natural.height * scale || undefined, visibility: natural.width ? 'visible' : 'hidden' }}
              onLoad={(event) => {
                setNatural({ width: event.currentTarget.naturalWidth, height: event.currentTarget.naturalHeight })
                setFitMode(true)
                setError(false)
              }}
              onError={() => { setImage(''); setNatural({ width: 0, height: 0 }); setError(true) }} />
          </div> : <span className="image-preview__placeholder">{error ? '图片无法预览' : '正在加载图片…'}</span>}
        </div>
        <div className="image-preview__hint">滚轮缩放 · 放大后拖动查看 · 双击适应窗口</div>
      </section>
    </div>,
    document.body,
  )
}

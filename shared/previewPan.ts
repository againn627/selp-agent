export interface PreviewPanGesture {
  phase: 'start' | 'move' | 'end'
  x: number
  y: number
}

export interface PreviewPanState { outsideX: boolean; outsideY: boolean; scale: number }

// 同一段代码用于隔离网页、HTML iframe 和预览空白处，不依赖模块外的运行时变量。
export function installPreviewPan(send: (gesture: PreviewPanGesture) => void, target: Window | HTMLElement = window,
  panState?: () => PreviewPanState) {
  let drag: { pointerId: number; capture: HTMLElement; cursor: string; priority: string; x: number; y: number;
    scroll: { node: HTMLElement; left: number; top: number }[] } | null = null
  let swallowClick = false
  const stop = (event: Event) => { event.preventDefault(); event.stopImmediatePropagation() }
  const finish = () => {
    if (!drag) return
    const current = drag
    drag = null
    const style = current.capture.style
    if (current.cursor) style.setProperty('cursor', current.cursor, current.priority)
    else style.removeProperty('cursor')
    if (current.capture.hasPointerCapture(current.pointerId)) current.capture.releasePointerCapture(current.pointerId)
    send({ phase: 'end', x: 0, y: 0 })
  }
  const down = (event: PointerEvent) => {
    swallowClick = false
    if (!event.ctrlKey || event.button !== 0) return
    finish()
    const capture = target === window ? document.documentElement : target as HTMLElement
    const style = capture.style
    const scroll: { node: HTMLElement; left: number; top: number }[] = []
    if (panState) {
      for (let node = event.target as HTMLElement | null; node; node = node.parentElement) {
        if (typeof node.scrollLeft === 'number') scroll.push({ node, left: node.scrollLeft, top: node.scrollTop })
      }
      const root = document.scrollingElement as HTMLElement | null
      if (root && !scroll.some(item => item.node === root)) scroll.push({ node: root, left: root.scrollLeft, top: root.scrollTop })
    }
    drag = { pointerId: event.pointerId, capture, cursor: style.getPropertyValue('cursor'), priority: style.getPropertyPriority('cursor'),
      x: event.screenX, y: event.screenY, scroll }
    // 捕获失败不能中断整个手势；全局 move/up 仍负责结束拖动。
    try { capture.setPointerCapture(event.pointerId) } catch { /* 页面可能在按下时替换了节点。 */ }
    style.setProperty('cursor', 'grabbing', 'important')
    swallowClick = true
    stop(event)
    // 屏幕坐标不受页面缩放、原生视图平移影响，避免越拖越快或来回抖动。
    send({ phase: 'start', x: event.screenX, y: event.screenY })
  }
  const move = (event: PointerEvent) => {
    if (!drag || drag.pointerId !== event.pointerId) return
    if (!event.ctrlKey || !(event.buttons & 1)) { finish(); return }
    stop(event)
    if (panState) {
      const mode = panState()
      let x = mode.outsideX ? 0 : (drag.x - event.screenX) / mode.scale
      let y = mode.outsideY ? 0 : (drag.y - event.screenY) / mode.scale
      for (const item of drag.scroll) {
        if (!mode.outsideX) {
          item.node.scrollLeft = Math.max(0, Math.min(item.node.scrollWidth - item.node.clientWidth, item.left + x))
          x -= item.node.scrollLeft - item.left
        }
        if (!mode.outsideY) {
          item.node.scrollTop = Math.max(0, Math.min(item.node.scrollHeight - item.node.clientHeight, item.top + y))
          y -= item.node.scrollTop - item.top
        }
      }
    }
    send({ phase: 'move', x: event.screenX, y: event.screenY })
  }
  const up = (event: PointerEvent) => {
    if (!drag || drag.pointerId !== event.pointerId) return
    stop(event)
    finish()
  }
  const key = (event: KeyboardEvent) => { if (!event.ctrlKey || event.key === 'Control') finish() }
  const lost = (event: PointerEvent) => { if (drag?.pointerId === event.pointerId) finish() }
  const click = (event: MouseEvent) => { if (swallowClick) { swallowClick = false; stop(event) } }
  const listeners: [string, EventListener][] = [
    ['pointerdown', down as EventListener], ['pointermove', move as EventListener], ['pointerup', up as EventListener],
    ['pointercancel', up as EventListener], ['lostpointercapture', lost as EventListener], ['keyup', key as EventListener], ['click', click as EventListener],
  ]
  for (const [name, listener] of listeners) (name === 'pointerdown' || name === 'click' ? target : window).addEventListener(name, listener, true)
  window.addEventListener('blur', finish)
  return () => {
    finish()
    for (const [name, listener] of listeners) (name === 'pointerdown' || name === 'click' ? target : window).removeEventListener(name, listener, true)
    window.removeEventListener('blur', finish)
  }
}

export function previewPanHandler(node: HTMLElement) {
  let origin: { x: number; y: number; left: number; top: number } | null = null
  return (gesture: PreviewPanGesture) => {
    if (gesture.phase === 'end') { origin = null; return }
    if (gesture.phase === 'start') {
      origin = { x: gesture.x, y: gesture.y, left: node.scrollLeft, top: node.scrollTop }
    } else if (origin) {
      node.scrollLeft = Math.max(0, Math.min(node.scrollWidth - node.clientWidth, origin.left + origin.x - gesture.x))
      node.scrollTop = Math.max(0, Math.min(node.scrollHeight - node.clientHeight, origin.top + origin.y - gesture.y))
    }
  }
}

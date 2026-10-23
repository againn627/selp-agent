import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { Copy } from 'lucide-react'
import type { CopyContextMenuData } from '@/types'
import { useUIStore } from '@/stores/uiStore'
import '@/styles/copyContextMenu.css'

export default function CopyContextMenu() {
  const [menu, setMenu] = useState<CopyContextMenuData | null>(null)
  const element = useRef<HTMLDivElement>(null)

  useEffect(() => window.electronAPI?.onCopyContextMenu(data => {
    setMenu(data.text || data.image ? data : null)
  }), [])

  useLayoutEffect(() => {
    const node = element.current
    if (!menu || !node) return
    const previousFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null
    const bounds = node.getBoundingClientRect()
    node.style.left = `${Math.max(4, Math.min(menu.x, window.innerWidth - bounds.width - 4))}px`
    node.style.top = `${Math.max(4, Math.min(menu.y, window.innerHeight - bounds.height - 4))}px`
    node.querySelector<HTMLButtonElement>('button')?.focus({ preventScroll: true })
    return () => { if (node.contains(document.activeElement)) previousFocus?.focus({ preventScroll: true }) }
  }, [menu])

  useEffect(() => {
    if (!menu) return
    const close = () => setMenu(null)
    const outside = (event: PointerEvent) => {
      if (!element.current?.contains(event.target as Node)) close()
    }
    document.addEventListener('pointerdown', outside, true)
    document.addEventListener('scroll', close, true)
    window.addEventListener('blur', close)
    window.addEventListener('resize', close)
    return () => {
      document.removeEventListener('pointerdown', outside, true)
      document.removeEventListener('scroll', close, true)
      window.removeEventListener('blur', close)
      window.removeEventListener('resize', close)
    }
  }, [menu])

  if (!menu) return null
  const copy = (kind: 'text' | 'image') => {
    void window.electronAPI?.copyContext(menu.id, kind)
      .catch(() => useUIStore.getState().showNotice('复制失败，请重新右键选择', 'error'))
    setMenu(null)
  }
  return createPortal(<div ref={element} className="copy-context-menu" role="menu" aria-label="复制菜单"
    style={{ left: menu.x, top: menu.y }}
    onContextMenu={event => { event.preventDefault(); event.stopPropagation() }}
    onMouseDown={event => event.preventDefault()}
    onKeyDown={event => {
      if (event.key === 'Escape' || event.key === 'Tab') { event.preventDefault(); setMenu(null) }
      if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
        event.preventDefault()
        const buttons = Array.from(element.current?.querySelectorAll('button') || [])
        const index = buttons.indexOf(document.activeElement as HTMLButtonElement)
        buttons[(index + (event.key === 'ArrowDown' ? 1 : -1) + buttons.length) % buttons.length]?.focus()
      }
    }}>
    {menu.text && <button type="button" role="menuitem" onClick={() => copy('text')}><Copy size={13} /><span>复制</span></button>}
    {menu.image && <button type="button" role="menuitem" onClick={() => copy('image')}><Copy size={13} /><span>复制图片</span></button>}
  </div>, document.body)
}

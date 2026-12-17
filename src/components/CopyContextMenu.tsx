import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { MessageSquarePlus } from 'lucide-react'
import type { CopyContextMenuData } from '@/types'
import { useUIStore } from '@/stores/uiStore'
import { useAnnotationStore } from '@/stores/annotationStore'
import { captureActiveSelection } from '@/utils/annotationDom'
import '@/styles/copyContextMenu.css'

export default function CopyContextMenu() {
  const [menu, setMenu] = useState<CopyContextMenuData | null>(null)
  const element = useRef<HTMLDivElement>(null)

  useEffect(() => window.electronAPI?.onCopyContextMenu(data => {
    // 只处理文字选区；图片不弹这个菜单。
    setMenu(data.text ? data : null)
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

  const addNote = () => {
    // 优先用当前 DOM 选区算锚点（含来源容器信息）；右键时选区仍在。
    const capture = captureActiveSelection()
    setMenu(null)
    if (!capture) {
      useUIStore.getState().showNotice('请在文字内容上选中后再添加备注', 'info')
      return
    }
    void useAnnotationStore.getState().quoteSelection(capture)
  }

  return createPortal(<div ref={element} className="copy-context-menu" role="menu" aria-label="备注菜单"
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
    <button type="button" role="menuitem" onClick={addNote}><MessageSquarePlus size={13} /><span>引用到输入框</span></button>
  </div>, document.body)
}

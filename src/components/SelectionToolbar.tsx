import { useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { Quote } from 'lucide-react'
import { useAnnotationStore } from '@/stores/annotationStore'
import { useUIStore } from '@/stores/uiStore'
import { captureActiveSelection, type SelectionCapture } from '@/utils/annotationDom'
import '@/styles/selectionToolbar.css'

/** 选中正文后就近浮出的"引用"按钮，点击把选中文字作为引用块送进输入框。 */
export default function SelectionToolbar() {
  const [capture, setCapture] = useState<{ x: number; y: number; data: SelectionCapture } | null>(null)
  const barRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    const onSelection = () => {
      const selection = window.getSelection()
      if (!selection || selection.isCollapsed || !selection.rangeCount || !selection.toString().trim()) {
        setCapture(null)
        return
      }
      // 右键菜单弹出时交给 CopyContextMenu，避免两个浮层重叠。
      if (document.querySelector('.copy-context-menu')) return
      const data = captureActiveSelection()
      if (!data) { setCapture(null); return }
      const rect = selection.getRangeAt(0).getBoundingClientRect()
      setCapture({
        x: Math.max(4, rect.left + rect.width / 2),
        y: Math.max(4, rect.top - 8),
        data,
      })
    }
    const onKey = (event: KeyboardEvent) => {
      if (event.shiftKey || event.key.startsWith('Arrow')) onSelection()
    }
    const onPointerDown = (event: PointerEvent) => {
      if (barRef.current?.contains(event.target as Node)) return
      setCapture(null)
    }
    const onContextMenu = () => setCapture(null)
    document.addEventListener('mouseup', onSelection)
    document.addEventListener('keyup', onKey)
    document.addEventListener('pointerdown', onPointerDown, true)
    document.addEventListener('contextmenu', onContextMenu)
    return () => {
      document.removeEventListener('mouseup', onSelection)
      document.removeEventListener('keyup', onKey)
      document.removeEventListener('pointerdown', onPointerDown, true)
      document.removeEventListener('contextmenu', onContextMenu)
    }
  }, [])

  if (!capture) return null

  const quote = () => {
    const data = capture.data
    setCapture(null)
    window.getSelection()?.removeAllRanges()
    useAnnotationStore.getState().quoteSelection(data)
  }

  return createPortal(
    <div
      ref={barRef}
      className="selection-toolbar"
      style={{ left: capture.x, top: capture.y }}
      onMouseDown={(event) => event.preventDefault()}
    >
      <button type="button" onClick={quote} title="引用到输入框">
        <Quote size={13} />
        <span>引用</span>
      </button>
    </div>,
    document.body,
  )
}

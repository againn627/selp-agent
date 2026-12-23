import { useCallback, useId, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import type { QuoteSource } from '@/types'
import { quoteLabel } from '@/utils/messageQuotes'
import '@/styles/richComposer.css'

type Tip = { quote: QuoteSource; anchor: DOMRect }

/** 输入框和消息气泡共用同一张预览卡，挂到 body 避免被滚动区裁掉。 */
export function useQuotePreview() {
  const [tip, setTip] = useState<Tip | null>(null)
  const ref = useRef<HTMLDivElement>(null)
  const id = useId()
  const hidePreview = useCallback(() => setTip(null), [])
  const showPreview = (node: HTMLElement, quote: QuoteSource) => {
    setTip({ quote, anchor: node.getBoundingClientRect() })
  }

  useLayoutEffect(() => {
    const card = ref.current
    if (!tip || !card) return
    const { anchor } = tip
    const { width, height } = card.getBoundingClientRect()
    const gap = 10
    const above = anchor.top - height - gap
    const top = above >= gap ? above : anchor.bottom + gap
    card.style.left = `${Math.max(gap, Math.min(anchor.left, window.innerWidth - width - gap))}px`
    card.style.top = `${Math.max(gap, Math.min(top, window.innerHeight - height - gap))}px`

    const onKey = (event: KeyboardEvent) => { if (event.key === 'Escape') hidePreview() }
    window.addEventListener('scroll', hidePreview, true)
    window.addEventListener('resize', hidePreview)
    window.addEventListener('blur', hidePreview)
    window.addEventListener('keydown', onKey)
    return () => {
      window.removeEventListener('scroll', hidePreview, true)
      window.removeEventListener('resize', hidePreview)
      window.removeEventListener('blur', hidePreview)
      window.removeEventListener('keydown', onKey)
    }
  }, [tip, hidePreview])

  const preview = tip && createPortal(
    <div ref={ref} id={id} role="tooltip" className="rich-quote-tip">
      <div className="rich-quote-tip__head">{quoteLabel(tip.quote)}</div>
      <div className="rich-quote-tip__body">{tip.quote.selected_text}</div>
    </div>,
    document.body,
  )
  return { showPreview, hidePreview, preview, previewId: tip ? id : undefined }
}

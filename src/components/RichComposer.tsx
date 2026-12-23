import { forwardRef, useCallback, useImperativeHandle, useRef } from 'react'
import { useQuotePreview } from './QuotePreview'
import type { QuoteSource } from '@/types'
import { composeMessage, type ComposerMessage, type MessagePart } from '@/utils/messageQuotes'

export interface RichComposerHandle {
  /** 在当前光标处插入一个内联引用块，光标停在其后。 */
  insertQuote: (quote: QuoteSource) => void
  getMessage: (trim?: boolean) => ComposerMessage
  restore: (parts: MessagePart[]) => void
  clear: () => void
  focus: () => void
  /** 在当前光标处插入纯文本（语音转写用）。 */
  insertText: (text: string) => void
  isEmpty: () => boolean
}

interface Props {
  placeholder: string
  disabled?: boolean
  onChange?: () => void
  onKeyDown?: (event: React.KeyboardEvent<HTMLDivElement>) => void
  onPaste?: (event: React.ClipboardEvent<HTMLDivElement>) => void
  /** 点引用块：跳到原文定位并选中。 */
  onQuoteClick?: (quote: QuoteSource) => void
  className?: string
}

function readQuote(node: HTMLElement): QuoteSource | null {
  try {
    const quote = JSON.parse(node.dataset.quote || '{}')
    return quote.id && quote.selected_text ? quote : null
  } catch { return null }
}

/** Chromium 在末尾空行插入占位 br，连续引用应当插在占位符之前。 */
function endRange(el: HTMLElement) {
  const range = document.createRange()
  let tail = el
  while (tail.lastElementChild && tail.lastChild === tail.lastElementChild && /^(DIV|P)$/.test(tail.lastElementChild.tagName)) {
    tail = tail.lastElementChild as HTMLElement
  }
  range.selectNodeContents(tail)
  range.collapse(false)
  if (tail.lastChild?.nodeName === 'BR') range.setStartBefore(tail.lastChild)
  range.collapse(true)
  return range
}

function readParts(el: ParentNode): MessagePart[] {
  const parts: MessagePart[] = []
  const walk = (node: Node) => {
    if (node.nodeType === Node.TEXT_NODE) {
      const text = node.textContent?.replace(/\u200b/g, '')
      if (text) parts.push(text)
      return
    }
    if (node.nodeType !== Node.ELEMENT_NODE) return
    const element = node as HTMLElement
    if (element.classList.contains('rich-quote')) {
      const quote = readQuote(element)
      if (quote) parts.push(quote)
    } else if (element.tagName === 'BR') {
      if (element.nextSibling) parts.push('\n')
    } else {
      const block = element.tagName === 'DIV' || element.tagName === 'P'
      if (block && element.previousSibling) parts.push('\n')
      element.childNodes.forEach(walk)
      if (block && element.nextSibling && !/^(DIV|P)$/.test(element.nextSibling.nodeName)) parts.push('\n')
    }
  }
  el.childNodes.forEach(walk)
  return parts
}

/** 用 lucide 的 X 图形画删除图标（与附件移除按钮一致）。 */
function makeXIcon(): SVGSVGElement {
  const ns = 'http://www.w3.org/2000/svg'
  const svg = document.createElementNS(ns, 'svg')
  svg.setAttribute('viewBox', '0 0 24 24')
  svg.setAttribute('width', '12')
  svg.setAttribute('height', '12')
  svg.setAttribute('fill', 'none')
  svg.setAttribute('stroke', 'currentColor')
  svg.setAttribute('stroke-width', '2')
  svg.setAttribute('stroke-linecap', 'round')
  svg.setAttribute('stroke-linejoin', 'round')
  for (const d of ['M18 6 6 18', 'm6 6 12 12']) {
    const path = document.createElementNS(ns, 'path')
    path.setAttribute('d', d)
    svg.appendChild(path)
  }
  return svg
}

const RichComposer = forwardRef<RichComposerHandle, Props>(function RichComposer(
  { placeholder, disabled, onChange, onKeyDown, onPaste, onQuoteClick, className },
  ref,
) {
  const editorRef = useRef<HTMLDivElement>(null)
  const { preview, showPreview, hidePreview } = useQuotePreview()

  const notify = useCallback(() => onChange?.(), [onChange])

  const makeQuoteNode = useCallback((quote: QuoteSource): HTMLElement => {
    const span = document.createElement('span')
    span.className = 'rich-quote'
    span.contentEditable = 'false'
    span.dataset.quoteId = quote.id
    span.dataset.quote = JSON.stringify(quote)
    const text = document.createElement('span')
    text.className = 'rich-quote__text'
    text.textContent = quote.selected_text
    const del = document.createElement('button')
    del.type = 'button'
    del.className = 'rich-quote__del'
    del.title = '移除引用'
    del.contentEditable = 'false'
    del.appendChild(makeXIcon())
    span.append(text, del)
    return span
  }, [])

  const insertQuote = useCallback((quote: QuoteSource) => {
    const el = editorRef.current
    if (!el) return
    const node = makeQuoteNode(quote)
    const selection = window.getSelection()
    const range = selection?.rangeCount && el.contains(selection.anchorNode)
      ? selection.getRangeAt(0).cloneRange() : endRange(el)
    range.collapse(true)
    range.insertNode(node)
    if (node.nextSibling?.nodeName === 'BR' && !node.nextSibling.nextSibling) node.nextSibling.remove()
    notify()
    el.focus()
    const after = document.createRange()
    after.setStartAfter(node)
    after.collapse(true)
    selection?.removeAllRanges()
    selection?.addRange(after)
  }, [makeQuoteNode, notify])

  const getMessage = useCallback((trim = false) =>
    composeMessage(editorRef.current ? readParts(editorRef.current) : [], trim), [])

  const restore = useCallback((parts: MessagePart[]) => {
    const el = editorRef.current
    if (!el) return
    el.replaceChildren(...parts.map(part => typeof part === 'string' ? document.createTextNode(part) : makeQuoteNode(part)))
    hidePreview()
  }, [makeQuoteNode, hidePreview])

  const clear = useCallback(() => {
    const el = editorRef.current
    el?.replaceChildren()
    hidePreview()
  }, [hidePreview])

  const focus = useCallback(() => editorRef.current?.focus(), [])

  const insertText = useCallback((text: string) => {
    const el = editorRef.current
    if (!el) return
    const selection = window.getSelection()
    const range = selection?.rangeCount && el.contains(selection.anchorNode)
      ? selection.getRangeAt(0) : endRange(el)
    range.deleteContents()
    const node = document.createTextNode(text)
    range.insertNode(node)
    range.setStartAfter(node)
    range.collapse(true)
    selection?.removeAllRanges()
    selection?.addRange(range)
    el.normalize()
    notify()
    el.focus()
  }, [notify])

  const isEmpty = useCallback(() => {
    const el = editorRef.current
    if (!el) return true
    return !el.querySelector('.rich-quote') && !(el.textContent || '').replace(/\u200b/g, '').trim()
  }, [])

  useImperativeHandle(ref, () => ({
    insertQuote, getMessage, restore, clear, focus, insertText, isEmpty,
  }), [insertQuote, getMessage, restore, clear, focus, insertText, isEmpty])

  const removeQuoteNode = useCallback((node: HTMLElement, caretRange?: Range) => {
    const el = editorRef.current
    node.remove()
    hidePreview()
    el?.normalize()
    if (caretRange) {
      const sel = window.getSelection()
      sel?.removeAllRanges()
      sel?.addRange(caretRange)
    }
    notify()
  }, [notify, hidePreview])

  const handleClick = (event: React.MouseEvent<HTMLDivElement>) => {
    const target = event.target as HTMLElement
    const del = target.closest('.rich-quote__del')
    if (del) {
      event.preventDefault()
      const node = del.closest<HTMLElement>('.rich-quote')
      if (node) removeQuoteNode(node)
      return
    }
    const node = target.closest<HTMLElement>('.rich-quote')
    const quote = node && readQuote(node)
    if (quote) { hidePreview(); onQuoteClick?.(quote) }
  }

  // 光标紧邻引用块时 Backspace/Delete 手动删除（浏览器默认不会删 contentEditable=false 的元素）。
  const handleKeyDown = (event: React.KeyboardEvent<HTMLDivElement>) => {
    if (event.key === 'Backspace' || event.key === 'Delete') {
      const el = editorRef.current
      const sel = window.getSelection()
      if (el && sel && sel.rangeCount) {
        const range = sel.getRangeAt(0)
        if (range.collapsed) {
          const anchor = range.startContainer
          let quoteNode: HTMLElement | null = null
          if (event.key === 'Backspace') {
            if (anchor.nodeType === Node.TEXT_NODE && range.startOffset === 0) {
              const p = anchor.previousSibling
              if (p && (p as Element).classList?.contains('rich-quote')) quoteNode = p as HTMLElement
            } else if (anchor.nodeType === Node.ELEMENT_NODE && range.startOffset > 0) {
              const p = anchor.childNodes[range.startOffset - 1]
              if (p && (p as Element).classList?.contains('rich-quote')) quoteNode = p as HTMLElement
            }
          } else {
            if (anchor.nodeType === Node.TEXT_NODE && range.startOffset === (anchor.textContent || '').length) {
              const n = anchor.nextSibling
              if (n && (n as Element).classList?.contains('rich-quote')) quoteNode = n as HTMLElement
            } else if (anchor.nodeType === Node.ELEMENT_NODE && range.startOffset < anchor.childNodes.length) {
              const n = anchor.childNodes[range.startOffset]
              if (n && (n as Element).classList?.contains('rich-quote')) quoteNode = n as HTMLElement
            }
          }
          if (quoteNode) {
            event.preventDefault()
            const caret = document.createRange()
            caret.setStartBefore(quoteNode)
            caret.collapse(true)
            removeQuoteNode(quoteNode, caret)
            return
          }
        }
      }
    }
    onKeyDown?.(event)
  }

  // 事件委托：hover 引用块显示自绘提示卡。
  const handleMouseOver = (event: React.MouseEvent<HTMLDivElement>) => {
    const target = event.target as HTMLElement
    if ((target as Element).closest?.('.rich-quote__del')) { hidePreview(); return }
    const node = target.closest<HTMLElement>('.rich-quote[data-quote-id]')
    if (!node) return
    const quote = readQuote(node)
    if (!quote?.id) return
    showPreview(node, quote)
  }
  const handleMouseOut = (event: React.MouseEvent<HTMLDivElement>) => {
    const related = event.relatedTarget as Element | null
    if (related?.closest?.('.rich-quote[data-quote-id]')) return
    hidePreview()
  }

  return (
    <>
      <div
        ref={editorRef}
        className={`rich-composer ${className || ''} ${disabled ? 'rich-composer--disabled' : ''}`}
        contentEditable={!disabled}
        role="textbox"
        aria-multiline="true"
        data-placeholder={placeholder}
        suppressContentEditableWarning
        onClick={handleClick}
        onMouseOver={handleMouseOver}
        onMouseOut={handleMouseOut}
        onInput={() => { hidePreview(); notify() }}
        onKeyDown={handleKeyDown}
        onPaste={onPaste}
      />
      {preview}
    </>
  )
})

export default RichComposer

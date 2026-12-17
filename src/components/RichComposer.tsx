import { forwardRef, useCallback, useEffect, useImperativeHandle, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import type { DraftQuote } from '@/stores/composerDraftStore'
import '@/styles/richComposer.css'

export interface RichComposerHandle {
  /** 在当前光标处插入一个内联引用块，光标停在其后。 */
  insertQuote: (quote: DraftQuote) => void
  /** 序列化成发送用的纯文本：引用块带来源标注，与普通文字保持顺序。 */
  getText: () => string
  getHtml: () => string
  getQuotes: () => DraftQuote[]
  restore: (html: string) => void
  clear: () => void
  focus: () => void
  setPlainText: (text: string) => void
  /** 在当前光标处插入纯文本（语音转写用）。 */
  insertText: (text: string) => void
  /** 高亮并滚动到指定引用块。 */
  highlightQuote: (id: string) => void
  /** 移除后端已不存在的孤儿引用块（草稿残留），返回是否有移除。 */
  pruneOrphans: (validIds: Set<string>) => boolean
  isEmpty: () => boolean
}

interface Props {
  placeholder: string
  disabled?: boolean
  onChange?: () => void
  onKeyDown?: (event: React.KeyboardEvent<HTMLDivElement>) => void
  onPaste?: (event: React.ClipboardEvent<HTMLDivElement>) => void
  /** 点引用块：跳到原文定位并选中。 */
  onQuoteClick?: (id: string) => void
  /** 删除引用块：同步删除后端备注与正文角标。 */
  onQuoteRemove?: (id: string) => void
  /** 全局统一编号（与正文角标一致）：annotation id → 序号；缺省时按 DOM 顺序编号。 */
  annotationNumbers?: Map<string, number>
  className?: string
}

function quoteLabel(quote: DraftQuote): string {
  if (quote.target_path) {
    const name = quote.target_path.split(/[\\/]/).pop() || quote.target_path
    return `文件 ${name}`
  }
  return '会话消息'
}

/** 引用块在发送文本里的展开格式（带来源标注）。超长引用截断，避免正文过长。 */
const QUOTE_SEND_LIMIT = 500
function quoteToText(quote: DraftQuote, index: number): string {
  const raw = quote.selected_text || ''
  const body = raw.length > QUOTE_SEND_LIMIT
    ? `${raw.slice(0, QUOTE_SEND_LIMIT)}…（引用过长已截断）`
    : raw
  return `【引用 ${index}｜${quoteLabel(quote)}】\n> ${body}`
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

type Tip = { quote: DraftQuote; index: number; x: number; y: number }

const RichComposer = forwardRef<RichComposerHandle, Props>(function RichComposer(
  { placeholder, disabled, onChange, onKeyDown, onPaste, onQuoteClick, onQuoteRemove, annotationNumbers, className },
  ref,
) {
  const editorRef = useRef<HTMLDivElement>(null)
  // 编辑器里当前存在的引用块 id；onInput 时据此检测被用户删掉的引用块。
  const knownQuoteIds = useRef<Set<string>>(new Set())
  const [tip, setTip] = useState<Tip | null>(null)

  const notify = useCallback(() => onChange?.(), [onChange])

  const ensureTrailingBreak = useCallback(() => {
    const el = editorRef.current
    if (!el) return null
    let last = el.lastChild
    if (!last || last.nodeType !== Node.TEXT_NODE) {
      last = document.createTextNode(' ')
      el.appendChild(last)
    }
    return el
  }, [])

  /** 删掉 contenteditable 在引用块前自动补的占位 <br>（否则表现为空一行）。仅当存在引用块时清理，避免误删用户有意的首行空行。 */
  const cleanupLeadingBreak = useCallback(() => {
    const el = editorRef.current
    if (!el || !el.querySelector('.rich-quote')) return
    while (el.firstChild && el.firstChild.nodeName === 'BR') el.firstChild.remove()
  }, [])

  const makeQuoteNode = useCallback((quote: DraftQuote, index: number): HTMLElement => {
    const span = document.createElement('span')
    span.className = 'rich-quote'
    span.contentEditable = 'false'
    span.dataset.quoteId = quote.id
    span.dataset.quote = JSON.stringify(quote)
    span.dataset.index = String(index)

    const badge = document.createElement('span')
    badge.className = 'rich-quote__no'
    badge.textContent = String(index)
    const text = document.createElement('span')
    text.className = 'rich-quote__text'
    text.textContent = quote.selected_text
    const del = document.createElement('button')
    del.type = 'button'
    del.className = 'rich-quote__del'
    del.title = '移除引用'
    del.contentEditable = 'false'
    del.appendChild(makeXIcon())
    span.append(badge, text, del)
    return span
  }, [])

  /** 与正文角标一致的编号：按 message_id/target_path、创建时间、锚点排序后的位次。 */
  const numberMap = useCallback((): Map<string, number> => {
    const el = editorRef.current
    const map = new Map<string, number>()
    if (!el) return map
    // 优先用全局编号（与正文角标一致），保证同一引用两处序号相同。
    if (annotationNumbers) return new Map(annotationNumbers)
    const nodes = Array.from(el.querySelectorAll<HTMLElement>('.rich-quote'))
    const items = nodes.map((node) => {
      try { return JSON.parse(node.dataset.quote || '{}') as DraftQuote }
      catch { return null }
    }).filter((q): q is DraftQuote => Boolean(q?.id))
    items.sort((a, b) =>
      ((a.message_id || a.target_path || '').localeCompare(b.message_id || b.target_path || ''))
      || ((a.created_at ?? 0) - (b.created_at ?? 0))
      || (a.anchor_start - b.anchor_start)
    )
    items.forEach((item, index) => map.set(item.id, index + 1))
    return map
  }, [annotationNumbers])

  /** 重新编号所有引用块，保持显示与正文角标序号一致。 */
  const renumber = useCallback(() => {
    const el = editorRef.current
    if (!el) return
    const nums = numberMap()
    el.querySelectorAll<HTMLElement>('.rich-quote').forEach((node) => {
      const no = nums.get(node.dataset.quoteId || '') || 1
      node.dataset.index = String(no)
      const badge = node.querySelector('.rich-quote__no')
      if (badge) badge.textContent = String(no)
    })
  }, [numberMap])

  const insertQuote = useCallback((quote: DraftQuote) => {
    const el = editorRef.current
    if (!el) return
    const count = el.querySelectorAll('.rich-quote').length
    const node = makeQuoteNode(quote, count + 1)
    const selection = window.getSelection()
    // 光标在编辑器内时插到光标处；选中正文文本时焦点不在编辑器，追加到末尾。
    let range: Range | null = null
    if (selection && selection.rangeCount && el.contains(selection.anchorNode)) {
      range = selection.getRangeAt(0).cloneRange()
      range.collapse(true)
    }
    if (range) {
      try {
        range.insertNode(node)
      } catch {
        range = null
      }
    }
    if (!range) el.appendChild(node)
    cleanupLeadingBreak()
    knownQuoteIds.current.add(quote.id)
    renumber()
    notify()
    // focus 后把光标放到引用块之后；不要在块后留任何文本节点（零宽/普通空格都会撑出空行）。
    el.focus()
    const after = document.createRange()
    after.setStartAfter(node)
    after.collapse(true)
    selection?.removeAllRanges()
    selection?.addRange(after)
    // 排查日志：插入后的真实 DOM 结构 + 光标落点。
    console.log('[RichComposer] insertQuote', JSON.stringify({
      html: el.innerHTML,
      children: Array.from(el.childNodes).map((n) => n.nodeType === Node.TEXT_NODE
        ? `TEXT(${JSON.stringify(n.textContent)})` : `<${(n as Element).tagName}.${(n as Element).className}>`),
      caret: selection?.anchorNode?.nodeType === Node.TEXT_NODE
        ? `TEXT(${JSON.stringify(selection.anchorNode.textContent)})@${selection.anchorOffset}`
        : (selection?.anchorNode as Element | null)?.tagName || 'none',
      caretInEditor: el.contains(selection?.anchorNode || null),
    }))
  }, [makeQuoteNode, notify, renumber, cleanupLeadingBreak])

  const getQuotes = useCallback((): DraftQuote[] => {
    const el = editorRef.current
    if (!el) return []
    return Array.from(el.querySelectorAll<HTMLElement>('.rich-quote')).map((node) => {
      try { return JSON.parse(node.dataset.quote || '{}') as DraftQuote }
      catch { return null }
    }).filter((item): item is DraftQuote => Boolean(item && item.id))
  }, [])

  const getText = useCallback((): string => {
    const el = editorRef.current
    if (!el) return ''
    const quotes = getQuotes()
    const nums = numberMap()
    let out = ''
    const walk = (node: Node) => {
      if (node.nodeType === Node.TEXT_NODE) {
        out += node.textContent || ''
        return
      }
      if (node.nodeType !== Node.ELEMENT_NODE) return
      const element = node as HTMLElement
      if (element.classList.contains('rich-quote')) {
        const id = element.dataset.quoteId || ''
        const quote = quotes.find((q) => q.id === id)
        const no = nums.get(id) || 1
        out += quote ? quoteToText(quote, no) : ''
        return
      }
      if (element.tagName === 'BR') { out += '\n'; return }
      if (element.tagName === 'DIV' || element.tagName === 'P') {
        if (out && !out.endsWith('\n')) out += '\n'
      }
      element.childNodes.forEach(walk)
      if (element.tagName === 'DIV' || element.tagName === 'P') {
        if (!out.endsWith('\n')) out += '\n'
      }
    }
    el.childNodes.forEach(walk)
    const result = out.replace(/\u200b/g, '').trim()
    console.log('[RichComposer.getText]', JSON.stringify({ rawHtml: el.innerHTML, result }))
    return result
  }, [getQuotes, numberMap])

  const getHtml = useCallback((): string => editorRef.current?.innerHTML || '', [])

  const restore = useCallback((html: string) => {
    const el = editorRef.current
    if (!el) return
    console.log('[RichComposer.restore]', JSON.stringify({ incoming: html }))
    el.innerHTML = (html || '').replace(/[\u200b]/g, '')
    // 清掉引用块后紧邻的纯空白文本节点（旧草稿残留的空格会撑出空行）。
    el.querySelectorAll('.rich-quote').forEach((q) => {
      let next = q.nextSibling
      while (next && next.nodeType === Node.TEXT_NODE && !(next.textContent || '').trim()) {
        const target = next
        next = next.nextSibling
        target.remove()
      }
    })
    cleanupLeadingBreak()
    // 记录草稿里已存在的引用，供 onInput 消失检测使用。
    el.querySelectorAll<HTMLElement>('.rich-quote[data-quote-id]').forEach((n) => {
      if (n.dataset.quoteId) knownQuoteIds.current.add(n.dataset.quoteId)
    })
    renumber()
    notify()
  }, [notify, renumber, cleanupLeadingBreak])

  const clear = useCallback(() => {
    const el = editorRef.current
    if (el) el.innerHTML = ''
    knownQuoteIds.current.clear()
    setTip(null)
    notify()
  }, [notify])

  const focus = useCallback(() => editorRef.current?.focus(), [])

  const setPlainText = useCallback((text: string) => {
    const el = editorRef.current
    if (!el) return
    el.textContent = text
    setTip(null)
    notify()
  }, [notify])

  const insertText = useCallback((text: string) => {
    const el = ensureTrailingBreak()
    if (!el) return
    const selection = window.getSelection()
    let range: Range | null = null
    if (selection && selection.rangeCount && el.contains(selection.anchorNode)) {
      range = selection.getRangeAt(0)
    }
    if (!range) {
      range = document.createRange()
      range.selectNodeContents(el)
      range.collapse(false)
    }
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
  }, [ensureTrailingBreak, notify])

  const highlightQuote = useCallback((id: string) => {
    const el = editorRef.current
    if (!el) return
    const node = el.querySelector<HTMLElement>(`.rich-quote[data-quote-id="${CSS.escape(id)}"]`)
    if (!node) return
    node.classList.remove('rich-quote--flash')
    void node.offsetWidth
    node.classList.add('rich-quote--flash')
    node.scrollIntoView({ block: 'nearest', behavior: 'smooth' })
    window.setTimeout(() => node.classList.remove('rich-quote--flash'), 1600)
  }, [])

  const pruneOrphans = useCallback((validIds: Set<string>): boolean => {
    const el = editorRef.current
    if (!el) return false
    let removed = false
    el.querySelectorAll<HTMLElement>('.rich-quote[data-quote-id]').forEach((node) => {
      const id = node.dataset.quoteId
      if (id && !validIds.has(id)) {
        knownQuoteIds.current.delete(id)
        node.remove()
        removed = true
      }
    })
    if (removed) {
      cleanupLeadingBreak()
      renumber()
      notify()
    }
    return removed
  }, [cleanupLeadingBreak, renumber, notify])

  const isEmpty = useCallback(() => {
    const el = editorRef.current
    if (!el) return true
    return !el.querySelector('.rich-quote') && !(el.textContent || '').replace(/\u200b/g, '').trim()
  }, [])

  useImperativeHandle(ref, () => ({
    insertQuote, getText, getHtml, getQuotes, restore, clear, focus, setPlainText, insertText, highlightQuote, pruneOrphans, isEmpty,
  }), [insertQuote, getText, getHtml, getQuotes, restore, clear, focus, setPlainText, insertText, highlightQuote, pruneOrphans, isEmpty])

  const removeQuoteNode = useCallback((id: string, caretRange?: Range) => {
    const el = editorRef.current
    const node = el?.querySelector<HTMLElement>(`.rich-quote[data-quote-id="${CSS.escape(id)}"]`)
    node?.remove()
    knownQuoteIds.current.delete(id)
    setTip(null)
    renumber()
    el?.normalize()
    if (caretRange) {
      const sel = window.getSelection()
      sel?.removeAllRanges()
      sel?.addRange(caretRange)
    }
    notify()
  }, [notify, renumber])

  const handleClick = (event: React.MouseEvent<HTMLDivElement>) => {
    const target = event.target as HTMLElement
    const del = target.closest('.rich-quote__del')
    if (del) {
      event.preventDefault()
      const node = del.closest<HTMLElement>('.rich-quote')
      if (node?.dataset.quoteId) {
        const id = node.dataset.quoteId
        removeQuoteNode(id)
        onQuoteRemove?.(id)
      }
      return
    }
    const quoteNode = target.closest<HTMLElement>('.rich-quote[data-quote-id]')
    if (quoteNode?.dataset.quoteId) onQuoteClick?.(quoteNode.dataset.quoteId)
  }

  // 用户用 Backspace/Delete 或框选删掉引用块后，DOM 里引用块消失 → 同步清掉后端备注与正文角标。
  const handleInput = useCallback(() => {
    const el = editorRef.current
    if (el) {
      console.log('[RichComposer] onInput', JSON.stringify({
        html: el.innerHTML.slice(0, 300),
        known: Array.from(knownQuoteIds.current),
        present: Array.from(el.querySelectorAll<HTMLElement>('.rich-quote[data-quote-id]')).map((n) => n.dataset.quoteId),
      }))
      const gone: string[] = []
      knownQuoteIds.current.forEach((id) => {
        if (!el.querySelector(`.rich-quote[data-quote-id="${CSS.escape(id)}"]`)) gone.push(id)
      })
      if (gone.length) {
        console.log('[RichComposer] quotes removed by user input', gone)
        gone.forEach((id) => { knownQuoteIds.current.delete(id); onQuoteRemove?.(id) })
      }
      cleanupLeadingBreak()
    }
    renumber()
    notify()
  }, [notify, renumber, onQuoteRemove, cleanupLeadingBreak])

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
            } else if (anchor === el && range.startOffset > 0) {
              const p = el.childNodes[range.startOffset - 1]
              if (p && (p as Element).classList?.contains('rich-quote')) quoteNode = p as HTMLElement
            }
          } else {
            if (anchor.nodeType === Node.TEXT_NODE && range.startOffset === (anchor.textContent || '').length) {
              const n = anchor.nextSibling
              if (n && (n as Element).classList?.contains('rich-quote')) quoteNode = n as HTMLElement
            } else if (anchor === el && range.startOffset < el.childNodes.length) {
              const n = el.childNodes[range.startOffset]
              if (n && (n as Element).classList?.contains('rich-quote')) quoteNode = n as HTMLElement
            }
          }
          if (quoteNode) {
            event.preventDefault()
            const id = quoteNode.dataset.quoteId
            const idx = Array.from(el.childNodes).indexOf(quoteNode)
            const caret = document.createRange()
            const sibling = event.key === 'Backspace' ? quoteNode.previousSibling : quoteNode.nextSibling
            if (sibling && sibling.nodeType === Node.TEXT_NODE) {
              caret.setStart(sibling, event.key === 'Backspace' ? (sibling.textContent || '').length : 0)
            } else if (sibling && sibling.nodeType === Node.ELEMENT_NODE) {
              if (event.key === 'Backspace') caret.setStartAfter(sibling)
              else caret.setStartBefore(sibling)
            } else {
              caret.setStart(el, Math.max(0, idx))
            }
            caret.collapse(true)
            removeQuoteNode(id || '', caret)
            if (id) onQuoteRemove?.(id)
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
    if ((target as Element).closest?.('.rich-quote__del')) { setTip(null); return }
    const node = target.closest<HTMLElement>('.rich-quote[data-quote-id]')
    if (!node) return
    let quote: DraftQuote | null = null
    try { quote = JSON.parse(node.dataset.quote || '{}') as DraftQuote } catch { /* ignore */ }
    if (!quote?.id) return
    const rect = node.getBoundingClientRect()
    // 弹窗朝上弹（输入区在页面底部，朝下会被截断），并夹在视口内。
    const x = Math.max(12, Math.min(rect.left, window.innerWidth - 360))
    setTip({ quote, index: Number(node.dataset.index) || 1, x, y: rect.top })
  }
  const handleMouseOut = (event: React.MouseEvent<HTMLDivElement>) => {
    const related = event.relatedTarget as Element | null
    if (related?.closest?.('.rich-quote[data-quote-id]')) return
    setTip(null)
  }

  // 输入框滚动/窗口变化时隐藏提示，避免错位。
  useEffect(() => {
    if (!tip) return
    const hide = () => setTip(null)
    window.addEventListener('scroll', hide, true)
    return () => window.removeEventListener('scroll', hide, true)
  }, [tip])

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
        onInput={handleInput}
        onKeyDown={handleKeyDown}
        onPaste={onPaste}
      />
      {tip && createPortal(
        <div className="rich-quote-tip" style={{ left: tip.x, top: tip.y }}>
          <div className="rich-quote-tip__head">
            <span className="rich-quote-tip__no">{tip.index}</span>
            <span>{quoteLabel(tip.quote)}</span>
          </div>
          <div className="rich-quote-tip__body">{tip.quote.selected_text}</div>
        </div>,
        document.body,
      )}
    </>
  )
})

export default RichComposer

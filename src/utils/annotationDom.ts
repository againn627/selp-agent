import type { QuoteSource } from '@/types'
import { workspaceTarget } from '../../shared/fileTargets'
import { useUIStore } from '@/stores/uiStore'

export type SelectionCapture = Omit<QuoteSource, 'id' | 'selected_text'> & { text: string }

// Markdown 预览的渲染文本与源码不同，仅在源码中能唯一匹配选区时报告行列。
export const markdownSources = new WeakMap<HTMLElement, string>()

function fileLocation(source: HTMLElement, text: string, start: number, end: number) {
  const markdown = markdownSources.get(source)
  if (markdown !== undefined) {
    const raw = markdown.replace(/\r\n?/g, '\n')
    start = raw.indexOf(text)
    if (start < 0 || raw.indexOf(text, start + 1) >= 0) return {}
    end = start + text.length
    const before = raw.slice(0, start).split('\n')
    const lines = text.split('\n')
    const column = Array.from(before[before.length - 1]).length + 1
    return {
      start_line: before.length, start_column: column,
      end_line: before.length + lines.length - 1,
      end_column: (lines.length === 1 ? column - 1 : 0) + Array.from(lines[lines.length - 1]).length,
    }
  }

  // 源码预览每行一个 span，DOM Range 的字符偏移不包含行间的视觉换行。
  let offset = 0
  let first
  for (let i = 0; i < source.children.length; i++) {
    const line = source.children[i].textContent || ''
    const next = offset + line.length
    if (!first && start < next) {
      first = { start_line: i + 1, start_column: Array.from(line.slice(0, start - offset)).length + 1 }
    }
    if (first && end <= next) {
      return { ...first, end_line: i + 1, end_column: Array.from(line.slice(0, end - offset)).length }
    }
    offset = next
  }
  return {}
}

/** 从当前选区提取锚点；选区必须落在带 data-annotation-source 的容器内。 */
export function captureActiveSelection(): SelectionCapture | null {
  const selection = window.getSelection()
  if (!selection || selection.isCollapsed || selection.rangeCount === 0) return null
  const rawText = selection.toString()
  if (!rawText.trim()) return null
  // Selection 包含渲染产生的换行，锚点则按 DOM 文本计算。
  const text = rawText.trim()
  const range = selection.getRangeAt(0)
  const startNode = range.startContainer
  const startEl = startNode instanceof Element ? startNode : startNode.parentElement
  const source = startEl?.closest<HTMLElement>('[data-annotation-source]')
  if (!source) return null
  const endNode = range.endContainer
  const endEl = endNode instanceof Element ? endNode : endNode.parentElement
  if (endEl?.closest<HTMLElement>('[data-annotation-source]') !== source) return null

  const before = range.cloneRange()
  before.selectNodeContents(source)
  before.setEnd(range.startContainer, range.startOffset)
  const selected = range.toString()
  const anchorStart = before.toString().length + selected.length - selected.trimStart().length
  const anchorEnd = anchorStart + selected.trim().length

  return {
    text,
    anchor_start: anchorStart,
    anchor_end: anchorEnd,
    session_id: source.dataset.sessionId || null,
    message_id: source.dataset.messageId || null,
    target_path: source.dataset.targetPath || null,
    source_mode: source.dataset.sourceMode === 'true',
    ...(source.dataset.targetPath ? fileLocation(source, text, anchorStart, anchorEnd) : {}),
  }
}

/** 容器下所有文本节点，供 offset 定位与全文匹配共用。 */
function textNodes(container: HTMLElement): Text[] {
  const walker = document.createTreeWalker(container, NodeFilter.SHOW_TEXT)
  const nodes: Text[] = []
  let node: Node | null
  while ((node = walker.nextNode())) nodes.push(node as Text)
  return nodes
}

/** 渲染文本的起止位置可能落在不同节点。 */
function rangeByOffset(container: HTMLElement, start: number, end: number): Range | null {
  const nodes = textNodes(container)
  if (!nodes.length) return null
  const total = nodes.reduce((sum, node) => sum + (node.textContent?.length ?? 0), 0)
  if (start > total || end > total) return null
  const locate = (offset: number, start = false): { node: Text; offset: number } => {
    let pos = 0
    for (const node of nodes) {
      const length = node.textContent?.length ?? 0
      if (offset < pos + length || (!start && offset === pos + length)) return { node, offset: offset - pos }
      pos += length
    }
    const last = nodes[nodes.length - 1]
    return { node: last, offset: last.textContent?.length ?? 0 }
  }
  const s = locate(start, true)
  const e = locate(end)
  const range = document.createRange()
  try {
    range.setStart(s.node, s.offset)
    range.setEnd(e.node, e.offset)
    return range
  } catch {
    return null
  }
}

function locateRange(container: HTMLElement, quote: QuoteSource): Range | null {
  const { anchor_start, anchor_end, selected_text } = quote
  const full = container.textContent || ''
  const compact = (text: string) => text.replace(/\s/g, '')
  if (compact(full.slice(anchor_start, anchor_end)) === compact(selected_text)) {
    return rangeByOffset(container, anchor_start, anchor_end)
  }
  // 文件可能已经改动。原位置不再相符时，只定位到能唯一确定的原文。
  const index = full.indexOf(selected_text)
  if (index < 0 || full.indexOf(selected_text, index + 1) >= 0) return null
  return rangeByOffset(container, index, index + selected_text.length)
}

let latestJump = 0
const nextFrame = () => new Promise<void>(resolve => requestAnimationFrame(() => resolve()))

/** 直接按来源定位，无需在聊天正文或文件里插入角标。 */
export async function focusAnnotation(quote: QuoteSource): Promise<void> {
  const jump = ++latestJump
  let selector: string
  if (quote.target_path) {
    const target = workspaceTarget(quote.target_path)
    if (target?.kind !== 'file') return
    const { useWorkspaceStore } = await import('@/stores/workspaceStore')
    if (jump !== latestJump) return
    useWorkspaceStore.getState().open(target.target, quote.source_mode ?? undefined)
    selector = `[data-annotation-source="file"][data-target-path="${CSS.escape(target.target)}"]`
    if (quote.source_mode) selector += '[data-source-mode="true"]'
  } else if (quote.message_id) {
    const { useChatStore } = await import('@/stores/chatStore')
    const chat = useChatStore.getState()
    if (quote.session_id && chat.messageSessionId !== quote.session_id) {
      useUIStore.getState().showNotice('引用来自其他会话', 'info')
      return
    }
    selector = `[data-annotation-source="chat"][data-message-id="${CSS.escape(quote.message_id)}"]`
    if (!document.querySelector(selector) && chat.messageSessionId) {
      await chat.loadUntilMessage(chat.messageSessionId, Number(quote.message_id))
      await nextFrame()
      if (jump !== latestJump) return
      // 已完成的轮次会收起补充消息和中间回复，先展开对应轮次。
      document.querySelector<HTMLButtonElement>(
        `.chat-turn > .process-group > .compact-process-heading > button[data-hidden-messages~="${CSS.escape(quote.message_id)}"]`,
      )?.click()
    }
  } else return

  // 等待文件读取或历史消息挂载。连续点击时只响应最后一次。
  const deadline = performance.now() + (quote.target_path ? 2500 : 300)
  do {
    await nextFrame()
    if (jump !== latestJump) return
    const container = document.querySelector<HTMLElement>(selector)
    if (!container || !container.getClientRects().length) continue
    if (container.classList.contains('bubble__text--collapsed')) {
      container.dispatchEvent(new Event('reveal-quote'))
      await nextFrame()
      if (jump !== latestJump) return
    }
    const range = locateRange(container, quote)
    if (!range) break
    const selection = window.getSelection()
    selection?.removeAllRanges()
    selection?.addRange(range)
    const panel = container.closest('.chat-panel, .workspace-preview__file')
    if (panel) {
      const top = range.getBoundingClientRect().top - panel.getBoundingClientRect().top - panel.clientHeight / 2
      panel.scrollBy({ top, behavior: 'smooth' })
    } else container.scrollIntoView({ block: 'center', behavior: 'smooth' })
    return
  } while (performance.now() < deadline)
  useUIStore.getState().showNotice('未找到引用原文，内容可能已更改或删除', 'info')
}

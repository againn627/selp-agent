/** 选中文字备注的 DOM 锚点与角标工具。
 *
 * 锚点坐标基准是"来源容器的渲染文本"（从容器开头算的字符偏移）。
 * 只在选区末尾插一个小角标，不改原文任何背景；角标里不放任何文本节点
 * （数字用 ::after、图标用 SVG），因此不会污染后续 offset 计算。
 */

import type { Annotation } from '@/types'
import { sortAnnotations, annotationNumberMap } from '@/utils/annotationPayload'

export interface SelectionCapture {
  text: string
  anchor_start: number
  anchor_end: number
  session_id: string | null
  message_id: string | null
  target_path: string | null
}

/** 从当前选区提取锚点；选区必须落在带 data-annotation-source 的容器内。 */
export function captureActiveSelection(): SelectionCapture | null {
  const selection = window.getSelection()
  if (!selection || selection.isCollapsed || selection.rangeCount === 0) return null
  const rawText = selection.toString()
  if (!rawText.trim()) return null
  // 选区首尾若吞了段间换行，去掉它们，避免锚点落到上一段末尾、角标串段。
  const leading = rawText.length - rawText.replace(/^\s+/, '').length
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
  const anchorStart = before.toString().length + leading
  const anchorEnd = anchorStart + text.length

  return {
    text,
    anchor_start: anchorStart,
    anchor_end: anchorEnd,
    session_id: source.dataset.sessionId || null,
    message_id: source.dataset.messageId || null,
    target_path: source.dataset.targetPath || null,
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

/** 按字符偏移定位 Range，不强制校验文本相等（渲染可能改变空白/实体）。 */
function rangeByOffset(container: HTMLElement, start: number, end: number): Range | null {
  const nodes = textNodes(container)
  if (!nodes.length) return null
  const total = nodes.reduce((sum, node) => sum + (node.textContent?.length ?? 0), 0)
  if (start > total || end > total) return null
  const locate = (offset: number): { node: Text; offset: number } => {
    let pos = 0
    for (const node of nodes) {
      const length = node.textContent?.length ?? 0
      if (offset <= pos + length) return { node, offset: offset - pos }
      pos += length
    }
    const last = nodes[nodes.length - 1]
    return { node: last, offset: last.textContent?.length ?? 0 }
  }
  const s = locate(start)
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

/** 跨文本节点查找选中原文，作为 offset 漂移时的兜底。 */
function findByTextAcrossNodes(container: HTMLElement, text: string): Range | null {
  if (!text) return null
  const nodes = textNodes(container)
  const full = nodes.map((node) => node.textContent || '').join('')
  const index = full.indexOf(text)
  if (index < 0) return null
  const range = document.createRange()
  const locate = (offset: number): { node: Text; offset: number } => {
    let pos = 0
    for (const node of nodes) {
      const length = node.textContent?.length ?? 0
      if (offset <= pos + length) return { node, offset: offset - pos }
      pos += length
    }
    const last = nodes[nodes.length - 1]
    return { node: last, offset: last.textContent?.length ?? 0 }
  }
  try {
    const s = locate(index)
    const e = locate(index + text.length)
    range.setStart(s.node, s.offset)
    range.setEnd(e.node, e.offset)
    return range
  } catch {
    return null
  }
}

function locateRange(container: HTMLElement, ann: Annotation): Range | null {
  return rangeByOffset(container, ann.anchor_start, ann.anchor_end)
    || findByTextAcrossNodes(container, ann.selected_text)
}

/** 清掉容器里旧的角标，并把被切开的文本节点合并回来。 */
function clearMarkers(container: HTMLElement): void {
  const nodes = Array.from(container.querySelectorAll('.annotation-marker[data-annotation-id]'))
  for (const node of nodes) node.remove()
  container.normalize()
}

/**
 * 按备注列表在容器上绘制角标；只画属于该来源的备注。
 * 编号按创建时间稳定排序，且只给"成功定位"的备注分配连续编号，
 * 定位失败的备注既不占号也不显示，避免编号跳跃或重排乱跳。
 */
export function applyMarkers(
  container: HTMLElement | null,
  annotations: Annotation[],
  match: (ann: Annotation) => boolean,
  globalNumbers?: Map<string, number>,
): void {
  if (!container) return
  clearMarkers(container)
  const matched = sortAnnotations(annotations.filter(match))
  const numbers = globalNumbers || annotationNumberMap(annotations)

  const placed: { ann: Annotation; no: number; range: Range }[] = []
  for (const ann of matched) {
    const range = locateRange(container, ann)
    if (!range) continue
    placed.push({ ann, no: numbers.get(ann.id) ?? (placed.length + 1), range })
  }
  // 从后往前插入，避免前面的插入改变后面 Range 的节点/偏移。
  placed.sort((a, b) => b.ann.anchor_start - a.ann.anchor_start)
  for (const { ann, no, range } of placed) {
    const marker = document.createElement('button')
    marker.type = 'button'
    marker.className = 'annotation-marker'
    marker.dataset.annotationId = ann.id
    marker.dataset.index = String(no)
    marker.setAttribute('aria-label', `查看引用 ${no}：${ann.selected_text}`)
    // 纯序号角标：数字用 CSS ::after，不放文本节点，不影响 offset。
    const atEnd = document.createRange()
    atEnd.setStart(range.endContainer, range.endOffset)
    atEnd.collapse(true)
    try { atEnd.insertNode(marker) } catch { /* 跨结构选区跳过 */ }
  }
}

/** 滚动到并闪烁一个角标。 */
export function focusMarker(annotationId: string): void {
  const marker = document.querySelector<HTMLElement>(`.annotation-marker[data-annotation-id="${CSS.escape(annotationId)}"]`)
  if (!marker) return
  marker.scrollIntoView({ block: 'center', behavior: 'smooth' })
  marker.classList.remove('annotation-marker--flash')
  void marker.offsetWidth
  marker.classList.add('annotation-marker--flash')
  window.setTimeout(() => marker.classList.remove('annotation-marker--flash'), 1600)
}

/** 用锚点把原文恢复成选中状态并滚动到可见处（像 Codex 的批注定位）。 */
function selectByAnchor(ann: Annotation): boolean {
  const marker = document.querySelector<HTMLElement>(`.annotation-marker[data-annotation-id="${CSS.escape(ann.id)}"]`)
  const container = marker?.closest<HTMLElement>('[data-annotation-source]')
  const range = container ? locateRange(container, ann) : null
  if (!range) return false
  const selection = window.getSelection()
  if (selection) {
    selection.removeAllRanges()
    selection.addRange(range)
  }
  const anchorNode = range.startContainer instanceof Element ? range.startContainer : range.startContainer.parentElement
  anchorNode?.scrollIntoView({ block: 'center', behavior: 'smooth' })
  return true
}

/**
 * 跳到备注对应位置并选中原文。文件备注若右侧未打开该文件，先打开再标记。
 * 返回 Promise，调用方可在完成后弹出编辑框。
 */
export async function focusAnnotation(ann: Annotation): Promise<void> {
  if (ann.target_path) {
    // 文件备注：先确保右侧面板打开并切到该文件，再等角标渲染出来后选中。
    const { useWorkspaceStore } = await import('@/stores/workspaceStore')
    useWorkspaceStore.getState().open(ann.target_path)
    for (let i = 0; i < 12; i++) {
      await new Promise((resolve) => requestAnimationFrame(() => resolve(null)))
      if (selectByAnchor(ann)) break
    }
    return
  }
  if (!selectByAnchor(ann)) focusMarker(ann.id)
}

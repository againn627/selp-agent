/** 把待发送的"引用"组装成正文片段或落盘附件。
 *
 * 引用即内容：每条引用把选中原文（及用户补充文字）连同来源格式化进消息。
 * 规则：单段 > 500 字或合计 > 1000 字，整体打包成 Markdown 附件，避免长文本常驻上下文。
 */

import type { Annotation, ContentPart } from '@/types'

const SINGLE_LIMIT = 500
const TOTAL_LIMIT = 1000

/** 与正文角标、输入框引用卡的编号保持一致的稳定排序：按添加时间（created_at）升序，先加的为①。 */
export function sortAnnotations(items: Annotation[]): Annotation[] {
  return [...items].sort((a, b) =>
    (a.created_at - b.created_at)
    || (a.anchor_start - b.anchor_start)
    || (a.message_id || a.target_path || '').localeCompare(b.message_id || b.target_path || '')
  )
}

/** 全局统一编号：一条引用在全部备注（按 sortAnnotations 排序）里的位次，从 1 开始。
 *  正文角标与输入框引用卡都用它，保证同一引用两处编号一致。 */
export function annotationNumberMap(items: Annotation[]): Map<string, number> {
  const map = new Map<string, number>()
  sortAnnotations(items).forEach((ann, index) => map.set(ann.id, index + 1))
  return map
}

function sourceLabel(ann: Annotation): string {
  if (ann.target_path) {
    const name = ann.target_path.split(/[\\/]/).pop() || ann.target_path
    return `文件 ${name}`
  }
  return '会话消息'
}

function renderFragment(ann: Annotation, no: number): string {
  const lines = [`【引用 ${no}｜${sourceLabel(ann)}】`, `> ${ann.selected_text}`]
  if (ann.note_text) lines.push(ann.note_text)
  return lines.join('\n')
}

export interface AnnotationPayload {
  text: string
  extraParts: ContentPart[]
  ids: string[]
}

export async function buildAnnotationPayload(items: Annotation[]): Promise<AnnotationPayload> {
  if (items.length === 0) return { text: '', extraParts: [], ids: [] }
  const ordered = sortAnnotations(items)
  const fragments = ordered.map((ann, index) => renderFragment(ann, index + 1))
  const total = fragments.reduce((sum, text) => sum + text.length, 0)
  const tooLarge = total > TOTAL_LIMIT || fragments.some((text) => text.length > SINGLE_LIMIT)

  if (tooLarge) {
    const md = `# 引用内容\n\n${fragments.map((text, i) => `## ${i + 1}\n\n${text}`).join('\n\n')}`
    try {
      const encoded = new TextEncoder().encode(md)
      const buffer = encoded.buffer.slice(encoded.byteOffset, encoded.byteOffset + encoded.byteLength) as ArrayBuffer
      const api = window.electronAPI
      if (api) {
        const path = await api.saveClipboardFile(buffer, '引用内容.md')
        return {
          text: `附带 ${items.length} 条引用内容（见附件）。`,
          extraParts: [{ type: 'file', path, name: '引用内容.md' }],
          ids: items.map((a) => a.id),
        }
      }
    } catch {
      // 落盘失败就退回正文，宁可长一点也不丢引用。
    }
  }

  return { text: `\n\n${fragments.join('\n\n')}`, extraParts: [], ids: items.map((a) => a.id) }
}

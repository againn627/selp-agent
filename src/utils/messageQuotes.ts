import type { MessageQuote, QuoteSource } from '@/types'

export type MessagePart = string | QuoteSource
export type ComposerMessage = { text: string; quotes: MessageQuote[] }

export function quoteLabel(quote: QuoteSource): string {
  return quote.target_path ? `文件 ${quote.target_path.split(/[\\/]/).pop()}` : '会话消息'
}

/** 正文保留可读的短标签，供会话列表、搜索和复制使用。模型内容由后端组装。 */
export function composeMessage(parts: MessagePart[], trim = false): ComposerMessage {
  if (parts.every(part => typeof part === 'string')) {
    const text = parts.join('')
    return { text: trim ? text.trim() : text, quotes: [] }
  }
  let text = ''
  const quotes: MessageQuote[] = []
  let position = 0
  for (const part of parts) {
    if (typeof part === 'string') {
      text += part
      position += Array.from(part).length
      continue
    }
    const sample = Array.from(part.selected_text.slice(0, 2 * 80 + 1))
    const label = `「${sample.slice(0, 80).join('')}${sample.length > 80 ? '…' : ''}」`
    const end = position + Array.from(label).length
    quotes.push({ ...part, offset: position, end })
    text += label
    position = end
  }
  if (trim) {
    const leading = text.length - text.trimStart().length
    for (const quote of quotes) {
      quote.offset -= leading
      quote.end -= leading
    }
    text = text.trim()
  }
  return { text, quotes }
}

export function messageParts(text: string, quotes: MessageQuote[] = []): MessagePart[] {
  if (!quotes.length) return text ? [text] : []
  const chars = Array.from(text)
  const parts: MessagePart[] = []
  let cursor = 0
  for (const quote of quotes) {
    const { offset, end } = quote
    if (!(cursor <= offset && offset < end && end <= chars.length)) continue
    if (offset > cursor) parts.push(chars.slice(cursor, offset).join(''))
    parts.push(quote)
    cursor = end
  }
  if (cursor < chars.length) parts.push(chars.slice(cursor).join(''))
  return parts
}

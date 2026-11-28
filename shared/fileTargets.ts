function referenceLine(fragment: string): number | undefined {
  const match = /^#L([1-9]\d*)$/i.exec(fragment)
  if (!match) return undefined
  const line = Number(match[1])
  return Number.isSafeInteger(line) ? line : undefined
}

/** Markdown treats backslashes as escapes; normalize Windows destinations first. */
export function normalizeFileLinks(content: string): string {
  return content.replace(/(`{3,}|~{3,})[\s\S]*?\1|(`+)[\s\S]*?\2|(!?\[[^\]\r\n]*\]\()([a-z]:\\[^)\r\n]*)(\))/gi,
    (match, _fence, _code, start: string, filePath: string, end: string) => (
      start ? `${start}<${filePath.replace(/\\/g, '/')}>${end}` : match
    ))
}

export function workspaceTarget(raw: string): { kind: 'web' | 'file'; target: string; line?: number } | null {
  let value = raw.trim()
  if (/^[a-z]:(?:[\\/]|%5c|%2f)/i.test(value)) {
    try { value = decodeURIComponent(value) } catch { /* Keep the original path. */ }
  }
  if (/^[a-z]:[\\/]/i.test(value)) {
    const fragment = /#L[1-9]\d*$/i.exec(value)?.[0] || ''
    return { kind: 'file', target: value.slice(0, value.length - fragment.length).replace(/\//g, '\\'), line: referenceLine(fragment) }
  }
  try {
    const url = new URL(value)
    if (url.protocol === 'http:' || url.protocol === 'https:') return { kind: 'web', target: url.href }
    if (url.protocol === 'file:') {
      if (url.hostname && url.hostname !== 'localhost') return null
      const pathname = decodeURIComponent(url.pathname)
      if (/^\/[a-z]:\//i.test(pathname)) return { kind: 'file', target: pathname.slice(1).replace(/\//g, '\\'), line: referenceLine(url.hash) }
    }
  } catch { /* Ignore unsupported relative links. */ }
  return null
}

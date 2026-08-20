export type AttachmentKind = 'file' | 'directory'

export interface PathAttachment {
  path: string
  kind: AttachmentKind
}

const ATTACHMENT_MARKER = '\n\n附件：\n'

export function normalizePath(value: string): string {
  return value.replace(/\\/g, '/').replace(/\/+$/, '').toLocaleLowerCase()
}

export function messageWithAttachments(text: string, attachments: PathAttachment[]): string {
  if (attachments.length === 0) return text
  const paths = attachments.map(({ path, kind }) => `- ${kind === 'file' ? '文件' : '目录'}：${path}`)
  return [text || '请查看附件。', '', '附件：', ...paths].join('\n')
}

export function parseMessageAttachments(content: string): {
  text: string
  attachments: PathAttachment[]
} {
  const markerIndex = content.lastIndexOf(ATTACHMENT_MARKER)
  if (markerIndex < 0) return { text: content, attachments: [] }

  const lines = content.slice(markerIndex + ATTACHMENT_MARKER.length).split('\n')
  const attachments: PathAttachment[] = []
  for (const line of lines) {
    const match = line.match(/^- (文件|目录)：(.+)$/)
    if (!match) return { text: content, attachments: [] }
    attachments.push({ kind: match[1] === '文件' ? 'file' : 'directory', path: match[2] })
  }
  return attachments.length > 0
    ? { text: content.slice(0, markerIndex), attachments }
    : { text: content, attachments: [] }
}

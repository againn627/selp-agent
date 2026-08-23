export type AttachmentKind = 'file' | 'directory' | 'image'

export interface PathAttachment {
  path: string
  kind: AttachmentKind
  preview?: string
}

const ATTACHMENT_MARKER = '\n\n附件：\n'
const IMAGE_EXTENSIONS = new Set(['.png', '.jpg', '.jpeg', '.webp', '.gif'])

export function normalizePath(value: string): string {
  return value.replace(/\\/g, '/').replace(/\/+$/, '').toLocaleLowerCase()
}

export function displayAttachmentName(value: string, occurrence = 1): string {
  const normalized = value.replace(/\\/g, '/').replace(/\/+$/, '')
  const filename = normalized.split('/').pop() || value
  const pasted = filename.match(/^pasted-\d+-[a-z0-9]+(\.[^.]+)$/i)
  if (pasted) return `粘贴图片${occurrence > 1 ? ` ${occurrence}` : ''}${pasted[1]}`
  if (filename.length <= 24) return filename
  const extension = filename.includes('.') ? filename.slice(filename.lastIndexOf('.')) : ''
  const stem = extension ? filename.slice(0, -extension.length) : filename
  return `${stem.slice(0, 16)}...${extension}`
}

export function isPastedImagePath(value: string): boolean {
  const filename = value.replace(/\\/g, '/').split('/').pop() || value
  return /^pasted-\d+-[a-z0-9]+\.[^.]+$/i.test(filename)
}

export function messageWithAttachments(text: string, attachments: PathAttachment[]): string {
  if (attachments.length === 0) return text
  const paths = attachments.map(({ path, kind }) => `- ${kind === 'file' ? '文件' : kind === 'image' ? '图片' : '目录'}：${path}`)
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
    const match = line.match(/^- (文件|图片|目录)：(.+)$/)
    if (!match) return { text: content, attachments: [] }
    const path = match[2]
    const extension = path.slice(path.lastIndexOf('.')).toLocaleLowerCase()
    const kind = match[1] === '目录'
      ? 'directory'
      : match[1] === '图片' || IMAGE_EXTENSIONS.has(extension)
        ? 'image'
        : 'file'
    attachments.push({ kind, path })
  }
  return attachments.length > 0
    ? { text: content.slice(0, markerIndex), attachments }
    : { text: content, attachments: [] }
}

export type AttachmentKind = 'file' | 'directory' | 'image'

export interface PathAttachment {
  path: string
  kind: AttachmentKind
  name?: string
  preview?: string
}


export function normalizePath(value: string): string {
  return value.replace(/\\/g, '/').replace(/\/+$/, '').toLocaleLowerCase()
}

export function displayAttachmentName(value: string, occurrence = 1): string {
  const normalized = value.replace(/\\/g, '/').replace(/\/+$/, '')
  const filename = normalized.split('/').pop() || value
  const pasted = filename.match(/^pasted-\d+-[a-z0-9]+(\.[^.]+)$/i)
  if (pasted) return `粘贴图片${occurrence > 1 ? ` ${occurrence}` : ''}${pasted[1]}`
  // 从剪贴板落盘的文件带 pasted-时间-随机串- 前缀，展示时去掉，只看原名。
  const renamed = filename.match(/^pasted-\d+-[a-z0-9]+-(.+)$/i)
  if (renamed) return trimFileName(renamed[1])
  return trimFileName(filename)
}

function trimFileName(filename: string): string {
  if (filename.length <= 24) return filename
  const extension = filename.includes('.') ? filename.slice(filename.lastIndexOf('.')) : ''
  const stem = extension ? filename.slice(0, -extension.length) : filename
  return `${stem.slice(0, 16)}...${extension}`
}

export function isPastedImagePath(value: string): boolean {
  const filename = value.replace(/\\/g, '/').split('/').pop() || value
  return /^pasted-\d+-[a-z0-9]+\.[^.]+$/i.test(filename)
}

export function parseMessageAttachments(content: string, attachments?: import('@/types').ContentPart[]): { text: string; attachments: PathAttachment[] } {
  return { text: content, attachments: (attachments || []).map(part => ({kind: part.type, path: part.path, name: part.name})) }
}

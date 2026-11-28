import { openDesktopFile } from './api'

/** Renew access on every click; HEAD checks errors without buffering large files. */
export async function prepareDesktopDownload(path: string, signal: AbortSignal): Promise<{ url: string; name: string }> {
  const file = await openDesktopFile(path, signal)
  if (!file.url || file.kind === 'directory') throw new Error('请选择一个文件下载')
  const url = new URL(file.url)
  url.searchParams.set('download', '1')
  const response = await fetch(url.href, { method: 'HEAD', cache: 'no-store', signal })
  if (!response.ok) {
    const messages: Record<number, string> = {
      401: '文件访问已失效，请重新登录后重试',
      403: '没有权限下载此文件',
      404: '文件不存在，可能已被移动或清理',
      502: '电脑连接暂时不可用，请稍后重试',
    }
    throw new Error(messages[response.status] || `下载准备失败 (${response.status})`)
  }
  if (!/^attachment(?:;|$)/i.test(response.headers.get('content-disposition') || '')) {
    throw new Error('没有收到文件下载响应，请检查电脑连接后重试')
  }
  return { url: url.href, name: file.name }
}

/** No popup/new tab, no whole-file Blob: the browser owns the download stream. */
export function startBrowserDownload(url: string, name: string): void {
  const link = document.createElement('a')
  link.href = url
  link.download = name
  link.referrerPolicy = 'no-referrer'
  link.style.display = 'none'
  document.body.appendChild(link)
  try { link.click() } finally { link.remove() }
}

import { BrowserWindow, ipcMain, protocol } from 'electron'
import { createReadStream, readFileSync, statSync } from 'fs'
import path from 'path'
import { randomUUID } from 'crypto'

/**
 * 预览区本地文件协议。
 *
 * 渲染进程不再通过 IPC 传输 base64 内容（大于约 1.5 MB 的文件会超出 Chromium
 * 对 data: URL 的 2 MB 上限而静默白屏），而是由主进程签发一次性令牌，
 * 渲染进程用 `selp-file://preview/<token>` 交给 iframe/img 自行流式加载。
 * 协议层只认令牌，不接受任意路径，避免渲染进程被注入后读取整块磁盘。
 */

export const FILE_SCHEME = 'selp-file'

protocol.registerSchemesAsPrivileged([
  {
    scheme: FILE_SCHEME,
    privileges: { standard: true, secure: true, supportFetchAPI: true, stream: true, corsEnabled: true },
  },
])

const MIME: Record<string, string> = {
  '.pdf': 'application/pdf',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.gif': 'image/gif',
  '.webp': 'image/webp',
}

const SIZE_LIMITS: Record<string, number> = {
  'application/pdf': 200 * 1024 * 1024,
  'image/png': 50 * 1024 * 1024,
  'image/jpeg': 50 * 1024 * 1024,
  'image/gif': 50 * 1024 * 1024,
  'image/webp': 50 * 1024 * 1024,
}

const TEXT_EXTENSIONS = new Set([
  '.txt', '.md', '.json', '.jsonl', '.csv', '.tsv', '.log', '.py', '.js', '.jsx', '.ts', '.tsx',
  '.css', '.html', '.xml', '.yml', '.yaml', '.toml', '.sh', '.ps1', '.java', '.go', '.rs', '.c',
  '.cpp', '.h', '.sql',
])
const TEXT_MAX_BYTES = 2 * 1024 * 1024

const TOKEN_TTL_MS = 6 * 60 * 60 * 1000
const MAX_TOKENS = 256

interface TokenEntry { filePath: string; issuedAt: number }

/** token -> 文件路径。只保存主进程自己签发的映射。 */
const tokens = new Map<string, TokenEntry>()

function evictExpired(): void {
  const deadline = Date.now() - TOKEN_TTL_MS
  for (const [token, entry] of tokens) {
    if (entry.issuedAt >= deadline && tokens.size <= MAX_TOKENS) break
    tokens.delete(token)
  }
}

/** 为已通过校验的本地文件签发预览 URL。 */
export function issueFileUrl(filePath: string): string {
  evictExpired()
  const token = randomUUID().replace(/-/g, '')
  tokens.set(token, { filePath: path.resolve(filePath), issuedAt: Date.now() })
  return `${FILE_SCHEME}://preview/${token}`
}

function mimeOf(filePath: string): string | undefined {
  return MIME[path.extname(filePath).toLowerCase()]
}

function readStream(filePath: string, start: number, end: number): ReadableStream<Uint8Array> {
  // 注意：不能使用 Readable.toWeb()，Electron 34 的 protocol.handle 会直接
  // 以 ERR_UNEXPECTED (-9) 中断响应，iframe 白屏。必须手动分块转发。
  let source: ReturnType<typeof createReadStream> | null = null
  return new ReadableStream<Uint8Array>({
    start(controller) {
      const stream = createReadStream(filePath, { start, end, highWaterMark: 256 * 1024 })
      source = stream
      stream.on('data', (chunk) => {
        controller.enqueue(new Uint8Array(chunk as Buffer))
        if ((controller.desiredSize ?? 1) <= 0) stream.pause()
      })
      stream.on('end', () => controller.close())
      stream.on('error', (error) => controller.error(error))
    },
    pull() {
      source?.resume()
    },
    cancel() {
      source?.destroy()
      source = null
    },
  })
}

function parseRange(header: string | null, size: number): { start: number; end: number } | null {
  if (!header) return null
  const match = /^bytes=(\d*)-(\d*)$/i.exec(header.trim())
  if (!match) return null
  const [, rawStart, rawEnd] = match
  if (!rawStart && !rawEnd) return null
  if (!rawStart) {
    const suffix = Number(rawEnd)
    if (!Number.isFinite(suffix) || suffix <= 0) return null
    return { start: Math.max(0, size - suffix), end: size - 1 }
  }
  const start = Number(rawStart)
  if (!Number.isFinite(start) || start >= size) return null
  const end = rawEnd ? Math.min(Number(rawEnd), size - 1) : size - 1
  if (!Number.isFinite(end) || end < start) return null
  return { start, end }
}

function handleRequest(request: Request): Response {
  let token = ''
  try {
    const url = new URL(request.url)
    if (url.hostname !== 'preview') throw new Error('无效的预览地址')
    token = url.pathname.replace(/^\/+/, '')
  } catch {
    return new Response('无效的预览地址', { status: 400 })
  }
  const entry = tokens.get(token)
  if (!entry) return new Response('预览地址已失效，请重新打开文件', { status: 404 })

  let info: ReturnType<typeof statSync>
  try {
    info = statSync(entry.filePath)
  } catch {
    return new Response('文件不存在，可能已被移动或清理', { status: 404 })
  }
  if (info.isDirectory()) return new Response('无法预览目录', { status: 415 })

  const mime = mimeOf(entry.filePath)
  const size = info.size
  const base: Record<string, string> = {
    'content-type': mime || 'application/octet-stream',
    'accept-ranges': 'bytes',
    'content-disposition': 'inline',
    'cache-control': 'no-store',
    'access-control-allow-origin': '*',
  }

  const range = parseRange(request.headers.get('range'), size)
  if (range) {
    return new Response(request.method === 'HEAD' ? null : readStream(entry.filePath, range.start, range.end), {
      status: 206,
      headers: {
        ...base,
        'content-range': `bytes ${range.start}-${range.end}/${size}`,
        'content-length': String(range.end - range.start + 1),
      },
    })
  }
  if (request.headers.get('range')) {
    return new Response(null, { status: 416, headers: { ...base, 'content-range': `bytes */${size}` } })
  }
  return new Response(request.method === 'HEAD' ? null : readStream(entry.filePath, 0, Math.max(0, size - 1)), {
    status: 200,
    headers: { ...base, 'content-length': String(size) },
  })
}

export interface WorkspaceFilePreview {
  kind: 'image' | 'pdf' | 'text' | 'unsupported' | 'missing' | 'error'
  content: string
  url?: string
}

export function describeFilePreview(filePath: string): WorkspaceFilePreview {
  try {
    const extension = path.extname(filePath).toLowerCase()
    const info = statSync(filePath)
    if (info.isDirectory()) return { kind: 'unsupported', content: '' }
    const mime = MIME[extension]
    if (mime) {
      const limit = SIZE_LIMITS[mime] ?? 50 * 1024 * 1024
      if (info.size > limit) {
        return { kind: 'unsupported', content: `文件超过 ${Math.round(limit / 1024 / 1024)} MB，暂不支持在预览区打开，请在资源管理器中查看。` }
      }
      return { kind: mime === 'application/pdf' ? 'pdf' : 'image', content: '', url: issueFileUrl(filePath) }
    }
    if (TEXT_EXTENSIONS.has(extension) && info.size <= TEXT_MAX_BYTES) {
      return { kind: 'text', content: readFileSync(filePath, 'utf8') }
    }
    return { kind: 'unsupported', content: '' }
  } catch (error) {
    const code = (error as NodeJS.ErrnoException).code
    if (code === 'ENOENT' || code === 'ENOTDIR') return { kind: 'missing', content: '文件不存在，可能已被移动或清理。请确认文件路径，或关闭此预览。' }
    if (code === 'EACCES' || code === 'EPERM') return { kind: 'error', content: '没有权限读取此文件，请检查文件权限。' }
    return { kind: 'error', content: '暂时无法读取此文件，请稍后重试。' }
  }
}

let registered = false

export function registerWorkspaceFiles(getWindow: () => BrowserWindow | null): void {
  if (registered) return
  registered = true
  protocol.handle(FILE_SCHEME, (request) => {
    try {
      return handleRequest(request)
    } catch {
      return new Response('读取文件失败', { status: 500 })
    }
  })
  ipcMain.handle('workspace:read-file', (event, filePath: unknown) => {
    if (event.sender !== getWindow()?.webContents) throw new Error('无权读取文件')
    if (typeof filePath !== 'string' || !path.isAbsolute(filePath)) throw new Error('无法读取此路径')
    return describeFilePreview(filePath)
  })
}

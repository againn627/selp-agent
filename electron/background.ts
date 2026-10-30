/**
 * 背景图本地协议。
 *
 * 背景图是长期挂在界面上的资源，不能复用预览区那种 6 小时一次性令牌，
 * 所以这里按「文件名 → backgrounds 目录」直接映射：进程在，图就在。
 * 仍然只认 backgrounds 目录下的图片文件，避免渲染进程被注入后读别的路径。
 */

import { BrowserWindow, dialog, ipcMain, protocol } from 'electron'
import { copyFileSync, createReadStream, mkdirSync, statSync, unlinkSync } from 'fs'
import path from 'path'
import { randomUUID } from 'crypto'

export const BACKGROUND_SCHEME = 'selp-bg'

const IMAGE_MIME: Record<string, string> = {
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.webp': 'image/webp',
  '.gif': 'image/gif',
}

/** 背景图是整窗铺满的大图，超过这个体积启动会明显变慢。 */
const MAX_BYTES = 12 * 1024 * 1024

protocol.registerSchemesAsPrivileged([
  {
    scheme: BACKGROUND_SCHEME,
    privileges: { standard: true, secure: true, supportFetchAPI: true, stream: true, corsEnabled: true },
  },
])

function readStream(filePath: string, size: number): ReadableStream<Uint8Array> {
  // 与 files.ts 同样的注意点：不能用 Readable.toWeb()，
  // protocol.handle 会以 ERR_UNEXPECTED 中断响应。必须手动分块转发。
  let source: ReturnType<typeof createReadStream> | null = null
  return new ReadableStream<Uint8Array>({
    start(controller) {
      const stream = createReadStream(filePath, { end: Math.max(0, size - 1), highWaterMark: 256 * 1024 })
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

export function registerBackground(backgroundDir: string, getWindow: () => BrowserWindow | null): void {
  /** 只接受平面文件名 + 图片扩展名，返回目录内的绝对路径；不做存在性判断。 */
  const toSafePath = (name: string): string | null => {
    if (!name || path.basename(name) !== name) return null
    if (!IMAGE_MIME[path.extname(name).toLowerCase()]) return null
    return path.join(backgroundDir, name)
  }

  protocol.handle(BACKGROUND_SCHEME, (request) => {
    try {
      const url = new URL(request.url)
      const name = decodeURIComponent(url.pathname.replace(/^\/+/, ''))
      const filePath = toSafePath(name)
      if (!filePath) return new Response('背景图不存在', { status: 404 })
      let info: ReturnType<typeof statSync>
      try {
        info = statSync(filePath)
      } catch {
        return new Response('背景图不存在', { status: 404 })
      }
      if (!info.isFile()) return new Response('背景图不存在', { status: 404 })
      const mime = IMAGE_MIME[path.extname(filePath).toLowerCase()]
      return new Response(request.method === 'HEAD' ? null : readStream(filePath, info.size), {
        status: 200,
        headers: {
          'content-type': mime,
          'content-length': String(info.size),
          // 每次选图都会生成新文件名，所以同名文件内容不会变，可以长期缓存。
          'cache-control': 'public, max-age=31536000, immutable',
        },
      })
    } catch {
      return new Response('读取背景图失败', { status: 500 })
    }
  })

  ipcMain.handle('background:select', async (event) => {
    if (event.sender !== getWindow()?.webContents) throw new Error('无权选择背景图')
    const window = getWindow()
    const options: Electron.OpenDialogOptions = {
      title: '选择背景图',
      properties: ['openFile'],
      filters: [{ name: '图片', extensions: ['png', 'jpg', 'jpeg', 'webp', 'gif'] }],
    }
    const result = window ? await dialog.showOpenDialog(window, options) : await dialog.showOpenDialog(options)
    if (result.canceled || !result.filePaths.length) return null

    const picked = result.filePaths[0]
    const extension = path.extname(picked).toLowerCase()
    if (!IMAGE_MIME[extension]) throw new Error('只支持 png、jpg、webp、gif 图片')
    const size = statSync(picked).size
    if (size > MAX_BYTES) throw new Error(`图片不能超过 ${MAX_BYTES / 1024 / 1024} MB`)

    mkdirSync(backgroundDir, { recursive: true })
    const name = `${randomUUID().replace(/-/g, '')}${extension}`
    copyFileSync(picked, path.join(backgroundDir, name))
    return { name, url: `${BACKGROUND_SCHEME}://bg/${name}` }
  })

  ipcMain.handle('background:remove', (event, name: unknown) => {
    if (event.sender !== getWindow()?.webContents) throw new Error('无权删除背景图')
    if (typeof name !== 'string' || !name) return
    const filePath = toSafePath(name)
    if (!filePath) return
    try {
      unlinkSync(filePath)
    } catch {
      // 文件已被清理，不影响清除配置。
    }
  })
}

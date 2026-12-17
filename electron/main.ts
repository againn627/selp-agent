import { app, BrowserWindow, ipcMain, dialog, shell, Notification, nativeImage, clipboard, Tray, screen } from 'electron'
import path from 'path'
import { appendFileSync, existsSync, mkdirSync, readFileSync, renameSync, statSync, unlinkSync, writeFileSync } from 'fs'
import { execFileSync, spawn, ChildProcess } from 'child_process'
import { randomUUID, createHash } from 'crypto'

import { BrowserService, registerBrowserIPC } from './browser'
import { registerBackground } from './background'
import { registerWorkspaceFiles } from './files'
import { resolveRuntime } from './runtime'

const runtime = resolveRuntime(app.isPackaged, app.getAppPath(), app.getPath('home'))
const isDev = runtime.mode === 'development'
const BACKEND_PORT = runtime.backendPort
const BACKEND_URL = runtime.backendUrl
if (isDev) {
  const profile = path.join(runtime.dataDir, 'electron')
  mkdirSync(profile, { recursive: true })
  app.setPath('userData', profile)
  app.setPath('sessionData', profile)
}

let browserService: BrowserService | null = null
let mainWindow: BrowserWindow | null = null
let tray: Tray | null = null
let trayMenuWindow: BrowserWindow | null = null
let isQuitting = false
let closePromptOpen = false
type CloseAction = 'ask' | 'quit' | 'tray'
let closeAction: CloseAction = 'ask' // 本地缓存：点关闭直接读它，避免每次都请求后端造成延迟
let copyContext: { id: string; x: number; y: number; text: string; image: boolean } | null = null
const browserTokenPath = path.join(runtime.dataDir, 'browser-token')
mkdirSync(path.dirname(browserTokenPath), { recursive: true })
const browserToken = existsSync(browserTokenPath) ? readFileSync(browserTokenPath, 'utf8').trim() : randomUUID()
if (!existsSync(browserTokenPath)) writeFileSync(browserTokenPath, browserToken, 'utf8')
let backendProcess: ChildProcess | null = null
let backendStopRequested = false
const activeNotifications = new Set<Notification>()

const ELECTRON_LOG_MAX_BYTES = 10 * 1024 * 1024
const ELECTRON_LOG_BACKUPS = 5

app.commandLine.appendSwitch('log-level', '3')
if (process.platform === 'win32') app.setAppUserModelId(isDev ? 'com.selp.agent.dev' : 'com.selp.agent')

// ─── 后端进程管理 ─────────────────────────────

interface BackendHealth {
  status?: string
  user_data_dir?: string
  app_mode?: string
  pid?: number
  owner_pid?: number
}

function writeElectronLog(message: string): void {
  try {
    const logDir = path.join(runtime.dataDir, 'logs')
    const logPath = path.join(logDir, 'selp-agent-electron.log')
    mkdirSync(logDir, { recursive: true })
    if (existsSync(logPath) && statSync(logPath).size >= ELECTRON_LOG_MAX_BYTES) {
      for (let index = ELECTRON_LOG_BACKUPS; index >= 1; index--) {
        const source = index === 1 ? logPath : `${logPath}.${index - 1}`
        const target = `${logPath}.${index}`
        if (existsSync(target)) unlinkSync(target)
        if (existsSync(source)) renameSync(source, target)
      }
    }
    appendFileSync(
      logPath,
      `${new Date().toISOString()} ${message}\n`,
      { encoding: 'utf-8' },
    )
  } catch (err) {
    console.error('[electron] 写入日志失败:', err)
  }
}

function isSamePath(left: string | undefined, right: string): boolean {
  if (!left) return false
  const normalize = (value: string) => path.resolve(value).replace(/[\\/]+$/, '').toLocaleLowerCase()
  return normalize(left) === normalize(right)
}

async function probeBackend(): Promise<BackendHealth | null> {
  try {
    const res = await fetch(`${BACKEND_URL}/api/health`, { signal: AbortSignal.timeout(1000) })
    if (!res.ok) return null
    return await res.json() as BackendHealth
  } catch {
    return null
  }
}

async function waitForBackend(expectedDir: string, maxSeconds = 30): Promise<void> {
  const deadline = Date.now() + maxSeconds * 1000
  while (Date.now() < deadline) {
    if (!backendProcess) throw new Error('后端进程已退出，请查看启动日志')
    const health = await probeBackend()
    if (health?.status === 'ok') {
      if (!isSamePath(health.user_data_dir, expectedDir) || health.app_mode !== runtime.mode || health.owner_pid !== process.pid) {
        throw new Error(`端口 ${BACKEND_PORT} 上的后端不属于当前实例`)
      }
      return
    }
    await new Promise(resolve => setTimeout(resolve, 250))
  }
  throw new Error(`后端服务 ${maxSeconds} 秒内未就绪`)
}

function isProcessAlive(pid: number): boolean {
  try { process.kill(pid, 0); return true } catch (error) {
    return (error as NodeJS.ErrnoException).code === 'EPERM'
  }
}

function stopProcessTree(pid: number): void {
  if (process.platform === 'win32') {
    execFileSync('taskkill.exe', ['/PID', String(pid), '/T', '/F'], { windowsHide: true, stdio: 'ignore' })
  } else {
    process.kill(pid, 'SIGTERM')
  }
}

async function startBackend(): Promise<void> {
  const expectedDir = runtime.dataDir
  const existing = await probeBackend()
  if (isQuitting) return
  if (existing?.status === 'ok') {
    const orphan = isSamePath(existing.user_data_dir, expectedDir) && existing.app_mode === runtime.mode
      && Number.isSafeInteger(existing.pid) && existing.pid! > 0
      && Number.isSafeInteger(existing.owner_pid) && existing.owner_pid! > 0 && !isProcessAlive(existing.owner_pid!)
    if (!orphan) {
      throw new Error(`端口 ${BACKEND_PORT} 已有后端运行，请先关闭该实例。数据目录：${existing.user_data_dir || '未知'}`)
    }
    console.log(`[electron] 清理本实例遗留后端: pid=${existing.pid}`)
    stopProcessTree(existing.pid!)
    for (let attempt = 0; attempt < 20 && await probeBackend(); attempt++) {
      await new Promise(resolve => setTimeout(resolve, 100))
    }
  }

  if (isQuitting) return
  return new Promise((resolve, reject) => {
    let recentBackendStderr = ''
    backendStopRequested = false
    const packagedBackend = path.join(process.resourcesPath, 'backend', 'selp-agent-backend.exe')
    const command = isDev ? (process.env.SELPA_PYTHON_PATH || 'python') : packagedBackend
    const args = isDev ? ['-m', 'selp_agent.server'] : []
    const cwd = isDev ? app.getAppPath() : path.dirname(packagedBackend)
    if (!isDev && !existsSync(packagedBackend)) {
      reject(new Error(`安装包缺少后端文件：${packagedBackend}`))
      return
    }
    console.log(`[electron] 启动后端: ${command}`)
    const child = spawn(command, args, {
      cwd,
      stdio: ['ignore', 'pipe', 'pipe'],
      windowsHide: true,
      env: {
        ...process.env,
        SELPA_USER_DATA_DIR: expectedDir,
        SELPA_BACKEND_PORT: String(BACKEND_PORT),
        SELPA_ELECTRON_PID: String(process.pid),
        SELPA_BROWSER_TOKEN: browserToken,
        PYINSTALLER_RESET_ENVIRONMENT: '1',
        PYTHONIOENCODING: 'utf-8',
      },
    })
    backendProcess = child
    child.stdout?.on('data', (chunk) => {
      const output = String(chunk).trimEnd()
      if (output) console.log(output)
    })
    child.stderr?.on('data', (chunk) => {
      const output = String(chunk).trimEnd()
      if (output) {
        console.error(output)
        recentBackendStderr = `${recentBackendStderr}\n${output}`.slice(-64 * 1024)
      }
    })
    child.on('error', (err) => {
      writeElectronLog(
        `[backend error] ${err.stack || err.message}${recentBackendStderr}`,
      )
      reject(new Error(`启动后端失败: ${err.message}`))
    })
    child.on('exit', (code, signal) => {
      if (!backendStopRequested && (code !== 0 || signal)) {
        console.error(`[electron] 后端异常退出: code=${code} signal=${signal || 'none'}`)
        writeElectronLog(
          `[backend exit] code=${code} signal=${signal || 'none'}${recentBackendStderr}`,
        )
      }
      if (backendProcess === child) backendProcess = null
    })
    waitForBackend(expectedDir).then(() => {
      console.log('[electron] 后端已就绪')
      resolve()
    }).catch((err) => {
      writeElectronLog(`[backend startup failed] ${String(err)}${recentBackendStderr}`)
      stopBackend()
      reject(err)
    })
  })
}

function stopBackend(): void {
  if (backendProcess && !backendProcess.killed) {
    console.log('[electron] 正在停止后端服务...')
    backendStopRequested = true
    try { if (backendProcess.pid) stopProcessTree(backendProcess.pid) } catch { /* Already exited. */ }
    backendProcess = null
  }
}

// ─── 关闭行为 / 托盘 ──────────────────────────

async function backendRequest(endpoint: string, init?: RequestInit): Promise<any> {
  const res = await fetch(`${BACKEND_URL}${endpoint}`, {
    ...init,
    headers: { ...init?.headers, Authorization: `Bearer ${browserToken}` },
  })
  const body = await res.json().catch(() => null)
  if (!res.ok) throw new Error(body?.detail || `后端请求失败（HTTP ${res.status}）`)
  return body
}

async function loadCloseAction(): Promise<CloseAction> {
  try {
    const config = await backendRequest('/api/config')
    const action = config?.ui?.closeAction
    if (action === 'ask' || action === 'quit' || action === 'tray') return action
  } catch (error) {
    writeElectronLog(`[close] 读取关闭行为配置失败: ${String(error)}`)
  }
  return 'ask'
}

async function saveCloseAction(action: CloseAction): Promise<void> {
  await backendRequest('/api/config', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ui: { closeAction: action } }),
  })
}

function quitApp(): void {
  isQuitting = true
  // app.quit() 会先触发 before-quit（停后端、销毁托盘），再关闭各窗口；
  // 窗口 close 事件看到 isQuitting 会放行，不会误弹询问框。
  app.quit()
}

function restoreWindow(): void {
  const window = mainWindow
  if (!window || window.isDestroyed()) {
    if (!isQuitting) createWindow()
    return
  }
  if (window.isMinimized()) window.restore()
  window.show()
  window.focus()
}

function handleCloseRequest(): void {
  if (isQuitting || closePromptOpen) return
  // 直接用本地缓存，点关闭零延迟。缓存由启动加载、配置修改、弹窗“记住选择”三处维护。
  if (closeAction === 'tray') {
    mainWindow?.hide()
    return
  }
  if (closeAction === 'quit') {
    quitApp()
    return
  }
  const window = mainWindow
  if (!window || window.isDestroyed()) { quitApp(); return }
  closePromptOpen = true
  // 交给渲染进程弹项目自绘的确认框，选择结果通过 window:close-choice 回传。
  window.webContents.send('window:close-request')
}

function createTray(): void {
  const candidates = isDev
    ? [path.join(__dirname, '../public/icon.ico'), path.join(__dirname, '../public/icon.png')]
    : [path.join(__dirname, '../dist/icon.ico'), path.join(__dirname, '../dist/icon.png')]
  let image = nativeImage.createEmpty()
  for (const candidate of candidates) {
    if (!existsSync(candidate)) continue
    image = nativeImage.createFromPath(candidate)
    if (!image.isEmpty()) break
  }
  if (image.isEmpty()) {
    writeElectronLog('[tray] 找不到托盘图标，跳过托盘初始化')
    return
  }
  // 源图是 256/512 大图，托盘只显示 16~32px，先缩小避免 Windows 缩放后发虚。
  const trayImage = image.resize({ width: 32, height: 32 })
  tray = new Tray(trayImage.isEmpty() ? image : trayImage)
  tray.setToolTip(isDev ? 'Selp Agent · 开发版' : 'Selp Agent')
  // 用自绘小窗口代替系统原生右键菜单，风格与应用一致且更紧凑。
  tray.on('right-click', () => showTrayMenu())
  tray.on('double-click', () => restoreWindow())
}

const TRAY_MENU_W = 132
const TRAY_MENU_H = 76

function showTrayMenu(): void {
  if (!trayMenuWindow || trayMenuWindow.isDestroyed()) {
    trayMenuWindow = new BrowserWindow({
      width: TRAY_MENU_W, height: TRAY_MENU_H,
      frame: false, resizable: false, movable: false, minimizable: false,
      maximizable: false, fullscreenable: false, skipTaskbar: true,
      transparent: true, alwaysOnTop: true, show: false,
      webPreferences: {
        preload: path.resolve(__dirname, 'preload.js'),
        contextIsolation: true, nodeIntegration: false,
      },
    })
    trayMenuWindow.on('blur', () => { trayMenuWindow?.hide() })
    if (isDev) trayMenuWindow.loadURL('http://localhost:5174/?tray-menu=1')
    else trayMenuWindow.loadFile(path.resolve(__dirname, '../dist/index.html'), { query: { 'tray-menu': '1' } })
  }
  const bounds = tray?.getBounds()
  if (!bounds) return
  const display = screen.getDisplayNearestPoint({ x: bounds.x, y: bounds.y })
  // 贴着托盘图标上方、右边缘对齐；越界时收回工作区内。
  let x = bounds.x + Math.round(bounds.width / 2) - TRAY_MENU_W / 2
  let y = bounds.y - TRAY_MENU_H - 4
  x = Math.max(display.workArea.x, Math.min(x, display.workArea.x + display.workArea.width - TRAY_MENU_W))
  y = Math.max(display.workArea.y, Math.min(y, display.workArea.y + display.workArea.height - TRAY_MENU_H))
  trayMenuWindow.setPosition(x, y)
  trayMenuWindow.show()
  trayMenuWindow.focus()
}

function hideTrayMenu(): void {
  trayMenuWindow?.hide()
}

// ─── 窗口 ────────────────────────────────────

function createWindow(): void {
  mainWindow = new BrowserWindow({
    width: 1180, height: 760, minWidth: 760, minHeight: 500,
    title: isDev ? 'Selp Agent · 开发版' : 'Selp Agent',
    icon: isDev ? path.join(__dirname, '../public/icon.png') : path.join(__dirname, '../dist/icon.png'),
    frame: false, show: false,
    webPreferences: {
      preload: path.resolve(__dirname, 'preload.js'),
      contextIsolation: true, nodeIntegration: false,
      webSecurity: !isDev,
    },
  })
  mainWindow.on('page-title-updated', event => event.preventDefault())
  mainWindow.webContents.on('context-menu', (_event, params) => {
    const window = mainWindow
    if (!window || window.isDestroyed()) return
    copyContext = {
      id: randomUUID(), x: params.x, y: params.y, text: params.selectionText,
      image: params.mediaType === 'image' && params.hasImageContents,
    }
    // 只有选中文字才弹自定义菜单（添加备注）；图片保持原生右键，Ctrl+C 可复制图片。
    if (params.selectionText && params.selectionText.trim()) {
      window.webContents.send('clipboard:context-menu', {
        id: copyContext.id, x: params.x, y: params.y,
        text: true, image: false, textValue: params.selectionText,
      })
    }
  })
  mainWindow.webContents.on('will-navigate', (event, url) => {
    event.preventDefault()
    if (/^https?:\/\//i.test(url)) mainWindow?.webContents.send('workspace:open-link', url)
  })
  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    if (/^https?:\/\//i.test(url)) mainWindow?.webContents.send('workspace:open-link', url)
    return { action: 'deny' }
  })
  browserService = new BrowserService(mainWindow, BACKEND_URL, browserToken)
  mainWindow.once('ready-to-show', () => mainWindow?.show())
  if (isDev) {
    mainWindow.loadURL('http://localhost:5174')
  } else {
    mainWindow.loadFile(path.resolve(__dirname, '../dist/index.html'))
  }
  mainWindow.on('close', (event) => {
    if (isQuitting) return
    event.preventDefault()
    void handleCloseRequest()
  })
  mainWindow.on('closed', () => { mainWindow = null })
}

// ─── IPC ─────────────────────────────────────

function setupIPC(): void {
  registerBrowserIPC(() => browserService, () => mainWindow)
  registerWorkspaceFiles(() => mainWindow)
  ipcMain.handle('clipboard:copy-context', (event, id: string, kind: 'text' | 'image') => {
    const window = mainWindow
    const context = copyContext
    if (!window || window.isDestroyed() || event.sender !== window.webContents || context?.id !== id) {
      throw new Error('复制菜单已失效，请重新右键选择')
    }
    copyContext = null
    if (kind === 'text' && context.text) clipboard.writeText(context.text)
    else if (kind === 'image' && context.image) window.webContents.copyImageAt(context.x, context.y)
    else throw new Error('没有可复制的内容')
  })
  ipcMain.handle('get:backendToken', () => browserToken)
  ipcMain.handle('get:appInfo', () => ({ isDevelopment: isDev }))
  ipcMain.handle('api:get', async (_e, endpoint: string) => {
    return backendRequest(endpoint)
  })
  ipcMain.handle('api:post', async (_e, endpoint: string, body: unknown) => {
    return backendRequest(endpoint, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    })
  })
  ipcMain.handle('api:put', async (_e, endpoint: string, body: unknown) => {
    // 通用配置页改了关闭行为时，同步本地缓存，下次点关闭立即生效。
    if (endpoint === '/api/config') {
      const action = (body as { ui?: { closeAction?: unknown } } | null)?.ui?.closeAction
      if (action === 'ask' || action === 'quit' || action === 'tray') closeAction = action
    }
    return backendRequest(endpoint, {
      method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    })
  })
  ipcMain.handle('api:delete', async (_e, endpoint: string) => {
    return backendRequest(endpoint, { method: 'DELETE' })
  })
  ipcMain.handle('api:patch', async (_e, endpoint: string, body: unknown) => {
    return backendRequest(endpoint, {
      method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    })
  })
  ipcMain.handle('get:backendUrl', () => BACKEND_URL)

  // 通用 SSE 流式代理：渲染进程（打包后为 file:// origin，直连会被 CORS 拦）
  // 通过主进程订阅后端长连接，token 留在主进程侧。仅允许 /api/ 路径。
  const streamControllers = new Map<string, AbortController>()
  ipcMain.on('api:stream:start', async (event, id: string, endpoint: string) => {
    if (typeof endpoint !== 'string' || !endpoint.startsWith('/api/')) {
      event.sender.send('api:stream:error', id, '非法的流地址')
      return
    }
    streamControllers.get(id)?.abort()
    const controller = new AbortController()
    streamControllers.set(id, controller)
    try {
      const res = await fetch(`${BACKEND_URL}${endpoint}`, {
        headers: { Authorization: `Bearer ${browserToken}`, Accept: 'text/event-stream' },
        signal: controller.signal,
      })
      if (!res.ok || !res.body) {
        event.sender.send('api:stream:error', id, `流请求失败（HTTP ${res.status}）`)
        return
      }
      const reader = res.body.getReader()
      const decoder = new TextDecoder('utf-8')
      while (true) {
        const { done, value } = await reader.read()
        if (done) break
        if (event.sender.isDestroyed()) break
        event.sender.send('api:stream:chunk', id, decoder.decode(value, { stream: true }))
      }
      event.sender.send('api:stream:end', id)
    } catch (err: any) {
      if (err?.name !== 'AbortError') {
        event.sender.send('api:stream:error', id, err?.message || '流连接中断')
      }
    } finally {
      if (streamControllers.get(id) === controller) streamControllers.delete(id)
    }
  })
  ipcMain.on('api:stream:abort', (_e, id: string) => {
    streamControllers.get(id)?.abort()
    streamControllers.delete(id)
  })

  ipcMain.handle('browser:open-external', async (_e, url: string) => {
    if (new URL(url).protocol !== 'https:') throw new Error('只允许打开 HTTPS 登录地址')
    await shell.openExternal(url)
  })
  ipcMain.handle('workspace:open-external', async (event, url: string) => {
    if (event.sender !== mainWindow?.webContents || !/^https?:\/\//i.test(url)) throw new Error('无法打开此地址')
    await shell.openExternal(url)
  })
  ipcMain.handle('workspace:open-file', async (event, filePath: string) => {
    if (event.sender !== mainWindow?.webContents || typeof filePath !== 'string' || !path.isAbsolute(filePath) || !existsSync(filePath) || !statSync(filePath).isFile()) throw new Error('文件不存在')
    const error = await shell.openPath(filePath)
    if (error) throw new Error(error)
  })
  ipcMain.handle('workspace:reveal-file', (event, filePath: string) => {
    if (event.sender !== mainWindow?.webContents || !path.isAbsolute(filePath) || !existsSync(filePath)) throw new Error('文件不存在')
    shell.showItemInFolder(filePath)
  })
  ipcMain.on('log:error', (_event, message: unknown) => {
    const text = typeof message === 'string' ? message.slice(0, 16 * 1024) : String(message)
    writeElectronLog(`[renderer error] ${text}`)
  })
  // 完成与失败共用一个通知出口，只有标题/正文不同；两者都遵循“用户正在看就不弹”。
  const showTaskResultNotification = (
    event: Electron.IpcMainEvent,
    payload: { sessionId?: unknown; title?: unknown; currentTaskVisible?: unknown },
    kind: 'completed' | 'error',
  ) => {
    const window = mainWindow
    if (!window || window.isDestroyed() || event.sender !== window.webContents || !Notification.isSupported()) return
    if (typeof payload?.sessionId !== 'string' || !payload.sessionId || payload.sessionId.length > 128) return
    if (window.isFocused() && payload.currentTaskVisible === true) return

    const sessionId = payload.sessionId
    const title = typeof payload.title === 'string' ? payload.title.slice(0, 160) : ''
    const failed = kind === 'error'
    const notification = new Notification({
      title: failed ? 'Selp Agent · 任务失败' : 'Selp Agent · 任务已完成',
      body: title || (failed ? '会话任务执行失败' : '会话任务已完成'),
    })
    activeNotifications.add(notification)
    notification.on('click', () => {
      const target = mainWindow
      if (!target || target.isDestroyed()) return
      if (target.isMinimized()) target.restore()
      target.show()
      target.focus()
      target.webContents.send('notification:open-session', sessionId)
    })
    notification.on('close', () => activeNotifications.delete(notification))
    notification.on('failed', (_notificationEvent, error) => {
      activeNotifications.delete(notification)
      writeElectronLog(`[notification failed] ${error}`)
    })
    try {
      notification.show()
    } catch (error) {
      activeNotifications.delete(notification)
      writeElectronLog(`[notification failed] ${String(error)}`)
    }
  }
  ipcMain.on('notification:task-completed', (event, payload) => showTaskResultNotification(event, payload, 'completed'))
  ipcMain.on('notification:task-failed', (event, payload) => showTaskResultNotification(event, payload, 'error'))
  ipcMain.on('notification:input-required', (event, payload: { sessionId?: unknown; title?: unknown; sessionTitle?: unknown }) => {
    const window = mainWindow
    if (!window || window.isDestroyed() || event.sender !== window.webContents || !Notification.isSupported()) return
    if (typeof payload?.sessionId !== 'string' || !payload.sessionId || payload.sessionId.length > 128) return

    const sessionId = payload.sessionId
    const title = typeof payload.title === 'string' ? payload.title.slice(0, 160) : ''
    const sessionTitle = typeof payload.sessionTitle === 'string' ? payload.sessionTitle.slice(0, 80) : ''
    const notification = new Notification({
      title: 'Selp Agent · 需要你填写',
      body: sessionTitle ? `${sessionTitle}\n${title || '有一项信息等待填写'}` : title || '有一项信息等待填写',
    })
    activeNotifications.add(notification)
    notification.on('click', () => {
      const target = mainWindow
      if (!target || target.isDestroyed()) return
      if (target.isMinimized()) target.restore()
      target.show()
      target.focus()
      target.webContents.send('notification:open-session', sessionId)
    })
    notification.on('close', () => activeNotifications.delete(notification))
    notification.on('failed', (_notificationEvent, error) => {
      activeNotifications.delete(notification)
      writeElectronLog(`[notification failed] ${error}`)
    })
    try {
      notification.show()
    } catch (error) {
      activeNotifications.delete(notification)
      writeElectronLog(`[notification failed] ${String(error)}`)
    }
  })
  ipcMain.handle('window:minimize', () => mainWindow?.minimize())
  let appliedBadge: { window: BrowserWindow; key: string } | null = null
  ipcMain.handle('window:set-badge', (event, payload: { count?: unknown; image?: unknown } | null) => {
    const window = mainWindow
    if (!window || window.isDestroyed() || event.sender !== window.webContents) return
    // 任务栏角标是 Windows 专有；其它平台不处理，不留无意义调用。
    if (process.platform !== 'win32' || typeof window.setOverlayIcon !== 'function') return
    const count = typeof payload?.count === 'number' && Number.isFinite(payload.count) ? Math.floor(payload.count) : 0
    const key = count > 0 && typeof payload?.image === 'string' ? `${count}:${payload.image}` : 'clear'
    // 渲染页重载或其它调用方仍可能重复发送；同一窗口的相同角标只应用一次。
    if (appliedBadge?.window === window && appliedBadge.key === key) return
    const image = count > 0 && typeof payload?.image === 'string'
      ? nativeImage.createFromDataURL(payload.image)
      : null
    if (!image || image.isEmpty()) {
      if (appliedBadge?.window !== window || appliedBadge.key !== 'clear') window.setOverlayIcon(null, '')
      appliedBadge = { window, key: 'clear' }
      return
    }
    window.setOverlayIcon(image, `${count} 个待处理`)
    appliedBadge = { window, key }
  })
  ipcMain.handle('window:maximize', () => {
    if (mainWindow?.isMaximized()) mainWindow.unmaximize()
    else mainWindow?.maximize()
  })
  ipcMain.handle('dialog:select-directory', async () => {
    const result = await dialog.showOpenDialog({ properties: ['openDirectory'], title: '选择项目目录' })
    return result.canceled ? null : result.filePaths[0]
  })
  ipcMain.handle('dialog:save-clipboard-image', async (_event, data: ArrayBuffer | Uint8Array, mimeType: string) => {
    const allowedMime = new Set(['image/png', 'image/jpeg', 'image/webp', 'image/gif'])
    if (!allowedMime.has(mimeType)) throw new Error('不支持的图片格式')
    const bytes = data instanceof ArrayBuffer
      ? Buffer.from(data)
      : Buffer.from(data.buffer, data.byteOffset, data.byteLength)
    if (bytes.byteLength > 20 * 1024 * 1024) throw new Error('图片不能超过 20 MB')
    const extension = mimeType === 'image/jpeg' ? '.jpg' : `.${mimeType.slice('image/'.length)}`
    // 直接按内容 sha256 命名落到最终附件目录，与后端 store_image 的命名规则一致：
    // 同一张图无论粘贴几次都只有一个文件，发送时后端 store_image 命中同名文件直接复用，
    // 不再复制成第二份，也不再产生 pasted-<时间戳> 临时文件。
    const dir = path.join(runtime.dataDir, 'attachments')
    mkdirSync(dir, { recursive: true })
    // 文件名只取 sha256 前 16 位：足够唯一（64 bit），又比完整 64 位短，省模型 token。
    // 必须与后端 store_image_bytes 的截断长度一致，否则发送时命中不了同名文件。
    const digest = createHash('sha256').update(bytes).digest('hex').slice(0, 16)
    const filePath = path.join(dir, `${digest}${extension}`)
    if (!existsSync(filePath)) writeFileSync(filePath, bytes)
    return filePath
  })
  ipcMain.handle('dialog:save-clipboard-file', async (_event, data: ArrayBuffer | Uint8Array, name: string) => {
    const bytes = data instanceof ArrayBuffer
      ? Buffer.from(data)
      : Buffer.from(data.buffer, data.byteOffset, data.byteLength)
    if (bytes.byteLength > 50 * 1024 * 1024) throw new Error('文件不能超过 50 MB')
    // 只取文件名，防止剪贴板里的名字带路径把内容写到别处。
    const base = path.basename(String(name || 'pasted-file')).replace(/[<>:"/\\|?*\x00-\x1f]/g, '_').slice(-120) || 'pasted-file'
    // 与图片一致：直接落到最终附件目录，名字带 sha256 前 16 位，同内容只存一份。
    const dir = path.join(runtime.dataDir, 'attachments')
    mkdirSync(dir, { recursive: true })
    const digest = createHash('sha256').update(bytes).digest('hex').slice(0, 16)
    const extension = path.extname(base)
    const stem = extension ? base.slice(0, -extension.length) : base
    const filePath = path.join(dir, `${stem}-${digest}${extension}`)
    if (!existsSync(filePath)) writeFileSync(filePath, bytes)
    return filePath
  })
  ipcMain.handle('dialog:path-kind', async (_event, filePath: string) => {
    try {
      // 邮箱附件、压缩包内文件这类“虚拟文件”给不出真实地址，返回 null 让前端落盘一份。
      const stats = statSync(filePath)
      return stats.isDirectory() ? 'directory' : 'file'
    } catch {
      return null
    }
  })
  ipcMain.handle('dialog:read-attachment-preview', async (_event, filePath: string, fullSize = false) => {
    const extension = path.extname(filePath).toLocaleLowerCase()
    const mime = extension === '.jpg' || extension === '.jpeg' ? 'image/jpeg'
      : extension === '.webp' ? 'image/webp' : extension === '.gif' ? 'image/gif' : 'image/png'
    if (!['.png', '.jpg', '.jpeg', '.webp', '.gif'].includes(extension)) return null
    if (!existsSync(filePath) || statSync(filePath).size > 20 * 1024 * 1024) return null
    if (fullSize) return `data:${mime};base64,${readFileSync(filePath).toString('base64')}`
    const image = nativeImage.createFromPath(filePath)
    if (image.isEmpty()) return null
    const size = image.getSize()
    return image.resize({ width: Math.min(size.width, 320) }).toDataURL()
  })
  ipcMain.handle(
    'dialog:select-attachments',
    async (_event, kind: 'file' | 'directory' | 'image', defaultPath?: string) => {
      const isDirectory = kind === 'directory'
      const result = await dialog.showOpenDialog({
        title: isDirectory ? '选择目录' : kind === 'image' ? '选择图片' : '选择文件',
        defaultPath: defaultPath || undefined,
        properties: isDirectory
          ? ['openDirectory', 'multiSelections']
          : ['openFile', 'multiSelections'],
        filters: kind === 'image' ? [{ name: '图片', extensions: ['png', 'jpg', 'jpeg', 'webp', 'gif'] }] : undefined,
      })
      return result.canceled ? [] : result.filePaths
    },
  )
  ipcMain.handle('dev:open-tools', () => mainWindow?.webContents.openDevTools())
  ipcMain.handle('dev:reload', () => mainWindow?.webContents.reload())
  ipcMain.handle('window:request-close', () => { handleCloseRequest() })
  ipcMain.on('tray-menu:show-window', () => { hideTrayMenu(); restoreWindow() })
  ipcMain.on('tray-menu:quit', () => { hideTrayMenu(); quitApp() })
  ipcMain.on('window:close-choice', (_e, choice: { action: CloseAction; remember: boolean }) => {
    if (isQuitting) return
    const action = choice?.action
    if (choice?.remember && (action === 'tray' || action === 'quit')) {
      closeAction = action
      void saveCloseAction(action).catch((error) => writeElectronLog(`[close] 保存关闭行为配置失败: ${String(error)}`))
    }
    closePromptOpen = false
    if (action === 'tray') mainWindow?.hide()
    else if (action === 'quit') quitApp()
    // cancel：什么都不做，窗口保持打开
  })
}

// ─── 生命周期 ─────────────────────────────────

if (!app.requestSingleInstanceLock()) {
  app.quit()
} else if (!isDev && process.argv.includes('--quit-for-install')) {
  // No existing instance: an installer's shutdown probe must not start services.
  quitApp()
} else {
  app.on('second-instance', (_event, argv) => {
    if (!isDev && argv.includes('--quit-for-install')) {
      quitApp()
      return
    }
    if (mainWindow?.isMinimized()) mainWindow.restore()
    mainWindow?.show()
    mainWindow?.focus()
  })
  app.whenReady().then(async () => {
    if (isQuitting) return
    try { await startBackend() } catch (err) {
      if (isQuitting) return
      console.error('[electron] 后端启动失败:', err)
      dialog.showErrorBox('后端启动失败', String(err))
      app.quit(); return
    }
    if (isQuitting) return
    closeAction = await loadCloseAction()
    if (isQuitting) return
    setupIPC()
    registerBackground(path.join(runtime.dataDir, 'backgrounds'), () => mainWindow)
    createTray()
    createWindow()
    // 托盘菜单小窗口常驻（隐藏状态），不能用 getAllWindows() 判断，直接看主窗口。
    app.on('activate', () => { if (!mainWindow || mainWindow.isDestroyed()) restoreWindow() })
  })
}

// 隐藏到托盘不会触发 window-all-closed（hide 不发 close），所以这里只在真正关闭全部窗口时退出。
app.on('window-all-closed', () => { if (process.platform !== 'darwin') app.quit() })
app.on('before-quit', () => {
  isQuitting = true
  stopBackend()
  if (trayMenuWindow && !trayMenuWindow.isDestroyed()) trayMenuWindow.destroy()
  if (tray && !tray.isDestroyed()) tray.destroy()
})

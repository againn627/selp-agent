import { app, BrowserWindow, ipcMain, dialog } from 'electron'
import path from 'path'
import { existsSync } from 'fs'
import { spawn, ChildProcess } from 'child_process'

let mainWindow: BrowserWindow | null = null
let backendProcess: ChildProcess | null = null

const BACKEND_PORT = Number.parseInt(process.env.SELPA_BACKEND_PORT || '6790', 10)
const BACKEND_URL = `http://127.0.0.1:${BACKEND_PORT}`
const isDev = process.env.NODE_ENV === 'development' || !app.isPackaged

app.commandLine.appendSwitch('log-level', '3')

// ─── 后端进程管理 ─────────────────────────────

interface BackendHealth {
  status?: string
  user_data_dir?: string
}

function expectedUserDataDir(): string {
  return path.resolve(process.env.SELPA_USER_DATA_DIR || path.join(app.getPath('home'), '.selp-agent'))
}

function isSamePath(left: string | undefined, right: string): boolean {
  if (!left) return false
  const normalize = (value: string) => path.resolve(value).replace(/[\\/]+$/, '').toLocaleLowerCase()
  return normalize(left) === normalize(right)
}

async function probeBackend(): Promise<BackendHealth | null> {
  try {
    const res = await fetch(`${BACKEND_URL}/api/health`)
    if (!res.ok) return null
    return await res.json() as BackendHealth
  } catch {
    return null
  }
}

async function waitForBackend(expectedDir: string, maxSeconds = 30): Promise<void> {
  const start = Date.now()
  return new Promise((resolve, reject) => {
    const interval = setInterval(async () => {
      const health = await probeBackend()
      if (health?.status === 'ok') {
        clearInterval(interval)
        if (isSamePath(health.user_data_dir, expectedDir)) resolve()
        else reject(new Error(`端口 ${BACKEND_PORT} 上的后端使用了其他用户数据目录：${health.user_data_dir || '未知'}`))
      } else if (Date.now() - start > maxSeconds * 1000) {
        clearInterval(interval)
        reject(new Error(`后端服务 ${maxSeconds} 秒内未就绪`))
      }
    }, 500)
  })
}

async function startBackend(): Promise<void> {
  const expectedDir = expectedUserDataDir()
  const existing = await probeBackend()
  if (existing?.status === 'ok') {
    if (!isSamePath(existing.user_data_dir, expectedDir)) {
      throw new Error(`端口 ${BACKEND_PORT} 已被另一套 Selp Agent 后端占用，其用户数据目录为：${existing.user_data_dir || '未知'}`)
    }
    console.log(`[electron] 复用已有后端: ${expectedDir}`)
    return
  }

  return new Promise((resolve, reject) => {
    const packagedBackend = path.join(process.resourcesPath, 'backend', 'selp-agent-backend.exe')
    const command = isDev ? (process.env.SELPA_PYTHON_PATH || 'python') : packagedBackend
    const args = isDev ? ['-m', 'selp_agent.server'] : []
    const cwd = isDev ? app.getAppPath() : path.dirname(packagedBackend)
    if (!isDev && !existsSync(packagedBackend)) {
      reject(new Error(`安装包缺少后端文件：${packagedBackend}`))
      return
    }
    console.log(`[electron] 启动后端: ${command}`)
    backendProcess = spawn(command, args, {
      cwd,
      stdio: 'inherit',
      windowsHide: true,
      env: {
        ...process.env,
        SELPA_USER_DATA_DIR: expectedDir,
        PYTHONIOENCODING: 'utf-8',
      },
    })
    backendProcess.on('error', (err) => reject(new Error(`启动后端失败: ${err.message}`)))
    backendProcess.on('exit', (code) => {
      if (code !== 0 && code !== null) console.error(`[electron] 后端异常退出: ${code}`)
      backendProcess = null
    })
    waitForBackend(expectedDir).then(() => { console.log('[electron] 后端已就绪'); resolve() }).catch(reject)
  })
}

function stopBackend(): void {
  if (backendProcess && !backendProcess.killed) {
    console.log('[electron] 正在停止后端服务...')
    backendProcess.kill('SIGTERM')
    backendProcess = null
  }
}

// ─── 窗口 ────────────────────────────────────

function createWindow(): void {
  mainWindow = new BrowserWindow({
    width: 1020, height: 680, minWidth: 680, minHeight: 400,
    title: 'Selp Agent',
    icon: isDev ? path.join(__dirname, '../public/icon.png') : path.join(__dirname, '../dist/icon.png'),
    frame: false, show: false,
    webPreferences: {
      preload: path.resolve(__dirname, 'preload.js'),
      contextIsolation: true, nodeIntegration: false,
      webSecurity: !isDev,
    },
  })
  mainWindow.once('ready-to-show', () => mainWindow?.show())
  if (isDev) {
    mainWindow.loadURL('http://localhost:5174')
  } else {
    mainWindow.loadFile(path.resolve(__dirname, '../dist/index.html'))
  }
  mainWindow.on('closed', () => { mainWindow = null })
}

// ─── IPC ─────────────────────────────────────

function setupIPC(): void {
  ipcMain.handle('api:get', async (_e, endpoint: string) => {
    const res = await fetch(`${BACKEND_URL}${endpoint}`)
    return res.json()
  })
  ipcMain.handle('api:post', async (_e, endpoint: string, body: unknown) => {
    const res = await fetch(`${BACKEND_URL}${endpoint}`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    })
    return res.json()
  })
  ipcMain.handle('api:put', async (_e, endpoint: string, body: unknown) => {
    const res = await fetch(`${BACKEND_URL}${endpoint}`, {
      method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    })
    return res.json()
  })
  ipcMain.handle('api:delete', async (_e, endpoint: string) => {
    const res = await fetch(`${BACKEND_URL}${endpoint}`, { method: 'DELETE' })
    return res.json()
  })
  ipcMain.handle('api:patch', async (_e, endpoint: string, body: unknown) => {
    const res = await fetch(`${BACKEND_URL}${endpoint}`, {
      method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    })
    return res.json()
  })
  ipcMain.handle('get:backendUrl', () => BACKEND_URL)
  ipcMain.handle('window:minimize', () => mainWindow?.minimize())
  ipcMain.handle('window:maximize', () => {
    if (mainWindow?.isMaximized()) mainWindow.unmaximize()
    else mainWindow?.maximize()
  })
  ipcMain.handle('window:close', () => mainWindow?.close())
  ipcMain.handle('dialog:select-directory', async () => {
    const result = await dialog.showOpenDialog({ properties: ['openDirectory'], title: '选择项目目录' })
    return result.canceled ? null : result.filePaths[0]
  })
  ipcMain.handle('dev:open-tools', () => mainWindow?.webContents.openDevTools())
  ipcMain.handle('dev:reload', () => mainWindow?.webContents.reload())
}

// ─── 生命周期 ─────────────────────────────────

app.whenReady().then(async () => {
  try { await startBackend() } catch (err) {
    console.error('[electron] 后端启动失败:', err)
    dialog.showErrorBox('后端启动失败', String(err))
    app.quit(); return
  }
  setupIPC()
  createWindow()
  app.on('activate', () => { if (BrowserWindow.getAllWindows().length === 0) createWindow() })
})

app.on('window-all-closed', () => { if (process.platform !== 'darwin') app.quit() })
app.on('before-quit', () => stopBackend())

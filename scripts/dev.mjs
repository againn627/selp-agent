import { spawn } from 'node:child_process'
import { existsSync, readFileSync } from 'node:fs'
import path from 'node:path'
import process from 'node:process'
import { fileURLToPath } from 'node:url'

const projectRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')

function loadDevEnv() {
  const envPath = path.join(projectRoot, '.env')
  if (!existsSync(envPath)) {
    console.warn('[dev] 未找到 .env，开发后端将使用 PATH 中的 python。请参考 .env.example 配置 SELPA_PYTHON_PATH。')
    return
  }
  for (const rawLine of readFileSync(envPath, 'utf8').split(/\r?\n/)) {
    const line = rawLine.trim()
    if (!line || line.startsWith('#')) continue
    const match = line.match(/^([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$/)
    if (!match || process.env[match[1]]) continue
    let value = match[2].trim()
    if ((value.startsWith('"') && value.endsWith('"')) || (value.startsWith("'") && value.endsWith("'"))) {
      value = value.slice(1, -1)
    }
    process.env[match[1]] = value
  }
  if (!process.env.SELPA_PYTHON_PATH) {
    console.warn('[dev] .env 未配置 SELPA_PYTHON_PATH，开发后端将使用 PATH 中的 python。')
  }
}

loadDevEnv()

function quoteForCmd(value) {
  return `"${value.replaceAll('"', '""')}"`
}

const viteCli = path.join(projectRoot, 'node_modules', 'vite', 'bin', 'vite.js')
const viteArgs = [viteCli, ...process.argv.slice(2)]
const isWindows = process.platform === 'win32'
const command = isWindows
  ? `chcp 65001>nul && ${quoteForCmd(process.execPath)} ${viteArgs.map(quoteForCmd).join(' ')}`
  : process.execPath
const args = isWindows ? [] : viteArgs

// Keep Vite, Electron, and Python under the same UTF-8 Windows console session.
const child = spawn(command, args, {
  cwd: projectRoot,
  stdio: 'inherit',
  shell: isWindows,
  env: {
    ...process.env,
    NODE_ENV: 'development',
    PYTHONIOENCODING: 'utf-8',
    PYTHONUTF8: '1',
  },
})

child.on('error', (error) => {
  console.error(`[dev] Failed to start Vite: ${error.message}`)
  process.exitCode = 1
})

child.on('exit', (code, signal) => {
  if (signal) {
    process.kill(process.pid, signal)
    return
  }
  process.exitCode = code ?? 1
})

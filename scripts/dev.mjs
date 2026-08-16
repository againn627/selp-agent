import { spawn } from 'node:child_process'
import path from 'node:path'
import process from 'node:process'
import { fileURLToPath } from 'node:url'

const projectRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')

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

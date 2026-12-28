import { createHash } from 'node:crypto'
import { createReadStream } from 'node:fs'
import { cp, mkdir, open, readFile, readdir, rm, stat, writeFile } from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { patchInstallerTemplates } from './installer-templates.mjs'

const projectRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const electronDir = path.join(projectRoot, 'node_modules', 'electron')
const { version } = JSON.parse(await readFile(path.join(electronDir, 'package.json'), 'utf8'))

async function localElectron() {
  const dist = path.join(electronDir, 'dist')
  try {
    const installed = (await readFile(path.join(dist, 'version'), 'utf8')).trim().replace(/^v/, '')
    if (installed === version) {
      for (const file of ['resources.pak', 'icudtl.dat', 'locales/en-US.pak', 'LICENSE']) {
        if (!(await stat(path.join(dist, file))).size) throw new Error(file)
      }
      // 同版本的 ARM64、ia32 发行包不能用于 x64 安装包。
      const exe = await open(path.join(dist, 'electron.exe'))
      try {
        const header = Buffer.alloc(4096)
        await exe.read(header)
        const pe = header.readUInt32LE(0x3c)
        if (header.readUInt32LE(pe) === 0x4550 && header.readUInt16LE(pe + 4) === 0x8664) return dist
      } finally {
        await exe.close()
      }
    }
  } catch (error) {
    console.log('Electron dist unavailable:', error.message)
  }

  // Electron 下载缓存会按镜像 URL 分目录，切换镜像后仍可按发行版校验和复用。
  const name = `electron-v${version}-win32-x64.zip`
  const checksums = JSON.parse(await readFile(path.join(electronDir, 'checksums.json'), 'utf8'))
  const locations = [path.join(projectRoot, '.packaging')]
  const cache = process.env.electron_config_cache ||
    (process.env.LOCALAPPDATA && path.join(process.env.LOCALAPPDATA, 'electron', 'Cache'))
  if (cache) {
    locations.push(cache)
    const dirs = await readdir(cache, { withFileTypes: true }).catch(() => [])
    for (const dir of dirs) if (dir.isDirectory()) locations.push(path.join(cache, dir.name))
  }
  for (const dir of locations) {
    const zip = path.join(dir, name)
    if (!(await stat(zip).catch(() => null))?.isFile()) continue
    const sha = createHash('sha256')
    for await (const chunk of createReadStream(zip)) sha.update(chunk)
    if (sha.digest('hex') === checksums[name]) return zip
    console.warn('Ignoring invalid Electron zip:', zip)
  }
  return null
}

await patchInstallerTemplates(projectRoot)
const appDir = path.join(projectRoot, '.packaging', 'app')

await rm(appDir, { recursive: true, force: true })
await mkdir(appDir, { recursive: true })
await Promise.all([
  cp(path.join(projectRoot, 'dist'), path.join(appDir, 'dist'), { recursive: true }),
  cp(path.join(projectRoot, 'dist-electron'), path.join(appDir, 'dist-electron'), { recursive: true }),
])

const sourcePackage = JSON.parse(await readFile(path.join(projectRoot, 'package.json'), 'utf8'))
const appPackage = {
  name: sourcePackage.name,
  version: sourcePackage.version,
  description: sourcePackage.description,
  author: sourcePackage.author,
  main: sourcePackage.main,
}
await writeFile(
  path.join(appDir, 'package.json'),
  `${JSON.stringify(appPackage, null, 2)}\n`,
  'utf8',
)

console.log(`Prepared isolated Electron app: ${appDir}`)

if (process.argv.includes('--pack')) {
  const runtimes = path.join(projectRoot, 'dist-backend', 'selp-agent-backend', '_internal', 'runtimes')
  const files = await readdir(runtimes).catch(() => [])
  for (const prefix of ['PowerShell-', 'node-v', 'python-', 'pip-', '9b5ad71b2ce5302211f9c61530b329a4922fc6a4']) {
    if (!files.some(name => name.startsWith(prefix))) throw new Error('Missing runtime assets. Run npm run build:backend first.')
  }

  for (const key of Object.keys(process.env)) {
    if (/^(?:(?:http|https|all)_proxy|npm_config_(?:https?_)?proxy|electron_get_use_proxy|global_agent_https?_proxy|node_use_env_proxy)$/i.test(key)) {
      delete process.env[key]
    }
  }
  process.env.NO_PROXY = '*'
  const electronDist = await localElectron()
  console.log('Electron', version, electronDist ?? 'not found locally, using electron-builder download')
  const { build, Platform, Arch } = await import('electron-builder')
  await build({
    projectDir: projectRoot,
    targets: Platform.WINDOWS.createTarget('nsis', Arch.x64),
    config: { electronVersion: version, ...(electronDist && { electronDist }) },
  })
}

import { cp, mkdir, readFile, rm, writeFile } from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const projectRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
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

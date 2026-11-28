import { cp, mkdir, readFile, rm, writeFile } from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { patchInstallerTemplates } from './installer-templates.mjs'

const projectRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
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

// ---------------------------------------------------------------------------
// Patch electron-builder (app-builder-lib) to tolerate transient AV file locks.
//
// On this machine, Tencent PC Manager (QQPCRTP) and Sangfor aTrust scan newly
// written executables, which intermittently holds locks that make Node's
// rename/open fail with EPERM/UNKNOWN. The locks are transient, so retrying
// the same operation after a short delay succeeds. We patch:
//   1. extractArchive's rename of `win-unpacked.tmp` -> `win-unpacked`
//   2. addWinAsarIntegrity's readFile/writeFile of the packed .exe
// ---------------------------------------------------------------------------

const retries = 30
const minTimeout = 300
const maxTimeout = 5000
const retryOpts = JSON.stringify({ retries, minTimeout, maxTimeout })

const patchFile = async (relPath, replacements) => {
  const filePath = path.join(projectRoot, 'node_modules', relPath)
  let code = await readFile(filePath, 'utf8')
  let applied = false
  let alreadyPatched = false
  for (const [needle, replacement] of replacements) {
    if (code.includes(replacement)) {
      alreadyPatched = true
      continue
    }
    if (code.includes(needle)) {
      code = code.split(needle).join(replacement)
      applied = true
    }
  }
  if (!applied && !alreadyPatched) {
    throw new Error(`electron-builder patch: no pattern matched in ${relPath} (upstream changed?)`)
  }
  if (applied) {
    await writeFile(filePath, code, 'utf8')
    console.log(`Patched ${relPath} (transient AV lock retries)`)
  } else {
    console.log(`Patch already applied: ${relPath}`)
  }
}

const retryLoop = (call) =>
  `(async () => { for (let r = 0; ; r++) { try { return await ${call}; } catch (e) { ` +
  `if (r >= ${retries} || (e.code !== "EPERM" && e.code !== "EACCES" && e.code !== "EBUSY" && e.code !== "UNKNOWN")) throw e; ` +
  `await new Promise(r2 => setTimeout(r2, Math.min(${maxTimeout}, ${minTimeout} * 2 ** r))); } } })()`

await patchFile('app-builder-lib/out/util/electronGet.js', [
  [
    `await fs.rename(tmpDir, dir);`,
    `await ${retryLoop('fs.rename(tmpDir, dir)')};`,
  ],
  // revert an earlier, broken patch that used proper-lockfile.withRetry
  [
    `await require("proper-lockfile").withRetry(() => fs.rename(tmpDir, dir), ${retryOpts}, "rename-extract-dir");`,
    `await ${retryLoop('fs.rename(tmpDir, dir)')};`,
  ],
])

await patchFile('app-builder-lib/out/electron/electronWin.js', [
  [
    `const buffer = await (0, promises_1.readFile)(executablePath);`,
    `const buffer = await ${retryLoop('(0, promises_1.readFile)(executablePath)')};`,
  ],
  [
    `await (0, promises_1.writeFile)(executablePath, Buffer.from(executable.generate()));`,
    `await ${retryLoop('(0, promises_1.writeFile)(executablePath, Buffer.from(executable.generate()))')};`,
  ],
  // revert earlier, broken patches that used proper-lockfile.withRetry
  [
    `const buffer = await require("proper-lockfile").withRetry(() => (0, promises_1.readFile)(executablePath), ${retryOpts}, "read-exe-asar-integrity");`,
    `const buffer = await ${retryLoop('(0, promises_1.readFile)(executablePath)')};`,
  ],
  [
    `await require("proper-lockfile").withRetry(() => (0, promises_1.writeFile)(executablePath, Buffer.from(executable.generate())), ${retryOpts}, "write-exe-asar-integrity");`,
    `await ${retryLoop('(0, promises_1.writeFile)(executablePath, Buffer.from(executable.generate()))')};`,
  ],
])

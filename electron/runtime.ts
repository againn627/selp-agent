import path from 'node:path'

export function resolveRuntime(packaged: boolean, appPath: string, homePath: string) {
  const mode = packaged ? 'installed' : 'development'
  const dataDir = path.resolve(packaged ? path.join(homePath, '.selp-agent') : path.join(appPath, '.selp-agent-data'))
  const backendPort = packaged ? 6790 : 6791
  return { mode, dataDir, backendPort, backendUrl: `http://127.0.0.1:${backendPort}` } as const
}

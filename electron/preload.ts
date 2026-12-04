import { contextBridge, ipcRenderer, webUtils } from 'electron'

contextBridge.exposeInMainWorld('electronAPI', {
  apiGet: (endpoint: string) => ipcRenderer.invoke('api:get', endpoint),
  apiPost: (endpoint: string, body: unknown) => ipcRenderer.invoke('api:post', endpoint, body),
  apiPut: (endpoint: string, body: unknown) => ipcRenderer.invoke('api:put', endpoint, body),
  apiDelete: (endpoint: string) => ipcRenderer.invoke('api:delete', endpoint),
  apiPatch: (endpoint: string, body: unknown) => ipcRenderer.invoke('api:patch', endpoint, body),
  apiStream: (id: string, endpoint: string, callbacks: {
    onChunk: (text: string) => void
    onEnd: () => void
    onError: (message: string) => void
  }) => {
    const chunk = (_e: unknown, streamId: string, text: string) => { if (streamId === id) callbacks.onChunk(text) }
    const end = (_e: unknown, streamId: string) => { if (streamId === id) callbacks.onEnd() }
    const error = (_e: unknown, streamId: string, message: string) => { if (streamId === id) callbacks.onError(message) }
    ipcRenderer.on('api:stream:chunk', chunk)
    ipcRenderer.on('api:stream:end', end)
    ipcRenderer.on('api:stream:error', error)
    ipcRenderer.send('api:stream:start', id, endpoint)
    return () => {
      ipcRenderer.removeListener('api:stream:chunk', chunk)
      ipcRenderer.removeListener('api:stream:end', end)
      ipcRenderer.removeListener('api:stream:error', error)
      ipcRenderer.send('api:stream:abort', id)
    }
  },
  getBackendToken: () => ipcRenderer.invoke('get:backendToken'),
  getAppInfo: () => ipcRenderer.invoke('get:appInfo'),
  browserState: () => ipcRenderer.invoke('browser:state'),
  browserLayout: (bounds: unknown, tabId?: string, preview?: unknown) => ipcRenderer.invoke('browser:layout', bounds, tabId, preview),
  browserCommand: (tool: string, args: unknown, projectId: string, sessionId: string) => ipcRenderer.invoke('browser:command', tool, args, projectId, sessionId),
  browserControl: (action: string, sessionId?: string) => ipcRenderer.invoke('browser:control', action, sessionId),
  onBrowserState: (callback: (state: unknown) => void) => {
    const listener = (_event: unknown, state: unknown) => callback(state)
    ipcRenderer.on('browser:state', listener)
    return () => ipcRenderer.removeListener('browser:state', listener)
  },
  onBrowserZoom: (callback: (zoom: import('../shared/browserViewport').BrowserPreviewZoom) => void) => {
    const listener = (_event: Electron.IpcRendererEvent, zoom: import('../shared/browserViewport').BrowserPreviewZoom) => callback(zoom)
    ipcRenderer.on('browser:zoom', listener)
    return () => ipcRenderer.removeListener('browser:zoom', listener)
  },
  onBrowserPan: (callback: (pan: import('../shared/browserViewport').BrowserPreviewPan) => void) => {
    const listener = (_event: Electron.IpcRendererEvent, pan: import('../shared/browserViewport').BrowserPreviewPan) => callback(pan)
    ipcRenderer.on('browser:pan', listener)
    return () => ipcRenderer.removeListener('browser:pan', listener)
  },
  getBackendUrl: () => ipcRenderer.invoke('get:backendUrl'),
  openExternal: (url: string) => ipcRenderer.invoke('browser:open-external', url),
  openWorkspaceExternal: (url: string) => ipcRenderer.invoke('workspace:open-external', url),
  openWorkspaceFile: (path: string) => ipcRenderer.invoke('workspace:open-file', path),
  revealWorkspaceFile: (path: string) => ipcRenderer.invoke('workspace:reveal-file', path),
  onCopyContextMenu: (callback: (menu: unknown) => void) => {
    const listener = (_event: Electron.IpcRendererEvent, menu: unknown) => callback(menu)
    ipcRenderer.on('clipboard:context-menu', listener)
    return () => ipcRenderer.removeListener('clipboard:context-menu', listener)
  },
  copyContext: (id: string, kind: 'text' | 'image') => ipcRenderer.invoke('clipboard:copy-context', id, kind),
  readWorkspaceFile: (path: string) => ipcRenderer.invoke('workspace:read-file', path),
  onWorkspaceLink: (callback: (url: string) => void) => {
    const listener = (_event: Electron.IpcRendererEvent, url: string) => callback(url)
    ipcRenderer.on('workspace:open-link', listener)
    return () => ipcRenderer.removeListener('workspace:open-link', listener)
  },
  logError: (message: string) => ipcRenderer.send('log:error', message),
  notifyTaskCompleted: (sessionId: string, title: string, currentTaskVisible: boolean) => (
    ipcRenderer.send('notification:task-completed', { sessionId, title, currentTaskVisible })
  ),
  notifyTaskFailed: (sessionId: string, title: string, currentTaskVisible: boolean) => (
    ipcRenderer.send('notification:task-failed', { sessionId, title, currentTaskVisible })
  ),
  onTaskNotificationClick: (callback: (sessionId: string) => void) => {
    const listener = (_event: Electron.IpcRendererEvent, sessionId: string) => callback(sessionId)
    ipcRenderer.on('notification:open-session', listener)
    return () => ipcRenderer.removeListener('notification:open-session', listener)
  },
  notifyInputRequired: (sessionId: string, title: string, sessionTitle: string) => (
    ipcRenderer.send('notification:input-required', { sessionId, title, sessionTitle })
  ),
  trayShowWindow: () => ipcRenderer.send('tray-menu:show-window'),
  trayQuit: () => ipcRenderer.send('tray-menu:quit'),
  minimizeWindow: () => ipcRenderer.invoke('window:minimize'),
  maximizeWindow: () => ipcRenderer.invoke('window:maximize'),
  closeWindow: () => ipcRenderer.invoke('window:request-close'),
  onCloseRequest: (callback: () => void) => {
    const listener = () => callback()
    ipcRenderer.on('window:close-request', listener)
    return () => ipcRenderer.removeListener('window:close-request', listener)
  },
  submitCloseChoice: (action: 'ask' | 'quit' | 'tray', remember: boolean) => {
    ipcRenderer.send('window:close-choice', { action, remember })
  },
  setTaskBadge: (payload: { count: number; image: string } | null) => ipcRenderer.invoke('window:set-badge', payload),
  selectDirectory: () => ipcRenderer.invoke('dialog:select-directory'),
  selectAttachments: (kind: 'file' | 'directory' | 'image', defaultPath?: string) => (
    ipcRenderer.invoke('dialog:select-attachments', kind, defaultPath)
  ),
  saveClipboardImage: (data: ArrayBuffer, mimeType: string) => ipcRenderer.invoke('dialog:save-clipboard-image', data, mimeType),
  /** 剪贴板里的文件在磁盘上已有真实路径时直接用它，不复制一份。 */
  getPathForFile: (file: File) => {
    try {
      return webUtils.getPathForFile(file)
    } catch {
      return ''
    }
  },
  /** 没有真实路径（例如从压缩包、远程复制）时，把内容落盘成附件。 */
  saveClipboardFile: (data: ArrayBuffer, name: string) => ipcRenderer.invoke('dialog:save-clipboard-file', data, name),
  /** 剪贴板里粘进来的路径可能是目录，按实际类型标记，图标和给模型的说法才对。 */
  pathKind: (path: string) => ipcRenderer.invoke('dialog:path-kind', path),
  readAttachmentPreview: (path: string, fullSize = false) => ipcRenderer.invoke('dialog:read-attachment-preview', path, fullSize),
  openDevTools: () => ipcRenderer.invoke('dev:open-tools'),
  reload: () => ipcRenderer.invoke('dev:reload'),
  selectBackground: () => ipcRenderer.invoke('background:select'),
  removeBackground: (name: string) => ipcRenderer.invoke('background:remove', name),
})

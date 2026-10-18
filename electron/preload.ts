import { contextBridge, ipcRenderer } from 'electron'

contextBridge.exposeInMainWorld('electronAPI', {
  apiGet: (endpoint: string) => ipcRenderer.invoke('api:get', endpoint),
  apiPost: (endpoint: string, body: unknown) => ipcRenderer.invoke('api:post', endpoint, body),
  apiPut: (endpoint: string, body: unknown) => ipcRenderer.invoke('api:put', endpoint, body),
  apiDelete: (endpoint: string) => ipcRenderer.invoke('api:delete', endpoint),
  apiPatch: (endpoint: string, body: unknown) => ipcRenderer.invoke('api:patch', endpoint, body),
  getBackendUrl: () => ipcRenderer.invoke('get:backendUrl'),
  openExternal: (url: string) => ipcRenderer.invoke('browser:open-external', url),
  logError: (message: string) => ipcRenderer.send('log:error', message),
  notifyTaskCompleted: (sessionId: string, title: string, currentTaskVisible: boolean) => (
    ipcRenderer.send('notification:task-completed', { sessionId, title, currentTaskVisible })
  ),
  onTaskNotificationClick: (callback: (sessionId: string) => void) => {
    const listener = (_event: Electron.IpcRendererEvent, sessionId: string) => callback(sessionId)
    ipcRenderer.on('notification:open-session', listener)
    return () => ipcRenderer.removeListener('notification:open-session', listener)
  },
  minimizeWindow: () => ipcRenderer.invoke('window:minimize'),
  maximizeWindow: () => ipcRenderer.invoke('window:maximize'),
  closeWindow: () => ipcRenderer.invoke('window:close'),
  selectDirectory: () => ipcRenderer.invoke('dialog:select-directory'),
  selectAttachments: (kind: 'file' | 'directory' | 'image', defaultPath?: string) => (
    ipcRenderer.invoke('dialog:select-attachments', kind, defaultPath)
  ),
  saveClipboardImage: (data: ArrayBuffer, mimeType: string) => ipcRenderer.invoke('dialog:save-clipboard-image', data, mimeType),
  readAttachmentPreview: (path: string) => ipcRenderer.invoke('dialog:read-attachment-preview', path),
  openDevTools: () => ipcRenderer.invoke('dev:open-tools'),
  reload: () => ipcRenderer.invoke('dev:reload'),
})

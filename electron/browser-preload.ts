import { ipcRenderer } from 'electron'
import { installPreviewPan, type PreviewPanState } from '../shared/previewPan'

// 仅发送预览手势，不向网页暴露主窗口的 Electron API。
let state: PreviewPanState = { outsideX: true, outsideY: true, scale: 1 }
ipcRenderer.on('browser:pan-state', (_event, next: PreviewPanState) => { state = next })
installPreviewPan(gesture => ipcRenderer.send('browser:pan-gesture', gesture), window, () => state)

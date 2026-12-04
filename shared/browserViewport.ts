export interface ViewportSize { width: number; height: number }
export type PreviewPreset = 'auto' | 'desktop' | 'mobile'
export interface BrowserPreviewLayout { viewport: ViewportSize; scale: number; offset: { x: number; y: number } }
export interface BrowserPreviewZoom { tabId: string; direction: 'in' | 'out' | 'reset' }
export interface BrowserPreviewPan { tabId: string; gesture: import('./previewPan').PreviewPanGesture }
export interface PreviewBounds extends ViewportSize { x: number; y: number }

export const DESKTOP_VIEWPORT: ViewportSize = { width: 1440, height: 900 }
export const MOBILE_VIEWPORT: ViewportSize = { width: 390, height: 844 }

export function previewViewport(preset: PreviewPreset, available: ViewportSize): ViewportSize {
  return preset === 'desktop' ? { ...DESKTOP_VIEWPORT } : preset === 'mobile' ? { ...MOBILE_VIEWPORT } : {
    width: Math.max(1, Math.round(available.width)), height: Math.max(1, Math.round(available.height)),
  }
}

/** Native views must stay inside the visible panel throughout its width animation. */
export function clippedPreviewBounds(area: PreviewBounds, panel: PreviewBounds): PreviewBounds | null {
  const x = Math.max(area.x, panel.x)
  const y = Math.max(area.y, panel.y)
  const right = Math.min(area.x + area.width, panel.x + panel.width)
  const bottom = Math.min(area.y + area.height, panel.y + panel.height)
  return right > x && bottom > y ? { x, y, width: right - x, height: bottom - y } : null
}

export function previewScale(viewport: ViewportSize, available: ViewportSize): number {
  return Math.min(1, available.width / viewport.width, available.height / viewport.height)
}

/** Keep the same page coordinate under the zoom anchor, allowing centered previews. */
export function previewZoomOffset(length: number, available: number, scale: number, next: number, scroll: number, anchor: number) {
  const oldSize = Math.max(available, length * scale)
  const newSize = Math.max(available, length * next)
  const coordinate = (scroll + anchor - (oldSize - length * scale) / 2) / scale
  return Math.max(0, Math.min(newSize - available, coordinate * next + (newSize - length * next) / 2 - anchor))
}

/**
 * 任务栏角标：把“未查看的已完成任务数”画成 Windows 任务栏图标右下角的数字。
 *
 * 主进程只负责 setOverlayIcon，绘制放在渲染层，这样能直接用 canvas 出图，
 * 不必在主进程里手工拼像素。
 */

const SIZE = 64
const cache = new Map<string, string | null>()

/** 待填写用橙色，与已完成（红）一眼分开。 */
export type TaskBadgeKind = 'completed' | 'input'

function draw(text: string, kind: TaskBadgeKind): string | null {
  const canvas = document.createElement('canvas')
  canvas.width = SIZE
  canvas.height = SIZE
  const ctx = canvas.getContext('2d')
  if (!ctx) return null
  const center = SIZE / 2
  ctx.beginPath()
  ctx.arc(center, center, center - 4, 0, Math.PI * 2)
  ctx.fillStyle = kind === 'input' ? '#d9861b' : '#d93b46'
  ctx.fill()
  // 浅色/深色任务栏上都要看得清，红底外加一圈白描边。
  ctx.lineWidth = 4
  ctx.strokeStyle = '#ffffff'
  ctx.stroke()
  ctx.fillStyle = '#ffffff'
  ctx.font = `700 ${text.length > 1 ? 28 : 40}px 'Segoe UI', 'Microsoft YaHei', sans-serif`
  ctx.textAlign = 'center'
  ctx.textBaseline = 'middle'
  ctx.fillText(text, center, center + 1)
  return canvas.toDataURL('image/png')
}

/** 角标只有 16px 左右，两位数挤不下，10 个以上统一显示 9+。 */
export function taskBadgeText(count: number): string {
  return count > 9 ? '9+' : String(count)
}

function badgeImage(count: number, kind: TaskBadgeKind): string | null {
  const text = taskBadgeText(count)
  const key = `${kind}:${text}`
  if (cache.has(key)) return cache.get(key) ?? null
  const image = draw(text, kind)
  cache.set(key, image)
  return image
}

/** count <= 0 表示清除角标。 */
export function applyTaskBadge(count: number, kind: TaskBadgeKind = 'completed'): void {
  const api = window.electronAPI
  if (!api?.setTaskBadge) return
  const image = count > 0 ? badgeImage(count, kind) : null
  void api.setTaskBadge(image ? { count, image } : null).catch(() => undefined)
}
/** Pixels per second, eased near the edge; independent of native dragover frequency. */
export function sidebarDragScrollSpeed(pointerY: number, top: number, height: number): number {
  if (height <= 0 || pointerY < top || pointerY > top + height) return 0
  const edge = Math.min(56, height / 3)
  const upper = Math.max(0, 1 - (pointerY - top) / edge)
  const lower = Math.max(0, 1 - (top + height - pointerY) / edge)
  return 900 * (lower * lower - upper * upper)
}

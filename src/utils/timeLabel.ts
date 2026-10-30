/** 侧栏/最近区通用的紧凑时间标签：今天显示时:分，越早颗粒度越粗，宽度稳定不跳动。 */
export function formatCompactTime(seconds?: number): string {
  if (!seconds) return ''
  const date = new Date(seconds * 1000)
  const now = new Date()
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime()
  const time = date.getTime()
  if (time >= startOfToday) {
    const hh = String(date.getHours()).padStart(2, '0')
    const mm = String(date.getMinutes()).padStart(2, '0')
    return `${hh}:${mm}`
  }
  const days = Math.floor((startOfToday - new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime()) / 86400000)
  if (days === 1) return '昨天'
  if (days < 7) return `${days}天前`
  const month = String(date.getMonth() + 1).padStart(2, '0')
  const day = String(date.getDate()).padStart(2, '0')
  return date.getFullYear() === now.getFullYear() ? `${month}-${day}` : `${String(date.getFullYear()).slice(2)}-${month}-${day}`
}

/** 悬停预览里的完整时间，保持原有格式。 */
export function formatFullTime(seconds?: number): string {
  return seconds ? new Date(seconds * 1000).toLocaleString('zh-CN', { hour12: false }) : '时间未知'
}

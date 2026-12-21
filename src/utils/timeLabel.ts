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

/** 悬停预览里的完整时间：2026年12月7日 16:22:22。 */
export function formatFullTime(seconds?: number): string {
  if (!seconds) return '时间未知'
  const date = new Date(seconds * 1000)
  const pad = (value: number) => String(value).padStart(2, '0')
  return `${date.getFullYear()}年${date.getMonth() + 1}月${date.getDate()}日 `
    + `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`
}

/** 轮次刻度时间：今天只显示时:分，非今天显示“12月7号 16:22”（跨年带年份）。 */
export function formatTurnTime(seconds?: number): string {
  if (!seconds) return '时间未知'
  const date = new Date(seconds * 1000)
  const now = new Date()
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime()
  const pad = (value: number) => String(value).padStart(2, '0')
  const hhmm = `${pad(date.getHours())}:${pad(date.getMinutes())}`
  if (date.getTime() >= startOfToday) return hhmm
  const monthDay = `${date.getMonth() + 1}月${date.getDate()}号`
  return date.getFullYear() === now.getFullYear()
    ? `${monthDay} ${hhmm}`
    : `${date.getFullYear()}年${monthDay} ${hhmm}`
}

const WEEKDAYS = ['星期日', '星期一', '星期二', '星期三', '星期四', '星期五', '星期六']

/** 事件记忆等需要“哪天发生”的场景：2026-11-05 21:32 星期四。时区偏移是给模型判断跨天的，界面不展示。 */
export function formatDateTimeLabel(seconds?: number): string {
  if (!seconds) return '未标注时间'
  const date = new Date(seconds * 1000)
  const pad = (value: number) => String(value).padStart(2, '0')
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} `
    + `${pad(date.getHours())}:${pad(date.getMinutes())} ${WEEKDAYS[date.getDay()]}`
}

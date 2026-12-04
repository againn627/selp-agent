import type { UsageDaily, UsageScene } from '@/types'

export type UsageRange = 'overview' | 'today' | '7d' | '30d' | 'all'
export const USAGE_RANGES: Record<UsageRange, string> = {
  overview: '概览', today: '今天', '7d': '近 7 天', '30d': '近 30 天', all: '全部',
}
export const USAGE_SCENES: Record<UsageScene, { label: string; cls: string }> = {
  chat: { label: '主对话', cls: 'chat' },
  sub_agent: { label: '子 Agent', cls: 'sub' },
  title: { label: '标题生成', cls: 'title' },
  compact: { label: '上下文压缩', cls: 'compact' },
}

export function localDate(offsetDays = 0, now = new Date()): string {
  const d = new Date(now)
  d.setDate(d.getDate() + offsetDays)
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}

export function usageRangeParams(key: UsageRange, now = new Date()): { date_from?: string; date_to?: string } {
  if (key === 'all') return {}
  const offset = key === '7d' ? -6 : key === '30d' ? -29 : 0
  return { date_from: localDate(offset, now), date_to: localDate(0, now) }
}

export function usagePeriod(key: UsageRange): string {
  return key === 'overview' || key === 'today' ? '今日' : key === 'all' ? '历史累计' : USAGE_RANGES[key]
}

export interface UsageBucket extends UsageDaily { from: string; to: string }

/** 空日期补零；长跨度按周或月合并，始终保留 token 原值和场景构成。 */
export function usageBuckets(days: UsageDaily[], range: UsageRange, now = new Date()) {
  const chartRange = range === 'overview' ? '7d' : range
  const params = usageRangeParams(chartRange, now)
  const sorted = [...days].sort((a, b) => a.day.localeCompare(b.day))
  const from = params.date_from ?? sorted[0]?.day
  const to = params.date_to ?? localDate(0, now)
  if (!from) return { buckets: [] as UsageBucket[], unit: 'day' as const }
  const dayNumber = (day: string) => Date.parse(`${day}T00:00:00Z`) / 86400000
  const length = dayNumber(to) - dayNumber(from) + 1
  const unit = chartRange === 'all' && length > 366 ? 'month' : chartRange === 'all' && length > 60 ? 'week' : 'day'
  const byDay = new Map(sorted.map(day => [day.day, day]))
  const grouped = new Map<string, UsageBucket>()
  for (let day = from; day <= to; day = localDate(1, new Date(`${day}T12:00:00`))) {
    const date = new Date(`${day}T12:00:00`)
    const key = unit === 'month' ? day.slice(0, 7) : unit === 'week' ? localDate(-((date.getDay() + 6) % 7), date) : day
    let bucket = grouped.get(key)
    if (!bucket) {
      bucket = { day: key, from: day, to: day, prompt_tokens: 0, completion_tokens: 0, cached_tokens: 0,
        rounds: 0, scenes: { chat: 0, sub_agent: 0, title: 0, compact: 0 } }
      grouped.set(key, bucket)
    }
    bucket.to = day
    const item = byDay.get(day)
    if (!item) continue
    bucket.prompt_tokens += item.prompt_tokens
    bucket.completion_tokens += item.completion_tokens
    bucket.cached_tokens += item.cached_tokens
    bucket.rounds += item.rounds
    for (const scene of Object.keys(USAGE_SCENES) as UsageScene[]) bucket.scenes[scene] += item.scenes[scene]
  }
  return { buckets: [...grouped.values()], unit }
}

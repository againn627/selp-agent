import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { BarChart3 } from 'lucide-react'
import type { UsageDaily, UsageScene } from '@/types'
import { USAGE_RANGES, USAGE_SCENES, usageBuckets, type UsageBucket, type UsageRange } from '@/utils/usageTrend'

const scenes = Object.keys(USAGE_SCENES) as UsageScene[]
const fmt = (value: number) => value.toLocaleString('zh-CN')
const compact = (value: number) => value >= 1_000_000 ? `${+(value / 1_000_000).toFixed(1)}M`
  : value >= 1000 ? `${+(value / 1000).toFixed(1)}K` : String(value)

export default function UsageChart({ days, range, loading }: { days: UsageDaily[]; range: UsageRange; loading: boolean }) {
  const { buckets, unit } = useMemo(() => usageBuckets(days, range), [days, range])
  const [hover, setHover] = useState<{ item: UsageBucket; rect: DOMRect } | null>(null)
  const tooltip = useRef<HTMLDivElement>(null)
  const tooltipId = useId()
  const max = Math.max(1, ...buckets.map(day => day.prompt_tokens + day.completion_tokens))
  const step = 10 ** Math.floor(Math.log10(max))
  const ceiling = Math.ceil(max / step) * step
  const chartRange = range === 'overview' ? '7d' : range
  const fitColumns = buckets.length <= 31
  const period = chartRange === 'today' ? '今日' : chartRange === 'all' ? '全部' : USAGE_RANGES[chartRange]
  const total = hover ? hover.item.prompt_tokens + hover.item.completion_tokens : 0

  useEffect(() => { setHover(null) }, [days, range, loading])
  useEffect(() => {
    if (!hover) return
    const hide = () => setHover(null)
    window.addEventListener('scroll', hide, true)
    window.addEventListener('resize', hide)
    return () => { window.removeEventListener('scroll', hide, true); window.removeEventListener('resize', hide) }
  }, [hover])
  useLayoutEffect(() => {
    const node = tooltip.current
    if (!node || !hover) return
    const { width, height } = node.getBoundingClientRect()
    const left = Math.max(8, Math.min(window.innerWidth - width - 8, hover.rect.left + hover.rect.width / 2 - width / 2))
    const top = hover.rect.top - height - 8 >= 8 ? hover.rect.top - height - 8 : hover.rect.bottom + 8
    node.style.left = `${left}px`
    node.style.top = `${Math.max(8, Math.min(window.innerHeight - height - 8, top))}px`
    node.style.visibility = 'visible'
  }, [hover])

  return <div className="usage-chart" aria-busy={loading}>
    <div className="usage-chart__head">
      <span className="usage-chart__title"><BarChart3 size={14} strokeWidth={1.8} />{period}用量趋势{unit !== 'day' ? ` · 按${unit === 'week' ? '周' : '月'}` : ''}</span>
      <span className="usage-chart__legend">{scenes.map(scene => <span key={scene}>
        <i className={`usage-chart__dot usage-chart__dot--${USAGE_SCENES[scene].cls}`} />{USAGE_SCENES[scene].label}
      </span>)}</span>
    </div>
    {loading || !buckets.length ? <div className="usage-chart__empty">{loading ? '加载中…' : '暂无用量记录'}</div> : <div className="usage-chart__body">
      <div className="usage-chart__axis" aria-hidden="true"><span>{compact(ceiling)}</span><span>{compact(ceiling / 2)}</span><span>0</span></div>
      <div className={`usage-chart__plot${fitColumns ? ' usage-chart__plot--fit' : ''}`}
        style={fitColumns ? { gridTemplateColumns: `repeat(${buckets.length}, minmax(0, 1fr))` } : undefined}
        onMouseLeave={() => setHover(null)}>
        {buckets.map((item, index) => {
          const sum = item.prompt_tokens + item.completion_tokens
          const label = unit === 'month' ? item.day : item.from.slice(5)
          const showLabel = index === 0 || index === buckets.length - 1 || index % Math.max(1, Math.ceil(buckets.length / 10)) === 0
          return <button type="button" className={`usage-chart__col${hover?.item === item ? ' usage-chart__col--active' : ''}`} key={item.day}
            aria-label={`${item.from}${item.to !== item.from ? ` 至 ${item.to}` : ''}，总用量 ${fmt(sum)} token`}
            aria-describedby={hover?.item === item ? tooltipId : undefined}
            onMouseEnter={event => setHover({ item, rect: event.currentTarget.getBoundingClientRect() })}
            onFocus={event => setHover({ item, rect: event.currentTarget.getBoundingClientRect() })}
            onBlur={() => setHover(null)}
            onKeyDown={event => { if (event.key === 'Escape' && hover) { event.stopPropagation(); setHover(null) } }}>
            <span className="usage-chart__bars" aria-hidden="true">{scenes.map(scene => <span key={scene}
              className={`usage-chart__bar usage-chart__bar--${USAGE_SCENES[scene].cls}`}
              style={{ height: `${item.scenes[scene] / ceiling * 100}%` }} />)}</span>
            <span className="usage-chart__label" aria-hidden="true">{showLabel ? label : '\u00a0'}</span>
          </button>
        })}
      </div>
    </div>}
    {hover && !loading && createPortal(<div className="usage-chart-tooltip" role="tooltip" id={tooltipId} ref={tooltip} style={{ visibility: 'hidden' }}>
      <div className="usage-chart-tooltip__date">{hover.item.from}{hover.item.to !== hover.item.from ? ` — ${hover.item.to}` : ''}</div>
      <div className="usage-chart-tooltip__total"><span>总用量</span><strong>{fmt(total)} <small>tok</small></strong></div>
      <div className="usage-chart-tooltip__scenes">{scenes.map(scene => <div className="usage-chart-tooltip__row" key={scene}>
        <span><i className={`usage-chart__dot usage-chart__dot--${USAGE_SCENES[scene].cls}`} />{USAGE_SCENES[scene].label}</span>
        <span>{fmt(hover.item.scenes[scene])}<em>{total ? (hover.item.scenes[scene] / total * 100).toFixed(1) : '0.0'}%</em></span>
      </div>)}</div>
      <div className="usage-chart-tooltip__row"><span>输入</span><span>{fmt(hover.item.prompt_tokens)}</span></div>
      <div className="usage-chart-tooltip__row"><span>输出</span><span>{fmt(hover.item.completion_tokens)}</span></div>
      <div className="usage-chart-tooltip__row"><span>缓存命中率</span><span>{hover.item.prompt_tokens ? `${Math.round(Math.min(1, hover.item.cached_tokens / hover.item.prompt_tokens) * 100)}%` : '—'}</span></div>
      <div className="usage-chart-tooltip__row"><span>对话轮数</span><span>{fmt(hover.item.rounds)}</span></div>
    </div>, document.body)}
  </div>
}

import { Database, Gauge } from 'lucide-react'
import type { UsageSummary } from '@/types'
import UsageCard, { usageFromSummary, type UsageHoverData } from './UsageCard'

interface Props {
  turns: number
  tokens: number | null
  limit: number
  estimated: boolean
  cacheHitRate: number | null
  summary: UsageSummary | null
}

function formatTokens(tokens: number): string {
  if (tokens >= 1_000_000) return `${(tokens / 1_000_000).toFixed(1)}M`
  if (tokens >= 1_000) return `${(tokens / 1_000).toFixed(1)}k`
  return tokens.toLocaleString('zh-CN')
}

export default function ComposerStats({ turns, tokens, limit, estimated, cacheHitRate, summary }: Props) {
  // 新会话还没有任何统计数据时只保留占位高度，不展示「0 轮 / — tok / —」这类空占位。
  const empty = turns === 0 && tokens === null && cacheHitRate === null
  const percent = tokens !== null && limit > 0 ? Math.min(100, Math.round(tokens / limit * 100)) : null

  // hover 卡片：优先用账本 summary（真值+拆分+累计），没有则用底部现有值兜底。
  const hoverData: UsageHoverData = summary
    ? usageFromSummary(summary, tokens !== null ? { usedPercent: percent ?? 0, tokens, limit } : null)
    : {
        promptTokens: tokens ?? 0,
        completionTokens: 0,
        cachedTokens: typeof cacheHitRate === 'number' && tokens !== null ? Math.round(cacheHitRate * tokens) : 0,
        context: tokens !== null ? { usedPercent: percent ?? 0, tokens, limit } : null,
      }

  const stats = (
    <>
      {turns > 0 && (
        <span className="composer-stats__item" title="当前会话的用户消息轮数">
          <Gauge size={14} strokeWidth={1.5} aria-hidden="true" />
          <span>{turns} 轮</span>
        </span>
      )}
      {tokens !== null && (
        <span className="composer-stats__item" title={`${estimated ? '预估当前上下文' : '最近一次请求的完整上下文'}：${tokens.toLocaleString('zh-CN')} tokens（包含系统提示、会话历史和工具信息）`}>
          <Database size={13} strokeWidth={1.6} aria-hidden="true" />
          <span>{estimated ? '≈ ' : ''}{formatTokens(tokens)} tok</span>
        </span>
      )}
      {cacheHitRate !== null && (
        <span className="composer-stats__item" title="最近一次请求的缓存命中 token 数 ÷ 输入 token 总数">
          <span>缓存命中 <span className={cacheHitRate > 0 ? 'composer-stats__cache' : undefined}>{Math.round(cacheHitRate * 100)}%</span></span>
        </span>
      )}
      {percent !== null && (
        <span className={`composer-stats__item${percent >= 90 ? ' composer-stats__item--warning' : ''}`}
          title={`上下文占用：${percent}%；自动压缩阈值 ${limit.toLocaleString('zh-CN')} tokens`}>
          <svg className="composer-stats__ring" width="15" height="15" viewBox="0 0 16 16" aria-hidden="true">
            <circle cx="8" cy="8" r="6" fill="none" stroke="var(--bg-surface2)" strokeWidth="2" />
            <circle cx="8" cy="8" r="6" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"
              pathLength="100" strokeDasharray={`${percent} 100`} transform="rotate(-90 8 8)" />
          </svg>
          <span>{percent}%</span>
        </span>
      )}
    </>
  )

  // 四个统计项共用同一张 hover 卡：整块包一个 anchor，卡片锚定在整条统计栏下方/上方。
  return (
    <div className="composer-stats" role="group" aria-label="会话统计" aria-hidden={empty || undefined}>
      <UsageCard data={hoverData}>{stats}</UsageCard>
    </div>
  )
}

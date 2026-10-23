import { Database, Gauge } from 'lucide-react'

interface Props {
  turns: number
  tokens: number | null
  limit: number
  estimated: boolean
  cacheHitRate: number | null
}

function formatTokens(tokens: number): string {
  if (tokens >= 1_000_000) return `${(tokens / 1_000_000).toFixed(1)}M`
  if (tokens >= 1_000) return `${(tokens / 1_000).toFixed(1)}k`
  return tokens.toLocaleString('zh-CN')
}

export default function ComposerStats({ turns, tokens, limit, estimated, cacheHitRate }: Props) {
  const percent = tokens !== null && limit > 0 ? Math.min(100, Math.round(tokens / limit * 100)) : null
  const tokenLabel = tokens === null ? '—' : `${estimated ? '≈ ' : ''}${formatTokens(tokens)}`
  const tokenTitle = tokens === null ? '等待上下文统计'
    : `${estimated ? '预估当前上下文' : '最近一次请求的完整上下文'}：${tokens.toLocaleString('zh-CN')} tokens（包含系统提示、会话历史和工具信息）`

  return (
    <div className="composer-stats" role="group" aria-label="会话统计">
      <span className="composer-stats__item" title="当前会话的用户消息轮数">
        <Gauge size={14} strokeWidth={1.5} aria-hidden="true" />
        <span>{turns} 轮</span>
      </span>
      <span className="composer-stats__item" title={tokenTitle}>
        <Database size={13} strokeWidth={1.6} aria-hidden="true" />
        <span>{tokenLabel} tok</span>
      </span>
      {cacheHitRate !== null && (
        <span className="composer-stats__item" title="最近一次请求的缓存命中 token 数 ÷ 输入 token 总数">
          <span>缓存命中 <span className={cacheHitRate > 0 ? 'composer-stats__cache' : undefined}>{Math.round(cacheHitRate * 100)}%</span></span>
        </span>
      )}
      <span className={`composer-stats__item${percent !== null && percent >= 90 ? ' composer-stats__item--warning' : ''}`}
        title={`上下文占用：${percent === null ? '待统计' : `${percent}%`}；自动压缩阈值 ${limit.toLocaleString('zh-CN')} tokens`}>
        <svg className="composer-stats__ring" width="15" height="15" viewBox="0 0 16 16" aria-hidden="true">
          <circle cx="8" cy="8" r="6" fill="none" stroke="var(--bg-surface2)" strokeWidth="2" />
          <circle cx="8" cy="8" r="6" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"
            pathLength="100" strokeDasharray={`${percent || 0} 100`} transform="rotate(-90 8 8)" />
        </svg>
        <span>{percent === null ? '—' : `${percent}%`}</span>
      </span>
    </div>
  )
}

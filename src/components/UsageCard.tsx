import { useEffect, useId, useRef, useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import type { UsageRecord, UsageSummary } from '@/types'

/**
 * Token 用量 hover 卡片：底部统计和每轮图标共用。
 *
 * 真值字段（模型返回）：总量/缓存命中/未缓存输入/缓存读取/输出。
 * 估算字段（系统提示词/工具定义/对话消息）带 ~ 标注，绝不和真值混淆。
 * 用 Portal 挂到 body，避免被聊天区滚动容器裁剪。
 */
export interface UsageHoverData {
  /** 真值：某一轮或累计的 token。 */
  promptTokens: number
  completionTokens: number
  cachedTokens: number
  /** 可选：上下文拆分（估算）。 */
  breakdown?: {
    system: number
    tools: number
    history: number
  } | null
  /** 可选：上下文占比与上限，展示百分比环那一行的文字。 */
  context?: { usedPercent: number; tokens: number; limit: number } | null
  /** 可选：会话累计，展示在分隔线下方。 */
  session?: { promptTokens: number; completionTokens: number; rounds: number } | null
  /** 状态标注（估算/无 usage）。 */
  status?: string
}

function fmt(n: number | null | undefined): string {
  if (typeof n !== 'number' || !Number.isFinite(n)) return '—'
  return n.toLocaleString('zh-CN')
}

function compact(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}K`
  return fmt(n)
}

function cacheRate(cached: number, prompt: number): number | null {
  return prompt > 0 ? Math.min(1, Math.max(0, cached / prompt)) : null
}

export function usageFromRecord(record: UsageRecord): UsageHoverData {
  const hasBreakdown = [record.system_prompt_tokens, record.tools_tokens, record.history_tokens].some(v => v >= 0)
  return {
    promptTokens: record.prompt_tokens,
    completionTokens: record.completion_tokens,
    cachedTokens: record.cached_tokens,
    breakdown: hasBreakdown ? {
      system: Math.max(0, record.system_prompt_tokens),
      tools: Math.max(0, record.tools_tokens),
      history: Math.max(0, record.history_tokens),
    } : null,
    status: record.status,
  }
}

export function usageFromSummary(summary: UsageSummary, context?: UsageHoverData['context']): UsageHoverData {
  const latest = summary.latest
  return {
    promptTokens: latest?.prompt_tokens ?? 0,
    completionTokens: latest?.completion_tokens ?? 0,
    cachedTokens: latest?.cached_tokens ?? 0,
    breakdown: latest && [latest.system_prompt_tokens, latest.tools_tokens, latest.history_tokens].some(v => v >= 0)
      ? {
          system: Math.max(0, latest.system_prompt_tokens),
          tools: Math.max(0, latest.tools_tokens),
          history: Math.max(0, latest.history_tokens),
        }
      : null,
    context: context ?? null,
    session: {
      promptTokens: summary.prompt_tokens,
      completionTokens: summary.completion_tokens,
      rounds: summary.rounds,
    },
    status: latest?.status,
  }
}

export default function UsageCard({ data, children, title = 'Token 用量' }: { data: UsageHoverData; children: ReactNode; title?: string }) {
  const anchorRef = useRef<HTMLSpanElement>(null)
  const cardId = useId()
  const CARD_WIDTH = 268
  const [rect, setRect] = useState<{ top: number; bottom: number; centerX: number } | null>(null)

  // 卡片水平方向以鼠标位置为中心（贴边时夹紧到视口内）；垂直方向锚在元素上下。
  // 整条统计栏共用一个 anchor 时，这样 hover 哪一项卡片就跟到哪一项，不会总贴在左边。
  const show = (event: React.MouseEvent<HTMLSpanElement> | React.FocusEvent<HTMLSpanElement>) => {
    const r = anchorRef.current?.getBoundingClientRect()
    if (!r) return
    const pointerX = 'clientX' in event && event.clientX ? event.clientX : (r.left + r.right) / 2
    const centerX = Math.max(CARD_WIDTH / 2 + 8, Math.min(pointerX, (typeof window !== 'undefined' ? window.innerWidth : 1000) - CARD_WIDTH / 2 - 8))
    setRect({ top: r.top, bottom: r.bottom, centerX })
  }
  const hide = () => setRect(null)

  useEffect(() => {
    if (!rect) return
    window.addEventListener('scroll', hide, true)
    window.addEventListener('resize', hide)
    return () => {
      window.removeEventListener('scroll', hide, true)
      window.removeEventListener('resize', hide)
    }
  }, [rect])

  const total = data.promptTokens + data.completionTokens
  const rate = cacheRate(data.cachedTokens, data.promptTokens)
  const uncached = Math.max(0, data.promptTokens - data.cachedTokens)
  const estimated = data.status === 'estimated' || data.status === 'error'

  // 底部统计贴近窗口下缘，向下弹会被视口裁掉；空间不足时改为向上弹。
  const openUpward = !!rect && typeof window !== 'undefined' && window.innerHeight - rect.bottom < 340
  const cardLeft = rect ? rect.centerX - CARD_WIDTH / 2 : 0

  const card = rect && (
    <div
      id={cardId}
      className="usage-card"
      role="tooltip"
      style={{
        top: openUpward ? rect.top - 6 : rect.bottom + 6,
        left: cardLeft,
        width: CARD_WIDTH,
        transform: openUpward ? 'translateY(-100%)' : undefined,
      }}
    >
      <div className="usage-card__title">{title}</div>
      <div className="usage-card__row usage-card__row--total">
        <span>总计</span><span>{fmt(total)} tok</span>
      </div>
      <div className="usage-card__row">
        <span>输入 token（本轮累计）</span><span>{fmt(data.promptTokens)} tok</span>
      </div>
      <div className="usage-card__row">
        <span>缓存命中</span><span>{rate === null ? '—' : `${Math.round(rate * 100)}%`}</span>
      </div>
      <div className="usage-card__row">
        <span>未缓存输入</span><span>{fmt(uncached)} tok</span>
      </div>
      <div className="usage-card__row">
        <span>缓存读取</span><span>{fmt(data.cachedTokens)} tok</span>
      </div>
      <div className="usage-card__row">
        <span>输出</span><span>{fmt(data.completionTokens)} tok</span>
      </div>

      {data.context && (
        <>
          <div className="usage-card__divider" />
          <div className="usage-card__row usage-card__row--context">
            <span>上下文已用 {data.context.usedPercent}%</span>
            <span>~{compact(data.context.tokens)} / {compact(data.context.limit)}</span>
          </div>
          {data.breakdown && (
            <>
              <div className="usage-card__row usage-card__row--est"><span>系统提示词</span><span>~{compact(data.breakdown.system)}</span></div>
              <div className="usage-card__row usage-card__row--est"><span>工具定义</span><span>~{compact(data.breakdown.tools)}</span></div>
              <div className="usage-card__row usage-card__row--est"><span>对话消息</span><span>~{compact(data.breakdown.history)}</span></div>
            </>
          )}
        </>
      )}

      {data.session && (
        <>
          <div className="usage-card__divider" />
          <div className="usage-card__row usage-card__row--context">
            <span>本会话累计（{data.session.rounds} 轮）</span>
            <span>{fmt(data.session.promptTokens + data.session.completionTokens)} tok</span>
          </div>
        </>
      )}

      {estimated && <div className="usage-card__note">模型未返回用量，本轮未计入真值</div>}
    </div>
  )

  return (
    <span
      ref={anchorRef}
      className="usage-hover-anchor"
      onMouseEnter={show}
      onMouseLeave={hide}
      onFocus={show}
      onBlur={hide}
      aria-describedby={rect ? cardId : undefined}
    >
      {children}
      {card && createPortal(card, document.body)}
    </span>
  )
}

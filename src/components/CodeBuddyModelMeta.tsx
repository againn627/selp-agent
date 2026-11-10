import { useRef, useState } from 'react'
import type { CodeBuddyCatalogModel } from '@/types'

/**
 * 模型选择器里的价格倍率与活动角标。
 *
 * 角标文字和颜色全部来自 CodeBuddy 目录接口，不在前端写死：
 * 同一模型可能同时挂「new」这类模型自带角标和「限时免费」这类活动角标。
 * 活动说明只在悬停时以固定定位的卡片展示——模型菜单自身可滚动，
 * 放在菜单内部会被 overflow 裁掉。
 */
export default function CodeBuddyModelMeta({ model }: { model: CodeBuddyCatalogModel }) {
  const badges = model.badges || []
  const anchorRef = useRef<HTMLDivElement>(null)
  const [anchorRect, setAnchorRect] = useState<{ top: number; bottom: number; left: number } | null>(null)
  const details = model.descriptionZh?.trim()
  const hasCard = Boolean(details) || badges.some((badge) => badge.title)
  const discounted = model.creditsKind === 'free' || model.creditsKind === 'discount'

  return (
    <div
      className="cb-meta"
      ref={anchorRef}
      onMouseEnter={() => {
        const rect = anchorRef.current?.getBoundingClientRect()
        if (rect && hasCard) setAnchorRect({ top: rect.top, bottom: rect.bottom, left: rect.left })
      }}
      onMouseLeave={() => setAnchorRect(null)}
    >
      {badges.map((badge, index) => (
        <span
          key={`${badge.label}-${index}`}
          className="cb-badge"
          style={badge.color ? { color: badge.color, borderColor: badge.color } : undefined}
          title={badge.title}
        >
          {badge.label}
        </span>
      ))}
      {model.displayCredits && (
        <span className={`cb-credits ${discounted ? 'cb-credits--active' : ''}`}>
          {model.originalCredits && <s className="cb-credits__original">{model.originalCredits}</s>}
          {model.displayCredits}
        </span>
      )}
      {anchorRect && hasCard && (
        <div
          className="cb-card"
          role="tooltip"
          style={anchorRect.top > 200
            ? { bottom: window.innerHeight - anchorRect.top + 6, left: Math.max(8, Math.min(anchorRect.left, window.innerWidth - 316)) }
            : { top: anchorRect.bottom + 6, left: Math.max(8, Math.min(anchorRect.left, window.innerWidth - 316)) }}
        >
          <div className="cb-card__head">
            <span className="cb-card__name">{model.name || model.id}</span>
            <span className="cb-card__id">{model.id}</span>
          </div>
          {badges.length > 0 && (
            <div className="cb-card__badges">
              {badges.map((badge, index) => (
                <span
                  key={`card-${badge.label}-${index}`}
                  className="cb-badge"
                  style={badge.color ? { color: badge.color, borderColor: badge.color } : undefined}
                >
                  {badge.label}
                </span>
              ))}
            </div>
          )}
          {details && <div className="cb-card__text">{details}</div>}
          {badges.filter((badge) => badge.title).map((badge, index) => (
            <div className="cb-card__promo" key={`promo-${index}`}>{badge.title}</div>
          ))}
        </div>
      )}
    </div>
  )
}

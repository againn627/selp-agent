import { useEffect, useId, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import type { CodeBuddyCatalogModel } from '@/types'

/**
 * 模型选项，以及 CodeBuddy 的价格倍率、活动角标与说明。
 *
 * 角标文字和颜色全部来自 CodeBuddy 目录接口，不在前端写死：
 * 同一模型可能同时挂「new」这类模型自带角标和「限时免费」这类活动角标。
 * 整行悬停或键盘聚焦时展示说明，通过 Portal 避开菜单的滚动容器。
 */
export default function ModelSelectorItem({ model, showMetadata, active, onSelect }: {
  model: CodeBuddyCatalogModel
  showMetadata: boolean
  active: boolean
  onSelect: () => void
}) {
  const badges = model.badges || []
  const anchorRef = useRef<HTMLButtonElement>(null)
  const tooltipId = useId()
  const [anchorRect, setAnchorRect] = useState<{ top: number; bottom: number; left: number } | null>(null)
  const details = model.descriptionZh?.trim()
  const hasCard = showMetadata && (Boolean(details) || badges.some((badge) => badge.title))
  const discounted = model.creditsKind === 'free' || model.creditsKind === 'discount'

  const showCard = () => {
    const rect = anchorRef.current?.getBoundingClientRect()
    if (rect && hasCard) setAnchorRect({ top: rect.top, bottom: rect.bottom, left: rect.left })
  }

  useEffect(() => {
    if (!anchorRect) return
    const hideCard = () => setAnchorRect(null)
    // 滚动会改变锚点位置，关闭旧提示，避免悬浮在另一模型旁边。
    window.addEventListener('scroll', hideCard, true)
    window.addEventListener('resize', hideCard)
    return () => {
      window.removeEventListener('scroll', hideCard, true)
      window.removeEventListener('resize', hideCard)
    }
  }, [anchorRect])

  return (
    <button
      type="button"
      className={`model-selector__item ${active ? 'model-selector__item--active' : ''}`}
      ref={anchorRef}
      onClick={onSelect}
      onMouseEnter={showCard}
      onMouseLeave={() => setAnchorRect(null)}
      onFocus={showCard}
      onBlur={() => setAnchorRect(null)}
      aria-describedby={anchorRect && hasCard ? tooltipId : undefined}
    >
      <span className="model-selector__item-dot" />
      <span className="truncate">{model.name || model.id}</span>
      {showMetadata && (
        <span className="cb-meta">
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
        </span>
      )}
      {anchorRect && hasCard && createPortal(
        <div
          className="cb-card"
          id={tooltipId}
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
        </div>,
        document.body
      )}
    </button>
  )
}

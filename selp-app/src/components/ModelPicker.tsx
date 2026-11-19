import { useRef, useState } from 'react'
import type { ActiveModel, Provider, ProviderModel } from '../types'
import { Icon } from '../icons'
import { Sheet } from './Sheet'

function modelLabel(providers: Provider[], active: ActiveModel | null): string {
  if (!active) return '选择模型'
  const provider = providers.find((p) => p.id === active.provider_id)
  const model = provider?.models?.find((m) => m.id === active.model_id)
  return model?.name || model?.id || active.model_id
}

/** 模型切换：与桌面端一样是全局配置（PUT /api/providers/active），不按会话存。 */
export function ModelSheet({ open, providers, active, busy, onPick, onClose }: {
  open: boolean
  providers: Provider[]
  active: ActiveModel | null
  busy: boolean
  onPick: (providerId: string, modelId: string) => void
  onClose: () => void
}) {
  /** 长按显示的模型说明卡片。 */
  const [card, setCard] = useState<ProviderModel | null>(null)
  const timerRef = useRef<number | null>(null)
  const longPressedRef = useRef(false)

  const clearTimer = () => {
    if (timerRef.current != null) { window.clearTimeout(timerRef.current); timerRef.current = null }
  }
  const startPress = (model: ProviderModel) => {
    longPressedRef.current = false
    clearTimer()
    timerRef.current = window.setTimeout(() => {
      longPressedRef.current = true
      setCard(model)
    }, 450)
  }
  const pick = (providerId: string, model: ProviderModel) => {
    // 长按松手会同时触发 click，这里跳过，避免误选。
    if (longPressedRef.current) { longPressedRef.current = false; return }
    onPick(providerId, model.id)
  }

  const details = card?.descriptionZh?.trim()
  const promos = card?.badges?.filter((b) => b.title) ?? []

  return (
    <>
      <Sheet open={open} title="选择模型" onClose={onClose}>
        {providers.length === 0 && <p className="sheet__message">还没有配置模型提供商，请在电脑端「设置 → 提供商」中添加。</p>}
        <div className="model-groups">
          {providers.map((provider) => (
            <div key={provider.id} className="model-group">
              <span className="model-group__label">{provider.name}</span>
              <ul className="model-list">
                {(provider.models ?? []).map((model) => {
                  const selected = active?.provider_id === provider.id && active?.model_id === model.id
                  const showMeta = provider.type === 'codebuddy'
                  const badges = showMeta ? (model.badges ?? []) : []
                  const discounted = model.creditsKind === 'free' || model.creditsKind === 'discount'
                  return (
                    <li key={model.id}>
                      <button
                        className={`model-item ${selected ? 'model-item--active' : ''}`}
                        disabled={busy}
                        onClick={() => pick(provider.id, model)}
                        onTouchStart={() => startPress(model)}
                        onTouchEnd={clearTimer}
                        onTouchMove={clearTimer}
                        onTouchCancel={clearTimer}
                        onContextMenu={(e) => e.preventDefault()}
                      >
                        <span className="model-item__main">
                          <span className="model-item__name">{model.name || model.id}</span>
                          {badges.map((badge, i) => (
                            <span
                              key={`${badge.label}-${i}`}
                              className="cb-badge"
                              style={badge.color ? { color: badge.color, borderColor: badge.color } : undefined}
                            >
                              {badge.label}
                            </span>
                          ))}
                        </span>
                        {showMeta && model.displayCredits && (
                          <span className={`cb-credits ${discounted ? 'cb-credits--active' : ''}`}>
                            {model.originalCredits && <s className="cb-credits__original">{model.originalCredits}</s>}
                            {model.displayCredits}
                          </span>
                        )}
                        {selected && <Icon name="check" size={17} />}
                      </button>
                    </li>
                  )
                })}
                {!provider.models?.length && <li className="model-group__empty">该提供商没有可用模型</li>}
              </ul>
            </div>
          ))}
        </div>
      </Sheet>

      {card && (
        <div className="model-card-mask" onClick={() => setCard(null)}>
          <div className="model-card" onClick={(e) => e.stopPropagation()}>
            <div className="model-card__title">{card.name || card.id}</div>
            {card.name && <div className="model-card__id">{card.id}</div>}
            {(card.badges?.length ?? 0) > 0 && (
              <div className="model-card__badges">
                {card.badges!.map((b, i) => (
                  <span key={`${b.label}-${i}`} className="cb-badge" style={b.color ? { color: b.color, borderColor: b.color } : undefined}>
                    {b.label}
                  </span>
                ))}
              </div>
            )}
            {details && <div className="model-card__text">{details}</div>}
            {promos.map((b, i) => <div className="model-card__promo" key={`promo-${i}`}>{b.title}</div>)}
            <div className="model-card__hint">松开或点击空白处关闭</div>
          </div>
        </div>
      )}
    </>
  )
}

/** 输入框左下角的模型入口：只显示模型名，点开换模型。 */
export function ModelChip({ providers, active, onClick }: {
  providers: Provider[]
  active: ActiveModel | null
  onClick: () => void
}) {
  return (
    <button className="model-chip" onClick={onClick} aria-label="切换模型">
      <span className="model-chip__text">{modelLabel(providers, active)}</span>
      <Icon name="chevron-down" size={13} />
    </button>
  )
}

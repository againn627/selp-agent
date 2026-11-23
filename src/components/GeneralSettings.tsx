import { useEffect, useState } from 'react'
import { ImageIcon, X } from 'lucide-react'
import { useBackgroundStore } from '@/stores/backgroundStore'
import type { BackgroundConfig } from '@/types'

const COMPACT_THRESHOLD_MIN = 50_000
const COMPACT_THRESHOLD_MAX = 200_000
const KEEP_TOKENS_MIN = 20_000
const KEEP_TOKENS_MAX = 120_000
const COMPACTION_HEADROOM = 10_000
const TOKEN_STEP = 10_000

/** 压缩方案。value 是触发压缩的会话 token 总数，keep 是压缩后保留的对话 token 数。 */
const COMPACTION_PRESETS = [
  { key: 'lean', label: '精简', threshold: 100_000, keep: 20_000, note: '更早压缩，省 token' },
  { key: 'standard', label: '标准', threshold: 150_000, keep: 40_000, note: '日常使用' },
  { key: 'roomy', label: '宽松', threshold: 200_000, keep: 70_000, note: '保留最多上下文' },
] as const

const SCRIM_OPTIONS = [
  { label: '淡', value: 30 },
  { label: '中', value: 45 },
  { label: '浓', value: 62 },
  { label: '最深', value: 80 },
] as const

const BLUR_OPTIONS = [
  { label: '关', value: 0 },
  { label: '轻', value: 8 },
  { label: '中', value: 16 },
  { label: '重', value: 24 },
] as const

export type CloseAction = 'ask' | 'quit' | 'tray'

const CLOSE_ACTION_OPTIONS: readonly { label: string; value: CloseAction }[] = [
  { label: '每次询问', value: 'ask' },
  { label: '直接退出', value: 'quit' },
  { label: '最小化到托盘', value: 'tray' },
]

// 字体大小滑块的 5 个档位。滑块按 index 0-4 移动，默认落在第 2 档（index 1 = 1.08）。
export const FONT_SCALE_STEPS = [1.0, 1.08, 1.15, 1.3, 1.45] as const
export const DEFAULT_FONT_SCALE = FONT_SCALE_STEPS[1]
export const FONT_SCALE_STEP_COUNT = FONT_SCALE_STEPS.length

export interface GeneralSettingsProps {
  compactThreshold: number
  keepTokens: number
  generalLoading: boolean
  error: string
  background: BackgroundConfig
  backgroundBusy: boolean
  fontScale: number
  closeAction: CloseAction
  onSaveCompaction: (threshold: number, keep: number) => void
  onSelectBackground: () => void
  onRemoveBackground: () => void
  onBackgroundChange: (patch: Partial<BackgroundConfig>) => void
  onFontScaleChange: (scale: number) => void
  onCloseActionChange: (action: CloseAction) => void
}

export default function GeneralSettings({
  compactThreshold, keepTokens, generalLoading, error, background, backgroundBusy, fontScale, closeAction,
  onSaveCompaction, onSelectBackground, onRemoveBackground, onBackgroundChange, onFontScaleChange, onCloseActionChange,
}: GeneralSettingsProps) {
  return (
    <div className="settings-section general-settings">
      {error && <div className="general-message general-message--error">{error}</div>}
      <AppearanceSection
        background={background}
        busy={backgroundBusy}
        fontScale={fontScale}
        onSelect={onSelectBackground}
        onRemove={onRemoveBackground}
        onChange={onBackgroundChange}
        onFontScaleChange={onFontScaleChange}
      />
      <CompactionSection
        threshold={compactThreshold}
        keep={keepTokens}
        disabled={generalLoading}
        onCommit={onSaveCompaction}
      />
      <section className="settings-group">
        <div className="settings-group__header">
          <span className="settings-group__title">窗口行为</span>
        </div>
        <ChoiceRow
          label="关闭窗口时"
          hint="点右上角关闭按钮后的默认行为；询问时也可在弹窗里记住选择"
          options={CLOSE_ACTION_OPTIONS}
          value={closeAction}
          onChange={onCloseActionChange}
        />
      </section>
    </div>
  )
}

function AppearanceSection({ background, busy, fontScale, onSelect, onRemove, onChange, onFontScaleChange }: {
  background: BackgroundConfig
  busy: boolean
  fontScale: number
  onSelect: () => void
  onRemove: () => void
  onChange: (patch: Partial<BackgroundConfig>) => void
  onFontScaleChange: (scale: number) => void
}) {
  const hasImage = Boolean(background.name)
  const url = useBackgroundStore((state) => state.url)
  // 图片被外部删除时 selp-bg:// 会 404，背景层会自己回退到纯色；缩略图也跟着不显示，免得留个碎图。
  const [thumbFailed, setThumbFailed] = useState(false)
  useEffect(() => { setThumbFailed(false) }, [url])
  return (
    <section className="settings-group">
      <div className="settings-group__header">
        <span className="settings-group__title">外观</span>
      </div>

      <div className="appearance-row">
        <div className="appearance-row__info">
          <div className="appearance-row__label">背景图</div>
          <div className="appearance-row__desc">
            {hasImage ? '已设置。' : '选一张图铺满窗口，支持 png、jpg、webp、gif。'}
          </div>
        </div>
        <div className="appearance-row__actions">
          {hasImage && url && !thumbFailed && (
            <button type="button" className="background-thumb" onClick={onSelect} disabled={busy} aria-label="更换背景图">
              <img src={url} alt="当前背景图" onError={() => setThumbFailed(true)} />
            </button>
          )}
          <button className="btn btn--secondary" onClick={onSelect} disabled={busy}>
            <ImageIcon size={14} strokeWidth={1.8} aria-hidden="true" />
            {hasImage ? '更换' : '选择图片'}
          </button>
          {hasImage && (
            <button className="btn btn--ghost" onClick={onRemove} disabled={busy} aria-label="清除背景图">
              <X size={14} strokeWidth={2} aria-hidden="true" />
              清除
            </button>
          )}
        </div>
      </div>

      {hasImage && (
        <>
          <ChoiceRow
            label="遮罩浓度"
            hint="越浓文字越清楚，图越淡"
            options={SCRIM_OPTIONS}
            value={background.scrim}
            onChange={(scrim) => onChange({ scrim })}
          />
          <ChoiceRow
            label="背景虚化"
            hint="越高越柔和，不影响文字清晰度"
            options={BLUR_OPTIONS}
            value={background.blur}
            onChange={(blur) => onChange({ blur })}
          />
        </>
      )}

      <ScaleSlider value={fontScale} onChange={onFontScaleChange} />
    </section>
  )
}

function ChoiceRow<T extends string | number>({ label, hint, options, value, onChange }: {
  label: string
  hint: string
  options: readonly { label: string; value: T }[]
  value: T
  onChange: (value: T) => void
}) {
  return (
    <div className="choice-row">
      <div className="choice-row__info">
        <div className="choice-row__label">{label}</div>
        <div className="choice-row__hint">{hint}</div>
      </div>
      <div className="choice-row__options" role="group" aria-label={label}>
        {options.map((option) => (
          <button
            key={option.value}
            className={`choice-chip ${value === option.value ? 'choice-chip--active' : ''}`}
            onClick={() => onChange(option.value)}
            aria-pressed={value === option.value}
          >{option.label}</button>
        ))}
      </div>
    </div>
  )
}

/** 字体大小滑块：5 个档位，默认在第 2 档（index 1 = 1.08）。拖动即时生效。 */
function ScaleSlider({ value, onChange }: { value: number; onChange: (value: number) => void }) {
  const lastIndex = FONT_SCALE_STEP_COUNT - 1
  // 配置里存的是缩放值，找回最接近的档位 index，容忍历史配置里的任意数值。
  let nearestIndex = 1
  let bestDistance = Infinity
  FONT_SCALE_STEPS.forEach((step, index) => {
    const distance = Math.abs(step - value)
    if (distance < bestDistance) {
      bestDistance = distance
      nearestIndex = index
    }
  })
  return (
    <div className="choice-row scale-row">
      <div className="choice-row__info">
        <div className="choice-row__label">字体大小</div>
        <div className="choice-row__hint">仅缩放文字大小，不影响布局</div>
      </div>
      <div className="scale-slider">
        <div className="scale-slider__track">
          <span className="scale-slider__fill" style={{ width: `calc((100% - 14px) * ${nearestIndex / lastIndex})` }} />
          <div className="scale-slider__ticks">
            {FONT_SCALE_STEPS.map((_, index) => (
              <span
                key={index}
                className="scale-slider__tick"
                style={{ left: `calc(7px + (100% - 14px) * ${index / lastIndex})` }}
              />
            ))}
          </div>
          <input
            type="range"
            min={0}
            max={lastIndex}
            step={1}
            value={nearestIndex}
            onChange={(event) => onChange(FONT_SCALE_STEPS[Number(event.target.value)])}
            aria-label="字体大小"
            className="scale-slider__input"
          />
        </div>
        <div className="scale-slider__labels">
          <span className="scale-slider__label scale-slider__label--small">小</span>
          <span className="scale-slider__label scale-slider__label--default">默认</span>
          <span className="scale-slider__label scale-slider__label--large">大</span>
        </div>
      </div>
    </div>
  )
}

function CompactionSection({ threshold, keep, disabled, onCommit }: {
  threshold: number
  keep: number
  disabled: boolean
  onCommit: (threshold: number, keep: number) => void
}) {
  // 用户主动点了「自定义」就一直展开，不因数值又刚好落回某个预设而自己收起来。
  const [customMode, setCustomMode] = useState(false)
  const matchesPreset = COMPACTION_PRESETS.some((item) => item.threshold === threshold && item.keep === keep)
  const custom = customMode || !matchesPreset

  const maxKeep = Math.min(KEEP_TOKENS_MAX, threshold - COMPACTION_HEADROOM)

  return (
    <section className="settings-group">
      <div className="settings-group__header">
        <span className="settings-group__title">上下文压缩</span>
        <span className="settings-group__value">{formatTokens(threshold)} 触发 · 保留 {formatTokens(keep)}</span>
      </div>
      <div className="settings-group__desc">
        历史对话超过阈值时自动压缩；系统提示词、工具定义和记忆不计入，也不会被压缩。
      </div>

      <div className="preset-list" role="group" aria-label="压缩方案">
        {COMPACTION_PRESETS.map((item) => {
          const active = !custom && item.threshold === threshold && item.keep === keep
          return (
            <button
              key={item.key}
              className={`preset-card ${active ? 'preset-card--active' : ''}`}
              onClick={() => { setCustomMode(false); onCommit(item.threshold, item.keep) }}
              disabled={disabled}
              aria-pressed={active}
            >
              <span className="preset-card__label">{item.label}</span>
              <span className="preset-card__values">{formatTokens(item.threshold)} / {formatTokens(item.keep)}</span>
              <span className="preset-card__note">{item.note}</span>
            </button>
          )
        })}
        <button
          className={`preset-card ${custom ? 'preset-card--active' : ''}`}
          onClick={() => setCustomMode(true)}
          disabled={disabled}
          aria-pressed={custom}
        >
          <span className="preset-card__label">自定义</span>
          <span className="preset-card__values">手动填写</span>
          <span className="preset-card__note">精确控制两个数值</span>
        </button>
      </div>

      {custom && (
        <div className="custom-numbers">
          <NumberField
            label="触发压缩"
            value={threshold}
            min={COMPACT_THRESHOLD_MIN}
            max={COMPACT_THRESHOLD_MAX}
            disabled={disabled}
            onCommit={(value) => onCommit(value, Math.max(KEEP_TOKENS_MIN, Math.min(value - COMPACTION_HEADROOM, keep)))}
          />
          <NumberField
            label="压缩后保留"
            value={Math.min(keep, maxKeep)}
            min={KEEP_TOKENS_MIN}
            max={maxKeep}
            disabled={disabled}
            onCommit={(value) => onCommit(threshold, value)}
          />
          <div className="custom-numbers__hint">保留值最多比阈值少 {formatTokens(COMPACTION_HEADROOM)}，给摘要和固定提示词留空间。</div>
        </div>
      )}
    </section>
  )
}

function NumberField({ label, value, min, max, disabled, onCommit }: {
  label: string
  value: number
  min: number
  max: number
  disabled: boolean
  onCommit: (value: number) => void
}) {
  const [draft, setDraft] = useState(String(value / 1000))
  useEffect(() => { setDraft(String(value / 1000)) }, [value])

  const commit = (raw: string) => {
    const parsed = Math.round(Number(raw) * 1000)
    const next = Number.isFinite(parsed) ? Math.max(min, Math.min(max, parsed)) : value
    setDraft(String(next / 1000))
    if (next !== value) onCommit(next)
  }

  const nudge = (delta: number) => commit(String((value + delta) / 1000))

  return (
    <label className="number-field">
      <span className="number-field__label">{label}</span>
      <span className="number-field__control">
        <button className="number-field__step" onClick={() => nudge(-TOKEN_STEP)} disabled={disabled || value <= min} aria-label={`${label}减少`}>−</button>
        <input
          type="number"
          inputMode="numeric"
          value={draft}
          min={min / 1000}
          max={max / 1000}
          step={TOKEN_STEP / 1000}
          disabled={disabled}
          onChange={(event) => setDraft(event.target.value)}
          onBlur={(event) => commit(event.target.value)}
          onKeyDown={(event) => { if (event.key === 'Enter') commit(event.currentTarget.value) }}
        />
        <span className="number-field__unit">k</span>
        <button className="number-field__step" onClick={() => nudge(TOKEN_STEP)} disabled={disabled || value >= max} aria-label={`${label}增加`}>+</button>
      </span>
    </label>
  )
}

function formatTokens(tokens: number): string {
  return `${Math.round(tokens / 1000)}k`
}

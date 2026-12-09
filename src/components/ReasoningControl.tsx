import { useEffect, useRef, useState, type CSSProperties } from 'react'
import { ChevronDown, Zap } from 'lucide-react'

const labels: Record<string, string> = {
  minimal: '极低', low: '低', medium: '中', high: '高', xhigh: '极高', max: '最高',
}

interface Props {
  model: string
  effort: string
  levels: string[]
  open: boolean
  disabled: boolean
  onToggle: () => void
  onClose: () => void
  onSave: (effort: string) => Promise<void>
}

export default function ReasoningControl({ model, effort, levels, open, disabled, onToggle, onClose, onSave }: Props) {
  const triggerRef = useRef<HTMLButtonElement>(null)
  const committingRef = useRef(false)
  const awaitingEffort = useRef<string | null>(null)
  const [preview, setPreview] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const selected = preview || effort
  const index = Math.max(0, levels.indexOf(selected))
  const position = levels.length > 1 ? index / (levels.length - 1) : 0.5

  useEffect(() => { if (!open && !awaitingEffort.current) setPreview(null) }, [open])
  useEffect(() => {
    if (!saving && awaitingEffort.current === effort) {
      awaitingEffort.current = null
      setPreview(null)
    }
  }, [effort, saving])

  const commit = async (next: string) => {
    if (disabled || committingRef.current || !levels.includes(next) || next === (awaitingEffort.current ?? effort)) {
      if (!committingRef.current && !awaitingEffort.current) setPreview(null)
      return
    }
    committingRef.current = true
    awaitingEffort.current = next
    setPreview(next)
    setSaving(true)
    try {
      await onSave(next)
    } catch {
      awaitingEffort.current = null
      setPreview(null)
    } finally {
      committingRef.current = false
      setSaving(false)
    }
  }

  return (
    <div className="reasoning-control" onKeyDown={(event) => {
      if (event.key === 'Escape' && open) {
        event.stopPropagation()
        onClose()
        triggerRef.current?.focus()
      }
    }}>
      <button
        ref={triggerRef}
        type="button"
        className={`reasoning-control__trigger${open ? ' reasoning-control__trigger--open' : ''}`}
        aria-label={`思考程度：${labels[selected] || selected}`}
        aria-expanded={open}
        aria-haspopup="dialog"
        disabled={disabled}
        onClick={onToggle}
        title="调整思考程度"
      >
        <Zap size={13} strokeWidth={1.7} aria-hidden="true" />
        <span>{labels[selected] || selected}</span>
        <ChevronDown size={12} aria-hidden="true" />
      </button>
      {open && (
        <div className="reasoning-control__popover" role="dialog" aria-label="调整思考程度">
          <div className="reasoning-control__heading">
            <Zap size={15} strokeWidth={1.6} aria-hidden="true" />
            <span className="reasoning-control__model" title={model}>思考程度</span>
            <span className="reasoning-control__level">{labels[selected] || selected}</span>
          </div>
          {levels.length < 2 ? <p className="reasoning-control__fixed">当前模型可用的思考程度只有“{labels[selected] || selected}”。</p> : <div className="reasoning-control__slider" style={{ '--reasoning-position': position } as CSSProperties}>
            <div className="reasoning-control__fill" />
            <div className="reasoning-control__dots" aria-hidden="true">
              {levels.map((level, dotIndex) => <span key={level} className={dotIndex <= index ? 'is-active' : ''} />)}
            </div>
            <input
              autoFocus
              type="range"
              min={0}
              max={levels.length > 1 ? levels.length - 1 : 2}
              step={1}
              value={levels.length > 1 ? index : 1}
              aria-label="思考程度"
              aria-valuetext={labels[selected] || selected}
              disabled={disabled || saving}
              onChange={(event) => setPreview(levels[Number(event.currentTarget.value)])}
              onPointerUp={(event) => void commit(levels[Number(event.currentTarget.value)])}
              onPointerCancel={() => { if (!awaitingEffort.current) setPreview(null) }}
              onKeyUp={(event) => {
                if (['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Home', 'End', 'PageUp', 'PageDown'].includes(event.key)) {
                  void commit(levels[Number(event.currentTarget.value)])
                }
              }}
              onBlur={(event) => void commit(levels[Number(event.currentTarget.value)])}
            />
          </div>}
        </div>
      )}
    </div>
  )
}

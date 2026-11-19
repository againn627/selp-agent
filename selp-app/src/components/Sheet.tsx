import { useEffect, useState, type ReactNode } from 'react'
import { Icon } from '../icons'

interface SheetProps {
  open: boolean
  title?: string
  /** 标题下的一行说明，如任务页弹窗里的所属项目。 */
  description?: ReactNode
  onClose: () => void
  children: ReactNode
  footer?: ReactNode
}

/** 底部抽屉：手机端的弹层统一用这个，避免另造模态框。 */
export function Sheet({ open, title, description, onClose, children, footer }: SheetProps) {
  useEffect(() => {
    if (!open) return
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open, onClose])

  if (!open) return null
  return (
    <div className="sheet-mask" onClick={onClose} role="presentation">
      <div className="sheet" onClick={(e) => e.stopPropagation()}>
        {title !== undefined && (
          <div className="sheet__head">
            <div className="sheet__heading">
              <h2>{title}</h2>
              {description && <p className="sheet__description">{description}</p>}
            </div>
            <button className="sheet__close" onClick={onClose} aria-label="关闭"><Icon name="x" size={17} /></button>
          </div>
        )}
        <div className="sheet__body">{children}</div>
        {footer && <div className="sheet__foot">{footer}</div>}
      </div>
    </div>
  )
}

export interface ActionItem {
  key: string
  label: string
  icon?: string
  hint?: string
  danger?: boolean
  disabled?: boolean
}

export function ActionSheet({ open, title, description, items, onPick, onClose }: {
  open: boolean
  title?: string
  description?: ReactNode
  items: ActionItem[]
  onPick: (key: string) => void
  onClose: () => void
}) {
  return (
    <Sheet open={open} title={title} description={description} onClose={onClose}>
      <ul className="action-list">
        {items.map((item) => (
          <li key={item.key}>
            <button
              className={`action-item ${item.danger ? 'action-item--danger' : ''}`}
              disabled={item.disabled}
              onClick={() => onPick(item.key)}
            >
              {item.icon && <span className="action-item__icon"><Icon name={item.icon} size={16} /></span>}
              <span className="action-item__label">{item.label}</span>
              {item.hint && <span className="action-item__hint">{item.hint}</span>}
            </button>
          </li>
        ))}
      </ul>
    </Sheet>
  )
}

export function PromptSheet({ open, title, label, placeholder, initialValue = '', confirmText = '确定', onCancel, onSubmit }: {
  open: boolean
  title: string
  label?: string
  placeholder?: string
  initialValue?: string
  confirmText?: string
  onCancel: () => void
  onSubmit: (value: string) => void
}) {
  const [value, setValue] = useState(initialValue)
  useEffect(() => { if (open) setValue(initialValue) }, [open, initialValue])

  const submit = () => {
    const trimmed = value.trim()
    if (!trimmed) return
    onSubmit(trimmed)
  }

  return (
    <Sheet
      open={open}
      title={title}
      onClose={onCancel}
      footer={(
        <>
          <button className="btn-ghost sheet__btn" onClick={onCancel}>取消</button>
          <button className="btn-primary sheet__btn" onClick={submit} disabled={!value.trim()}>{confirmText}</button>
        </>
      )}
    >
      <form className="field-stack" onSubmit={(e) => { e.preventDefault(); submit() }}>
        <label className="field">
          {label && <span className="field__label">{label}</span>}
          <input
            value={value}
            onChange={(e) => setValue(e.target.value)}
            placeholder={placeholder}
            autoFocus
          />
        </label>
      </form>
    </Sheet>
  )
}

export function ConfirmSheet({ open, title, message, confirmText = '确定', danger, onCancel, onConfirm }: {
  open: boolean
  title: string
  message: string
  confirmText?: string
  danger?: boolean
  onCancel: () => void
  onConfirm: () => void
}) {
  return (
    <Sheet
      open={open}
      title={title}
      onClose={onCancel}
      footer={(
        <>
          <button className="btn-ghost sheet__btn" onClick={onCancel}>取消</button>
          <button
            className={`sheet__btn ${danger ? 'btn-danger' : 'btn-primary'}`}
            onClick={onConfirm}
          >{confirmText}</button>
        </>
      )}
    >
      <p className="sheet__message">{message}</p>
    </Sheet>
  )
}

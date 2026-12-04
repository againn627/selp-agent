interface Props {
  text: string
  tone?: 'error' | 'warning'
  action?: { label: string; onClick: () => void; disabled?: boolean; title?: string }
}

/** 一轮任务底部的状态提示与恢复入口。 */
export default function TaskNotice({ text, tone = 'error', action }: Props) {
  return (
    <div className={`turn-error${tone === 'warning' ? ' turn-error--warning' : ''}`} role="status">
      <span className="turn-error__text">{text}</span>
      {action && <button type="button" className="turn-error__retry" onClick={action.onClick}
        disabled={action.disabled} title={action.title}>{action.label}</button>}
    </div>
  )
}

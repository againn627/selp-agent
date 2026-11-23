import { useEffect, useState } from 'react'

type CloseChoice = 'tray' | 'quit'

/** 关闭窗口时的自绘确认框，样式跟项目其它弹窗一致。由主进程 close 事件触发。 */
export default function CloseChoiceDialog() {
  const [open, setOpen] = useState(false)
  const [remember, setRemember] = useState(false)

  useEffect(() => {
    return window.electronAPI?.onCloseRequest(() => {
      setRemember(false)
      setOpen(true)
    })
  }, [])

  useEffect(() => {
    if (!open) return
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault()
        cancel()
      }
    }
    window.addEventListener('keydown', onKey, true)
    return () => window.removeEventListener('keydown', onKey, true)
  }, [open])

  if (!open) return null

  const submit = (action: CloseChoice) => {
    setOpen(false)
    window.electronAPI?.submitCloseChoice(action, remember)
  }
  const cancel = () => {
    setOpen(false)
    window.electronAPI?.submitCloseChoice('ask', false)
  }

  return (
    <div className="dialog-overlay" onClick={cancel}>
      <div className="dialog close-choice-dialog" onClick={(e) => e.stopPropagation()}>
        <div className="dialog__header">
          <span className="dialog__title">关闭 Selp Agent</span>
        </div>
        <div className="dialog__body">
          <div className="close-choice__message">关闭窗口后希望怎么做？</div>
          <div className="close-choice__hint">
            最小化到托盘后，任务会在后台继续运行，通知照常弹出；双击托盘图标或菜单可恢复窗口。
          </div>
          <label className="close-choice__remember">
            <input
              type="checkbox"
              checked={remember}
              onChange={(e) => setRemember(e.target.checked)}
            />
            记住我的选择，以后不再询问
          </label>
        </div>
        <div className="dialog__footer">
          <button className="btn btn--ghost" onClick={cancel}>取消</button>
          <button className="btn btn--secondary" onClick={() => submit('quit')}>直接退出</button>
          <button className="btn btn--primary" onClick={() => submit('tray')}>最小化到托盘</button>
        </div>
      </div>
    </div>
  )
}

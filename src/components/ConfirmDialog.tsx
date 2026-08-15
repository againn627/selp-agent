import { useUIStore } from '@/stores/uiStore'

export default function ConfirmDialog() {
  const { confirmDialog, closeConfirm } = useUIStore()
  if (!confirmDialog) return null

  const { message, confirmText, cancelText, danger, onConfirm } = confirmDialog

  const handleConfirm = () => {
    onConfirm()
    closeConfirm()
  }

  return (
    <div className="dialog-overlay" onClick={closeConfirm}>
      <div className="dialog confirm-dialog" onClick={(e) => e.stopPropagation()}>
        <div className="dialog__body">
          <div className="confirm-dialog__message">{message}</div>
        </div>
        <div className="dialog__footer">
          <button className="btn btn--ghost" onClick={closeConfirm}>
            {cancelText || '取消'}
          </button>
          <button
            className={`btn ${danger ? 'btn--danger' : 'btn--primary'}`}
            onClick={handleConfirm}
          >
            {confirmText || '确认'}
          </button>
        </div>
      </div>
    </div>
  )
}

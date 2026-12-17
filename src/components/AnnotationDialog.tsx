import { useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { Trash2 } from 'lucide-react'
import { useAnnotationStore } from '@/stores/annotationStore'
import '@/styles/annotation.css'

/** 极简备注气泡：只有一个可撑高的输入框 + 删除 + 取消/保存，无标题、无来源行。 */
export default function AnnotationDialog() {
  const dialog = useAnnotationStore((state) => state.dialog)
  const closeDialog = useAnnotationStore((state) => state.closeDialog)
  const add = useAnnotationStore((state) => state.add)
  const updateNote = useAnnotationStore((state) => state.updateNote)
  const remove = useAnnotationStore((state) => state.remove)
  const [note, setNote] = useState('')
  const [saving, setSaving] = useState(false)
  const panelRef = useRef<HTMLDivElement>(null)

  const editing = dialog?.mode === 'edit' ? dialog.annotation : null
  const capture = dialog?.mode === 'create' ? dialog.capture : null

  useEffect(() => {
    if (!dialog) return
    setNote(dialog.mode === 'edit' ? dialog.annotation.note_text : '')
    setSaving(false)
  }, [dialog])

  // 点击外部或窗口失焦时关闭；不自动聚焦 textarea，避免清掉原文的选中态。
  useEffect(() => {
    if (!dialog) return
    const close = () => closeDialog()
    const outside = (event: PointerEvent) => {
      if (!panelRef.current?.contains(event.target as Node)) close()
    }
    document.addEventListener('pointerdown', outside, true)
    window.addEventListener('blur', close)
    return () => {
      document.removeEventListener('pointerdown', outside, true)
      window.removeEventListener('blur', close)
    }
  }, [dialog, closeDialog])

  if (!dialog) return null

  const save = async () => {
    if (saving) return
    setSaving(true)
    if (editing) {
      await updateNote(editing.id, note)
    } else if (capture) {
      await add({
        session_id: capture.session_id,
        message_id: capture.message_id,
        target_path: capture.target_path,
        anchor_start: capture.anchor_start,
        anchor_end: capture.anchor_end,
        selected_text: capture.text,
        note_text: note,
      })
    }
    closeDialog()
  }

  const doDelete = async () => {
    if (!editing || saving) return
    setSaving(true)
    await remove(editing.id)
    closeDialog()
  }

  return createPortal(
    <div className="annotation-dialog-backdrop" onMouseDown={(e) => e.preventDefault()}>
      <div className="annotation-dialog" ref={panelRef} role="dialog" aria-label="文字备注">
        <textarea
          className="annotation-dialog__input"
          value={note}
          onChange={(e) => setNote(e.target.value)}
          onKeyDown={(e) => {
            if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') { e.preventDefault(); void save() }
            if (e.key === 'Escape') { e.preventDefault(); closeDialog() }
          }}
          placeholder="写下备注…"
          rows={2}
        />
        <div className="annotation-dialog__foot">
          {editing ? (
            <button className="annotation-dialog__delete" type="button" title="删除备注" aria-label="删除备注" onClick={() => void doDelete()} disabled={saving}>
              <Trash2 size={14} />
            </button>
          ) : <span />}
          <div className="annotation-dialog__actions">
            <button type="button" onClick={closeDialog} disabled={saving}>取消</button>
            <button type="button" className="annotation-dialog__save" onClick={() => void save()} disabled={saving}>
              {saving ? '保存中…' : '保存'}
            </button>
          </div>
        </div>
      </div>
    </div>,
    document.body,
  )
}

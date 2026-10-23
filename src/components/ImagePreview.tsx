import { useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { X } from 'lucide-react'
import '@/styles/imagePreview.css'

interface Props {
  path: string
  name: string
  preview?: string
  /** 网络图片：preview 已是完整地址，直接展示，不读取本地文件。 */
  remote?: boolean
  onClose: () => void
}

export default function ImagePreview({ path, name, preview, remote, onClose }: Props) {
  const [image, setImage] = useState(preview || '')
  const [error, setError] = useState(false)
  const closeRef = useRef<HTMLButtonElement>(null)
  const onCloseRef = useRef(onClose)
  onCloseRef.current = onClose

  useEffect(() => {
    let disposed = false
    setImage(preview || '')
    setError(false)
    if (remote) return () => { disposed = true }
    if (!window.electronAPI) {
      setError(true)
      return
    }
    void window.electronAPI.readAttachmentPreview(path, true)
      .then((result) => {
        if (disposed) return
        if (result) setImage(result)
        else setError(true)
      })
      .catch(() => { if (!disposed) setError(true) })
    return () => { disposed = true }
  }, [path, preview, remote])

  useEffect(() => {
    const previousFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null
    closeRef.current?.focus()
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onCloseRef.current()
    }
    window.addEventListener('keydown', onKeyDown)
    return () => {
      window.removeEventListener('keydown', onKeyDown)
      previousFocus?.focus()
    }
  }, [])

  return createPortal(
    <div className="image-preview__overlay" onMouseDown={(event) => {
      if (event.target === event.currentTarget) onClose()
    }}>
      <section className="image-preview__dialog" role="dialog" aria-modal="true" aria-labelledby="image-preview-title">
        <div className="image-preview__header">
          <span id="image-preview-title" title={path}>{name}</span>
          <button ref={closeRef} type="button" onClick={onClose} aria-label="关闭图片预览"><X size={18} /></button>
        </div>
        <div className="image-preview__body">
          {image ? <img src={image} alt={name} /> : <span>{error ? '图片无法预览' : '正在加载图片…'}</span>}
        </div>
      </section>
    </div>,
    document.body,
  )
}

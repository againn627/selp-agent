import { useEffect } from 'react'
import { createPortal } from 'react-dom'
import { Icon } from '../icons'

/** 全屏看大图：点图片/遮罩或按 Esc 关闭。图片来自本地 objectURL，不额外请求后端。 */
export function ImageLightbox({ src, name, onClose }: { src: string; name?: string; onClose: () => void }) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  return createPortal(
    <div className="lightbox" onClick={onClose} role="presentation">
      <div className="lightbox__bar" onClick={(e) => e.stopPropagation()}>
        <span className="lightbox__name">{name || '图片预览'}</span>
        <button className="lightbox__close" onClick={onClose} aria-label="关闭预览"><Icon name="x" size={22} /></button>
      </div>
      <img className="lightbox__img" src={src} alt={name || '图片预览'} onClick={(e) => e.stopPropagation()} />
      <div className="lightbox__hint">点击空白处关闭</div>
    </div>,
    document.body,
  )
}

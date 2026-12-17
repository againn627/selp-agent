import { useEffect, useRef, useState } from 'react'
import { MessageSquareQuote, X } from 'lucide-react'
import { useAnnotationStore } from '@/stores/annotationStore'
import { focusAnnotation } from '@/utils/annotationDom'
import { sortAnnotations } from '@/utils/annotationPayload'
import type { Annotation } from '@/types'

/** chip 序号与正文角标一致：同一来源里按创建时间、锚点排序后的位次。 */
function chipNumber(ann: Annotation, pending: Annotation[]): number {
  const index = sortAnnotations(pending).findIndex((item) => item.id === ann.id)
  return index < 0 ? 0 : index + 1
}

export default function AnnotationChips() {
  const annotations = useAnnotationStore((state) => state.annotations)
  const sentIds = useAnnotationStore((state) => state.sentIds)
  const excludedIds = useAnnotationStore((state) => state.excludedIds)
  const exclude = useAnnotationStore((state) => state.exclude)
  const remove = useAnnotationStore((state) => state.remove)
  const focusId = useAnnotationStore((state) => state.focusId)
  const sessionId = useAnnotationStore((state) => state.loadedSession)
  const [expanded, setExpanded] = useState(false)
  const cardRefs = useRef<Record<string, HTMLDivElement | null>>({})

  const pending = annotations.filter((ann) =>
    (ann.session_id === sessionId || !ann.session_id)
    && !sentIds.includes(ann.id)
    && !excludedIds.includes(ann.id)
  )

  // 点正文角标时自动展开并滚动到对应引用卡。
  useEffect(() => {
    if (!focusId) return
    setExpanded(true)
    const frame = requestAnimationFrame(() => {
      cardRefs.current[focusId]?.scrollIntoView({ block: 'nearest', behavior: 'smooth' })
    })
    return () => cancelAnimationFrame(frame)
  }, [focusId])

  if (pending.length === 0) return null

  return (
    <div className={`annotation-chips ${expanded ? 'annotation-chips--expanded' : ''}`}>
      <button
        type="button"
        className="annotation-chips__toggle"
        onClick={() => setExpanded((value) => !value)}
      >
        <MessageSquareQuote size={13} />
        <span>引用 {pending.length}</span>
        <span className={`annotation-chips__chevron ${expanded ? 'is-open' : ''}`}>›</span>
      </button>
      {expanded && (
        <div className="annotation-chips__list">
          {pending.map((ann) => {
            const no = chipNumber(ann, pending)
            return (
              <div
                className={`annotation-chip ${focusId === ann.id ? 'annotation-chip--focus' : ''}`}
                key={ann.id}
                ref={(node) => { cardRefs.current[ann.id] = node }}
                title={`引用原文：${ann.selected_text}`}
              >
                <button
                  type="button"
                  className="annotation-chip__quote"
                  onClick={() => void focusAnnotation(ann)}
                >
                  <span className="annotation-chip__no">{no}</span>
                  <span className="annotation-chip__text">{ann.selected_text}</span>
                </button>
                <button
                  type="button"
                  className="annotation-chip__remove"
                  title="移除引用"
                  aria-label="移除引用"
                  onClick={() => { void remove(ann.id); exclude(ann.id) }}
                ><X size={11} /></button>
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}

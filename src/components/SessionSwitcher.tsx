import { useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { LoaderCircle } from 'lucide-react'
import { useSessionStore } from '@/stores/sessionStore'
import { useAppStore } from '@/stores/appStore'
import { useRecentSessions, lastTalkAt, RECENT_LIMIT } from '@/utils/recentSessions'
import { activateSession } from '@/utils/openSession'
import { formatCompactTime } from '@/utils/timeLabel'

/**
 * Ctrl+Tab 会话切换浮层：
 * Ctrl+Tab 唤出浮层并停在当前会话上，按住 Ctrl 连按 Tab 继续往后走，松开 Ctrl 确认，Esc 取消。
 * 列表来源与侧栏“最近”完全一致（同一个 hook、同一个数量），避免两处顺序不一致。
 */
export default function SessionSwitcher() {
  const recent = useRecentSessions(RECENT_LIMIT, true)
  const currentSessionId = useSessionStore((state) => state.currentSessionId)
  const sessionNotices = useSessionStore((state) => state.sessionNotices)
  const projects = useAppStore((state) => state.projects)
  const [open, setOpen] = useState(false)
  const [index, setIndex] = useState(0)

  /**
   * 键盘监听的判断全部走这个可变对象，而不是 React 状态：
   * keydown/keyup 是同一毫秒内连续发生的，等一次重渲染会读到旧值（Esc 取消后松 Ctrl 仍会切会话）。
   * state 只负责画面，这里才是真正的“当前状态”。
   */
  const live = useRef({ open: false, index: 0, armed: false })
  const itemsRef = useRef(recent)
  itemsRef.current = recent
  const currentRef = useRef(currentSessionId)
  currentRef.current = currentSessionId

  const showList = (nextIndex: number) => {
    live.current = { open: true, index: nextIndex, armed: true }
    setIndex(nextIndex)
    setOpen(true)
  }

  const hide = () => {
    live.current.open = false
    live.current.armed = false
    setOpen(false)
  }

  useEffect(() => {
    const confirm = () => {
      const { open: isOpen, index: pickedIndex, armed } = live.current
      if (!isOpen || !armed) return
      const target = itemsRef.current[pickedIndex]
      hide()
      if (target && target.id !== currentRef.current) {
        void activateSession(target.id).catch(() => undefined)
      }
    }

    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && live.current.open) {
        event.preventDefault()
        event.stopPropagation()
        hide()
        return
      }
      if (event.key !== 'Tab' || !event.ctrlKey || event.altKey || event.metaKey) return
      const list = itemsRef.current
      if (list.length < 2) return
      // 必须拦下：否则焦点会跳到下一个可聚焦元素，输入框里尤其明显。
      event.preventDefault()
      const step = event.shiftKey ? -1 : 1
      // 首次唤出停在当前会话上；确认就等于不动，继续按 Tab 才往后走。
      if (!live.current.open) {
        const at = list.findIndex((session) => session.id === currentRef.current)
        showList(at < 0 ? 0 : at)
        return
      }
      const next = (live.current.index + step + list.length) % list.length
      live.current.index = next
      setIndex(next)
    }

    const onKeyUp = (event: KeyboardEvent) => {
      if (event.key !== 'Control') return
      confirm()
    }

    const onBlur = () => {
      live.current.open = false
      live.current.armed = false
      setOpen(false)
    }

    window.addEventListener('keydown', onKeyDown, true)
    window.addEventListener('keyup', onKeyUp, true)
    window.addEventListener('blur', onBlur)
    return () => {
      window.removeEventListener('keydown', onKeyDown, true)
      window.removeEventListener('keyup', onKeyUp, true)
      window.removeEventListener('blur', onBlur)
    }
  }, [])

  if (!open) return null

  const timeOf = (session: (typeof recent)[number]) => formatCompactTime(lastTalkAt(session))
  const projectNameOf = (session: (typeof recent)[number]) => projects.find((project) => project.hash_id === session.project_id)?.name || ''

  return createPortal(
    <div className="session-switcher-backdrop" onMouseDown={hide}>
      <div
        className="session-switcher"
        role="dialog"
        aria-label="切换会话"
        onMouseDown={(event) => event.stopPropagation()}
      >
        <div className="session-switcher__hint">松开 Ctrl 切换到选中的会话</div>
        {recent.map((session, i) => {
          const isCurrent = session.id === currentSessionId
          return (
            <div
              key={session.id}
              className={`session-switcher__item ${i === index ? 'session-switcher__item--active' : ''}`}
              onMouseEnter={() => { live.current.index = i; setIndex(i) }}
              onClick={() => {
                live.current.index = i
                live.current.armed = true
                confirmNow()
              }}
            >
              {/* 状态位固定宽度：只有运行中转圈或未读色点，没状态就留空，不显示常驻灰点。 */}
              <span className="session-switcher__status">
                {session.running
                  ? <LoaderCircle className="session-switcher__spinner" size={13} aria-label="正在运行" />
                  : sessionNotices[session.id]
                    ? <span className={`session-switcher__dot session-switcher__dot--${sessionNotices[session.id]}`} aria-hidden="true" />
                    : null}
              </span>
              <span className="session-switcher__info">
                <span className="session-switcher__title">{session.title}</span>
                {projectNameOf(session) && <span className="session-switcher__project">{projectNameOf(session)}</span>}
              </span>
              {isCurrent && <span className="session-switcher__current">当前</span>}
              <span className="session-switcher__time">{timeOf(session)}</span>
            </div>
          )
        })}
      </div>
    </div>,
    document.body,
  )

  function confirmNow() {
    const target = itemsRef.current[live.current.index]
    hide()
    if (target && target.id !== currentRef.current) {
      void activateSession(target.id).catch(() => undefined)
    }
  }
}

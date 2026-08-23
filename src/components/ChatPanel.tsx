import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { ArrowDown, LoaderCircle, MessagesSquare } from 'lucide-react'
import { useChatStore } from '@/stores/chatStore'
import { useSessionStore } from '@/stores/sessionStore'
import type { ChatBubble as ChatBubbleType } from '@/types'
import ChatBubble from './ChatBubble'
import InputBar from './InputBar'

const RETRYABLE_TOOLS = new Set([
  'read_file',
  'list_files',
  'glob_files',
  'grep_files',
  'web_fetch',
  'read_memory',
  'read_skill',
  'call_agent',
])

interface ChatTurn {
  id: number
  user?: ChatBubbleType
  items: ChatBubbleType[]
}

function groupIntoTurns(bubbles: ChatBubbleType[]): ChatTurn[] {
  const turns: ChatTurn[] = []
  let current: ChatTurn | null = null

  for (const bubble of bubbles) {
    if (bubble.role === 'user') {
      current = { id: bubble.id, user: bubble, items: [] }
      turns.push(current)
      continue
    }

    if (!current) {
      current = { id: bubble.id, items: [] }
      turns.push(current)
    }

    current.items.push(bubble)
  }

  return turns
}

function ProcessGroup({ items, active, answerComplete }: { items: ChatBubbleType[]; active: boolean; answerComplete: boolean }) {
  const running = active || items.some((item) => item.loading)
  const [expanded, setExpanded] = useState(!answerComplete || running)

  useEffect(() => {
    if (running) setExpanded(true)
    else if (answerComplete) setExpanded(false)
  }, [running, answerComplete])

  if (items.length === 0) return null

  return (
    <div className={`process-group ${expanded ? 'process-group--expanded' : ''}`}>
      <button className="process-group__summary" onClick={() => setExpanded(!expanded)}>
        <span className={`disclosure-icon ${expanded ? 'disclosure-icon--open' : ''}`} aria-hidden="true" />
        {running && <span className="process-group__indicator process-group__indicator--running" aria-hidden="true" />}
        <span>{running ? '正在处理' : `已完成 ${items.length} 个步骤`}</span>
      </button>
      {expanded && (
        <div className="process-group__content">
          {items.map((item) => <ChatBubble key={item.id} bubble={item} showMeta={false} />)}
        </div>
      )}
    </div>
  )
}

export default function ChatPanel() {
  const bubbles = useChatStore((state) => state.bubbles)
  const loading = useChatStore((state) => state.loading)
  const statusText = useChatStore((state) => state.statusText)
  const loadingOlderMessages = useChatStore((state) => state.loadingOlderMessages)
  const hasMoreMessages = useChatStore((state) => state.hasMoreMessages)
  const loadOlderMessages = useChatStore((state) => state.loadOlderMessages)
  const loadUntilMessage = useChatStore((state) => state.loadUntilMessage)
  const turnSummaries = useChatStore((state) => state.turnSummaries)
  const startEditing = useChatStore((state) => state.startEditing)
  const messageSessionId = useChatStore((state) => state.messageSessionId)
  const currentSessionId = useSessionStore((state) => state.currentSessionId)
  const sessions = useSessionStore((state) => state.sessions)
  const scrollRef = useRef<HTMLDivElement>(null)
  const atBottomRef = useRef(true)
  const prependScrollRef = useRef<{ height: number; top: number } | null>(null)
  const turnRefs = useRef(new Map<number, HTMLElement>())
  const [showScrollToBottom, setShowScrollToBottom] = useState(false)
  const [activeTurnId, setActiveTurnId] = useState<number | null>(null)
  const [hoveredTurn, setHoveredTurn] = useState<{ text: string; top: number; left: number } | null>(null)
  const turns = useMemo(() => groupIntoTurns(bubbles), [bubbles])

  const scrollToBottom = (behavior: ScrollBehavior = 'smooth') => {
    const element = scrollRef.current
    if (!element) return
    atBottomRef.current = true
    setShowScrollToBottom(false)
    element.scrollTo({ top: element.scrollHeight, behavior })
  }

  const updateActiveTurn = () => {
    const element = scrollRef.current
    if (!element || turns.length === 0) return
    const top = element.getBoundingClientRect().top + 120
    let visibleId = turns[0].id
    for (const turn of turns) {
      const node = turnRefs.current.get(turn.id)
      if (node && node.getBoundingClientRect().top <= top) visibleId = turn.id
    }
    setActiveTurnId((current) => current === visibleId ? current : visibleId)
  }

  useLayoutEffect(() => {
    const pending = prependScrollRef.current
    const element = scrollRef.current
    if (!pending || !element) return
    element.scrollTop = pending.top + element.scrollHeight - pending.height
    prependScrollRef.current = null
  }, [bubbles])

  useEffect(() => {
    if (atBottomRef.current && scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight
    }
    updateActiveTurn()
  }, [bubbles])

  // 发送新消息时无论之前停留在哪一轮，都回到底部查看最新回复。
  useEffect(() => {
    if (loading) scrollToBottom()
  }, [loading])

  // 切换会话并完成消息加载后，从底部开始浏览最新内容。
  useEffect(() => {
    if (!messageSessionId || messageSessionId !== currentSessionId) return
    atBottomRef.current = true
    setShowScrollToBottom(false)
    requestAnimationFrame(() => scrollToBottom('auto'))
  }, [messageSessionId, currentSessionId])

  const handleScroll = () => {
    if (!scrollRef.current) return
    const element = scrollRef.current
    atBottomRef.current = element.scrollHeight - element.scrollTop - element.clientHeight < 30
    setShowScrollToBottom(!atBottomRef.current)
    updateActiveTurn()
    if (
      element.scrollTop < 80
      && hasMoreMessages
      && !loadingOlderMessages
      && currentSessionId
    ) {
      prependScrollRef.current = { height: element.scrollHeight, top: element.scrollTop }
      void loadOlderMessages(currentSessionId)
        .then((loaded) => {
          if (!loaded) prependScrollRef.current = null
        })
        .catch(() => {
          prependScrollRef.current = null
        })
    }
  }

  const currentSession = sessions.find((session) => session.id === currentSessionId)

  const showTurnTooltip = (event: React.MouseEvent<HTMLButtonElement>, label: string) => {
    const shell = event.currentTarget.closest('.chat-scroll-shell')
    if (!shell) return
    const buttonRect = event.currentTarget.getBoundingClientRect()
    const shellRect = shell.getBoundingClientRect()
    setHoveredTurn({
      text: label,
      top: buttonRect.top - shellRect.top + buttonRect.height / 2,
      left: buttonRect.right - shellRect.left + 10,
    })
  }

  const jumpToTurn = async (turnId: number) => {
    if (currentSessionId && !turnRefs.current.has(turnId)) {
      await loadUntilMessage(currentSessionId, turnId)
      await new Promise<void>((resolve) => requestAnimationFrame(() => resolve()))
    }
    const node = turnRefs.current.get(turnId)
    if (!node) return
    node.scrollIntoView({ behavior: 'smooth', block: 'start' })
    setActiveTurnId(turnId)
  }

  return (
    <div className="chat-area">
      <div className="chat-header">
        <MessagesSquare className="chat-header__icon" size={16} strokeWidth={1.8} aria-hidden="true" />
        <span className="chat-header__title" title={currentSession?.title || 'Selp Agent'}>
          {currentSession?.title || 'Selp Agent'}
        </span>
      </div>

      <div className="chat-scroll-shell">
        {turnSummaries.length > 1 && (
          <nav className="chat-turn-nav" aria-label="会话轮次导航">
            {turnSummaries.map((summary, index) => (
              <button
                key={summary.id}
                className={`chat-turn-nav__item ${activeTurnId === summary.id ? 'chat-turn-nav__item--active' : ''}`}
                onClick={() => void jumpToTurn(summary.id)}
                onMouseEnter={(event) => showTurnTooltip(event, `第 ${index + 1} 轮${summary.content ? `：${summary.content.slice(0, 60)}` : ''}`)}
                onFocus={(event) => showTurnTooltip(event, `第 ${index + 1} 轮${summary.content ? `：${summary.content.slice(0, 60)}` : ''}`)}
                onMouseLeave={() => setHoveredTurn(null)}
                onBlur={() => setHoveredTurn(null)}
                aria-label={`第 ${index + 1} 轮${summary.content ? `：${summary.content.slice(0, 60)}` : ''}`}
              >
                <span aria-hidden="true" />
              </button>
            ))}
          </nav>
        )}

        {hoveredTurn && (
          <div
            className="chat-turn-tooltip"
            style={{ top: hoveredTurn.top, left: hoveredTurn.left }}
            role="status"
          >
            {hoveredTurn.text}
          </div>
        )}

        <div className="chat-panel" ref={scrollRef} onScroll={handleScroll}>
          {turns.length === 0 && !loading && <div className="chat-empty">开始与 AI 对话</div>}
          {loadingOlderMessages && <div className="chat-history-loading">正在加载更早消息...</div>}
          <div className="chat-thread">
            {turns.map((turn, index) => {
              const active = loading && index === turns.length - 1
              const lastItem = turn.items[turn.items.length - 1]
              const answer = !active && lastItem?.role === 'assistant' ? lastItem : undefined
              const process = answer ? turn.items.slice(0, -1) : turn.items
              const canEdit = Boolean(
                turn.user?.message_id
                && !loading
                && index === turns.length - 1
                && turn.items.every((item) => (
                  item.role !== 'tool' || RETRYABLE_TOOLS.has(item.tool_name || '')
                )),
              )

              return (
                <section
                  className="chat-turn"
                  key={turn.id}
                  ref={(node) => {
                    if (node) turnRefs.current.set(turn.id, node)
                    else turnRefs.current.delete(turn.id)
                  }}
                >
                  {turn.user && (
                    <ChatBubble
                      bubble={turn.user}
                      canEdit={canEdit}
                      onEdit={() => startEditing(currentSessionId, turn.user!.message_id!, turn.user!.content)}
                    />
                  )}
                  <ProcessGroup items={process} active={active} answerComplete={Boolean(answer)} />
                  {answer && <ChatBubble bubble={answer} />}
                </section>
              )
            })}
          </div>
        </div>

        {showScrollToBottom && (
          <button
            className="chat-scroll-bottom"
            onClick={() => scrollToBottom()}
            title="回到底部"
            aria-label="回到底部"
          >
            <ArrowDown size={18} strokeWidth={1.8} />
          </button>
        )}
      </div>

      {statusText === '上下文压缩中' && (
        <div className="chat-compression-status" role="status" aria-live="polite">
          <LoaderCircle className="chat-compression-status__spinner" size={15} strokeWidth={2} />
          <span>上下文压缩中</span>
        </div>
      )}
      <InputBar />
    </div>
  )
}

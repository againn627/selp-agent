import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useChatStore } from '@/stores/chatStore'
import { useSessionStore } from '@/stores/sessionStore'
import type { ChatBubble as ChatBubbleType } from '@/types'
import ChatBubble from './ChatBubble'
import InputBar from './InputBar'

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
  const loadingOlderMessages = useChatStore((state) => state.loadingOlderMessages)
  const hasMoreMessages = useChatStore((state) => state.hasMoreMessages)
  const loadOlderMessages = useChatStore((state) => state.loadOlderMessages)
  const currentSessionId = useSessionStore((state) => state.currentSessionId)
  const sessions = useSessionStore((state) => state.sessions)
  const scrollRef = useRef<HTMLDivElement>(null)
  const atBottomRef = useRef(true)
  const prependScrollRef = useRef<{ height: number; top: number } | null>(null)
  const turns = useMemo(() => groupIntoTurns(bubbles), [bubbles])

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
  }, [bubbles])

  const handleScroll = () => {
    if (!scrollRef.current) return
    const element = scrollRef.current
    atBottomRef.current = element.scrollHeight - element.scrollTop - element.clientHeight < 30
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

  return (
    <div className="chat-area">
      <div className="chat-header">
        <span className="chat-header__title" title={currentSession?.title || 'Selp Agent'}>
          {currentSession?.title || 'Selp Agent'}
        </span>
      </div>

      <div className="chat-panel" ref={scrollRef} onScroll={handleScroll}>
        {turns.length === 0 && !loading && <div className="chat-empty">开始与 AI 对话</div>}
        {loadingOlderMessages && <div className="chat-history-loading">正在加载更早消息...</div>}
        <div className="chat-thread">
          {turns.map((turn, index) => {
            const active = loading && index === turns.length - 1
            const lastItem = turn.items[turn.items.length - 1]
            const answer = !active && lastItem?.role === 'assistant' ? lastItem : undefined
            const process = answer ? turn.items.slice(0, -1) : turn.items

            return (
              <section className="chat-turn" key={turn.id}>
                {turn.user && <ChatBubble bubble={turn.user} />}
                <ProcessGroup items={process} active={active} answerComplete={Boolean(answer)} />
                {answer && <ChatBubble bubble={answer} />}
              </section>
            )
          })}
        </div>
      </div>

      <InputBar />
    </div>
  )
}

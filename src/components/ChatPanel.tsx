import { useRef, useEffect } from 'react'
import { useChatStore } from '@/stores/chatStore'
import { useSessionStore } from '@/stores/sessionStore'
import ChatBubble from './ChatBubble'
import InputBar from './InputBar'

export default function ChatPanel() {
  const bubbles = useChatStore((s) => s.bubbles)
  const loading = useChatStore((s) => s.loading)
  const currentSessionId = useSessionStore((s) => s.currentSessionId)
  const sessions = useSessionStore((s) => s.sessions)

  const scrollRef = useRef<HTMLDivElement>(null)
  const atBottomRef = useRef(true)

  // 自动滚动到底部
  useEffect(() => {
    if (atBottomRef.current && scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight
    }
  }, [bubbles])

  const handleScroll = () => {
    if (!scrollRef.current) return
    const el = scrollRef.current
    atBottomRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 30
  }

  const currentSession = sessions.find((s) => s.id === currentSessionId)

  return (
    <div className="chat-area">
      <div className="chat-header">
        <span className="chat-header__title">{currentSession?.title || 'Selp Agent'}</span>
      </div>

      <div className="chat-panel" ref={scrollRef} onScroll={handleScroll}>
        {bubbles.length === 0 && !loading && (
          <div style={{
            flex: 1, display: 'flex', alignItems: 'center', justifyContent: 'center',
            color: 'var(--text-dim)', fontSize: 'var(--font-lg)',
          }}>
            开始与 AI 对话
          </div>
        )}
        {bubbles.map((b) => (
          <ChatBubble key={b.id} bubble={b} />
        ))}
      </div>

      <InputBar />
    </div>
  )
}

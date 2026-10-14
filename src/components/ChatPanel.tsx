import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { ArrowDown, Atom, ChevronDown, FileText, LoaderCircle, MessagesSquare, Terminal, Wrench } from 'lucide-react'
import { useChatStore } from '@/stores/chatStore'
import { useSessionStore } from '@/stores/sessionStore'
import type { ChatBubble as ChatBubbleType } from '@/types'
import ChatBubble, { ToolActionLabel } from './ChatBubble'
import ChangeReview from './ChangeReview'
import InputBar from './InputBar'
import * as api from '@/services/api'

const RETRYABLE_TOOLS = new Set([
  'read_file',
  'read_image',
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

const TOOL_SUMMARIES: Record<string, string> = {
  run_shell: '执行了命令',
  manage_background_process: '管理了进程',
  read_file: '读取了文件',
  read_image: '读取了图片',
  write_file: '写入了文件',
  edit_file: '编辑了文件',
  list_files: '浏览了目录',
  glob_files: '查找了文件',
  grep_files: '搜索了代码',
  web_fetch: '获取了网页',
  call_agent: '探索了项目',
  install_skill: '安装了技能',
  save_as_skill: '保存了技能',
  read_skill: '读取了技能',
  read_memory: '读取了记忆',
  save_memory: '保存了记忆',
  plan: '更新了计划',
}

function completedAction(item: ChatBubbleType): string {
  if (item.role === 'thinking') return '完成了分析'
  if (item.role === 'sub_agent') return '探索了项目'
  return TOOL_SUMMARIES[item.tool_name || ''] || `使用了 ${item.tool_name || '工具'}`
}

function formatElapsed(seconds: number): string {
  const value = Math.max(0, Math.floor(seconds))
  if (value < 60) return `${value}秒`
  const minutes = Math.floor(value / 60)
  return `${minutes}分${value % 60}秒`
}

function ProcessStepGroup({ items }: { items: ChatBubbleType[] }) {
  const [expanded, setExpanded] = useState(false)
  const current = [...items].reverse().find((item) => item.loading)
  const actions = new Set<string>()
  for (const item of items) {
    if (item.role === 'thinking') continue
    actions.add(completedAction(item))
  }
  const labels = [...actions]
  const activeItem = current?.role === 'sub_agent'
    ? [...(current.children || [])].reverse().find((item) => item.loading && (item.role === 'tool' || item.role === 'thinking')) || current
    : current
  const summary = activeItem
    ? activeItem.role === 'thinking' ? '正在分析' : '探索项目'
    : labels.length ? labels.join('、') : '已完成分析'
  const tool = [...items].reverse().find((item) => item.role === 'tool')?.tool_name
  const Icon = activeItem?.role === 'thinking' ? Atom : activeItem?.role === 'sub_agent' ? Wrench
    : tool === 'run_shell' || tool === 'manage_background_process'
    ? Terminal : tool?.includes('file') ? FileText : tool ? Wrench : Atom

  return (
    <div className="process-step-group">
      <button className="process-step-group__summary" onClick={() => setExpanded(!expanded)} aria-expanded={expanded}>
        {activeItem?.role === 'tool'
          ? <ToolActionLabel bubble={activeItem} />
          : <><Icon size={15} strokeWidth={1.8} aria-hidden="true" /><span title={summary}>{summary}</span></>}
        <ChevronDown className={`process-group__chevron ${expanded ? 'process-group__chevron--open' : ''}`} size={14} aria-hidden="true" />
      </button>
      {expanded && <div className="process-step-group__details">
        {items.map((item) => <ChatBubble key={item.id} bubble={item} showMeta={false} />)}
      </div>}
    </div>
  )
}

function ProcessGroup({ items, active, startedAt, completedAt }: {
  items: ChatBubbleType[]
  active: boolean
  startedAt?: number
  completedAt?: number
}) {
  const [expanded, setExpanded] = useState(true)
  const [now, setNow] = useState(() => Date.now() / 1000)

  useEffect(() => {
    if (!active || !startedAt) return
    const timer = window.setInterval(() => setNow(Date.now() / 1000), 1000)
    return () => window.clearInterval(timer)
  }, [active, startedAt])

  const steps = items.filter((item) => item.role !== 'assistant').length
  const elapsed = startedAt && (active || completedAt)
    ? formatElapsed((active ? now : completedAt!) - startedAt)
    : null
  const segments: Array<{ id: number; message?: ChatBubbleType; steps?: ChatBubbleType[] }> = []
  let pending: ChatBubbleType[] = []
  for (const item of items) {
    if (item.role === 'assistant') {
      if (pending.length) {
        segments.push({ id: pending[0].id, steps: pending })
        pending = []
      }
      segments.push({ id: item.id, message: item })
    } else {
      pending.push(item)
    }
  }
  if (pending.length) segments.push({ id: pending[0].id, steps: pending })

  return (
    <div className={`process-group ${expanded ? 'process-group--expanded' : ''}`}>
      <button className="process-group__summary" onClick={() => setExpanded(!expanded)} aria-expanded={expanded}>
        <span className="process-group__state">{active ? '处理中' : '已完成'}</span>
        {elapsed && <span className="process-group__meta">用时 {elapsed}</span>}
        <span className="process-group__meta">{steps} 个步骤</span>
        <ChevronDown className={`process-group__chevron ${expanded ? 'process-group__chevron--open' : ''}`} size={14} aria-hidden="true" />
      </button>
      {expanded && <div className="process-group__timeline">
        {segments.map((segment) => segment.message
          ? <ChatBubble key={segment.id} bubble={segment.message} showMeta={false} />
          : <ProcessStepGroup
              key={segment.id}
              items={segment.steps!}
            />)}
      </div>}
    </div>
  )
}

export default function ChatPanel() {
  const bubbles = useChatStore((state) => state.bubbles)
  const changesVersion = useChatStore((state) => state.changesVersion)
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
  const [changes, setChanges] = useState<Record<number, api.ChangeSummary>>({})
  const [hoveredTurn, setHoveredTurn] = useState<{ text: string; top: number; left: number } | null>(null)
  const turns = useMemo(() => groupIntoTurns(bubbles), [bubbles])

  useEffect(() => {
    setChanges({})
    if (!currentSessionId) return
    let current = true
    void api.loadChanges(currentSessionId).then(({ changes: reports }) => {
      if (current) setChanges(Object.fromEntries(reports.map((report) => [report.user_message_id, report])))
    }).catch(() => undefined)
    return () => { current = false }
  }, [currentSessionId, changesVersion])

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

  const showTurnTooltip = (event: { currentTarget: HTMLButtonElement }, label: string) => {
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
          {turns.length === 0 && !loading && <div className="chat-empty">
            <div className="chat-empty__mark"><MessagesSquare size={25} strokeWidth={1.7} /></div>
            <h2>开始一段新对话</h2>
            <p>在下方输入问题，或添加文件与图片。</p>
          </div>}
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
                  {(process.length > 0 || answer) && <ProcessGroup
                    items={process}
                    active={active}
                    startedAt={turn.user?.created_at}
                    completedAt={answer?.created_at || lastItem?.created_at}
                  />}
                  {answer && <ChatBubble bubble={answer} />}
                  {turn.user?.message_id && changes[turn.user.message_id] && <ChangeReview
                    sessionId={currentSessionId}
                    summary={changes[turn.user.message_id]}
                  />}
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

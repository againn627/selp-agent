import { useEffect, useState } from 'react'
import { BookOpen, Search } from 'lucide-react'
import * as api from '@/services/api'
import type { EventMemory, EventMemorySummary } from '@/types'
import { useUIStore } from '@/stores/uiStore'
import { useSessionStore } from '@/stores/sessionStore'
import { useChatStore } from '@/stores/chatStore'
import { useAppStore } from '@/stores/appStore'

export default function EventMemoryEditor() {
  const [items, setItems] = useState<EventMemorySummary[]>([])
  const [total, setTotal] = useState(0)
  const [query, setQuery] = useState('')
  const [selected, setSelected] = useState<EventMemory | null>(null)
  const [draft, setDraft] = useState<EventMemory | null>(null)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)
  const showConfirm = useUIStore((state) => state.showConfirm)
  const showNotice = useUIStore((state) => state.showNotice)
  const closeSettings = useUIStore((state) => state.closeSettings)
  const navigateToMemorySource = useSessionStore((state) => state.navigateToMemorySource)
  const sessions = useSessionStore((state) => state.sessions)
  const loadMessages = useChatStore((state) => state.loadMessages)
  const selectProject = useAppStore((state) => state.selectProject)

  const reload = async (search = query) => {
    const result = await api.listEventMemories(search, 0, 100)
    setItems(result.events)
    setTotal(result.total)
  }

  const loadMore = async () => {
    try {
      const result = await api.listEventMemories(query, items.length, 100)
      setItems((current) => [...current, ...result.events])
      setTotal(result.total)
    } catch (reason) {
      setError(String(reason))
    }
  }

  useEffect(() => {
    const timer = window.setTimeout(() => {
      void reload(query).catch((reason) => setError(String(reason)))
    }, 200)
    return () => window.clearTimeout(timer)
  }, [query])

  const open = async (id: string) => {
    setError('')
    setNotice('')
    try {
      const event = await api.getEventMemory(id)
      setSelected(event)
      setDraft({ ...event })
    } catch (reason) {
      setError(String(reason))
    }
  }

  const save = async () => {
    if (!selected || !draft) return
    setBusy(true)
    setError('')
    try {
      const event = await api.saveEventMemory(selected.id, draft)
      setSelected(event)
      setDraft({ ...event })
      setNotice('事件记忆已保存')
      await reload()
    } catch (reason) {
      setError(String(reason))
    } finally {
      setBusy(false)
    }
  }

  const remove = () => {
    if (!selected) return
    showConfirm({
      message: `确定删除事件记忆“${selected.title}”吗？`, danger: true, confirmText: '删除',
      onConfirm: async () => {
        try {
          await api.deleteEventMemory(selected.id, selected.updated_at)
          setSelected(null)
          setDraft(null)
          await reload()
        } catch (reason) {
          setError(String(reason))
        }
      },
    })
  }

  const openSource = (sessionId: string, messageId: number) => {
    const session = sessions.find((item) => item.id === sessionId)
    if (session) selectProject(session.project_id)
    navigateToMemorySource(sessionId, messageId)
    closeSettings()
    void loadMessages(sessionId).catch(() => showNotice('无法打开来源会话', 'error'))
  }

  return <div className={`event-memory ${draft ? 'event-memory--editing' : ''}`} role="tabpanel">
    <div className="event-memory__toolbar">
      <label className="event-memory__search">
        <Search size={15} strokeWidth={1.8} aria-hidden="true" />
        <input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="搜索标题、摘要或关键词" aria-label="搜索事件记忆" />
      </label>
      <span className="event-memory__count">{query ? `匹配 ${total} 条` : `共 ${total} 条事件记忆`}</span>
    </div>
    {items.length === 0 ? <div className="event-memory__empty">
      <BookOpen size={22} strokeWidth={1.5} aria-hidden="true" />
      <strong>{query ? '没有找到匹配的记忆' : '还没有事件记忆'}</strong>
      <span>{query ? '试试其他关键词' : '有长期价值的经历会显示在这里'}</span>
    </div> : <div className="event-memory__list">
      {items.map((item) => <button
        key={item.id}
        className={`event-memory__item ${selected?.id === item.id ? 'event-memory__item--selected' : ''}`}
        onClick={() => void open(item.id)}
      >
        <strong>{item.title}</strong>
        <span>{item.summary}</span>
        <small>{item.occurred_at || '未标注时间'}<span aria-hidden="true"> · </span>引用 {item.use_count || 0} 次</small>
      </button>)}
      {items.length < total && <button className="event-memory__more" onClick={() => void loadMore()}>加载更多</button>}
    </div>}
    {draft && <div className="event-memory__detail">
        <div className="event-memory__detail-title">编辑事件记忆</div>
        <label>标题<input value={draft.title} onChange={(event) => setDraft({ ...draft, title: event.target.value })} /></label>
        <label>一句摘要<textarea rows={2} value={draft.summary} onChange={(event) => setDraft({ ...draft, summary: event.target.value })} /></label>
        <label>关键词（逗号分隔）<input value={draft.keywords.join('，')} onChange={(event) => setDraft({ ...draft, keywords: event.target.value.split(/[,，]/).map((word) => word.trim()).filter(Boolean) })} /></label>
        <label>事件时间<input value={draft.occurred_at} onChange={(event) => setDraft({ ...draft, occurred_at: event.target.value })} placeholder="YYYY-MM-DD" /></label>
        <label>未来行动指引<textarea rows={9} value={draft.body} onChange={(event) => setDraft({ ...draft, body: event.target.value })} /></label>
        <div className="event-memory__sources">
          来源：{draft.sources.length ? draft.sources.map((source) => source.kind === 'memory'
            ? <span key={`memory:${source.scope}:${source.project_id}`} className="event-memory__source-note">
                由{source.scope === 'global' ? '全局记忆' : '项目记忆'}整理
              </span>
            : <button key={`${source.session_id}:${source.start_message_id}`} onClick={() => openSource(source.session_id!, source.start_message_id!)} title="定位来源会话桥段">
                {(source.session_id || '').slice(0, 8)} #{source.start_message_id}–#{source.end_message_id}
              </button>) : '手动记忆'}
        </div>
        <div className="event-memory__actions">
          <button className="btn" onClick={remove} disabled={busy}>删除</button>
          <button className="btn btn--primary" onClick={() => void save()} disabled={busy || JSON.stringify(draft) === JSON.stringify(selected)}>{busy ? '保存中' : '保存'}</button>
        </div>
      </div>}
    {error && <p className="memory-message memory-message--error">{error}</p>}
    {notice && <p className="memory-message memory-message--success">{notice}</p>}
  </div>
}

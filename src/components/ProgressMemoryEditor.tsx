import { useEffect, useState } from 'react'
import { BookOpen, Search } from 'lucide-react'
import * as api from '@/services/api'
import type { ProgressMemory, ProgressMemorySummary, ProgressMemoryThreadDetail } from '@/types'
import { useUIStore } from '@/stores/uiStore'
import { useSessionStore } from '@/stores/sessionStore'
import { useChatStore } from '@/stores/chatStore'
import { useAppStore } from '@/stores/appStore'

export default function ProgressMemoryEditor() {
  const [items, setItems] = useState<ProgressMemorySummary[]>([])
  const [total, setTotal] = useState(0)
  const [query, setQuery] = useState('')
  const [selected, setSelected] = useState<ProgressMemory | null>(null)
  const [draft, setDraft] = useState<ProgressMemory | null>(null)
  const [thread, setThread] = useState<ProgressMemoryThreadDetail | null>(null)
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
    const result = await api.listProgressMemories(search, 0, 100)
    setItems(result.items)
    setTotal(result.total)
  }

  const loadMore = async () => {
    try {
      const result = await api.listProgressMemories(query, items.length, 100)
      setItems((current) => [...current, ...result.items])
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
      const item = await api.getProgressMemory(id)
      setSelected(item)
      setDraft({ ...item })
      setThread(await api.getProgressThread(id))
    } catch (reason) {
      setError(String(reason))
    }
  }

  const save = async () => {
    if (!selected || !draft) return
    setBusy(true)
    setError('')
    try {
      const item = await api.saveProgressMemory(selected.id, draft)
      setSelected(item)
      setDraft({ ...item })
      setNotice('进展已保存')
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
      message: `确定删除进展“${selected.title}”吗？它的下一步会自动接上它的上一步。`,
      danger: true, confirmText: '删除',
      onConfirm: async () => {
        try {
          await api.deleteProgressMemory(selected.id)
          setSelected(null)
          setDraft(null)
          setThread(null)
          await reload()
        } catch (reason) {
          setError(String(reason))
        }
      },
    })
  }

  const openSource = (sessionId: string, messageId: number) => {
    if (!sessionId) {
      showNotice('这条进展的来源会话已删除', 'error')
      return
    }
    const session = sessions.find((item) => item.id === sessionId)
    if (session) selectProject(session.project_id)
    navigateToMemorySource(sessionId, messageId)
    closeSettings()
    void loadMessages(sessionId).catch(() => showNotice('无法打开来源会话', 'error'))
  }

  return <div className={`progress-memory ${draft ? 'progress-memory--editing' : ''}`} role="tabpanel">
    <div className="progress-memory__toolbar">
      <label className="progress-memory__search">
        <Search size={15} strokeWidth={1.8} aria-hidden="true" />
        <input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="搜索标题、正文或关键词" aria-label="搜索进展记忆" />
      </label>
      <span className="progress-memory__count">{query ? `匹配 ${total} 条` : `共 ${total} 条进展`}</span>
    </div>
    {items.length === 0 ? <div className="progress-memory__empty">
      <BookOpen size={22} strokeWidth={1.5} aria-hidden="true" />
      <strong>{query ? '没有找到匹配的进展' : '还没有进展记忆'}</strong>
      <span>{query ? '试试其他关键词' : '每天整理一次，有实质内容的事会显示在这里'}</span>
    </div> : <div className="progress-memory__list">
      {items.map((item) => <button
        key={item.id}
        className={`progress-memory__item ${selected?.id === item.id ? 'progress-memory__item--selected' : ''}`}
        onClick={() => void open(item.id)}
      >
        <strong>{item.title}</strong>
        <span>{item.snippet}</span>
        <small>
          {item.at || '未标注时间'}
          <span aria-hidden="true"> · </span>
          {item.thread.root_title} 第 {item.thread.position}/{item.thread.total} 步
          <span aria-hidden="true"> · </span>引用 {item.use_count || 0} 次
        </small>
      </button>)}
      {items.length < total && <button className="progress-memory__more" onClick={() => void loadMore()}>加载更多</button>}
    </div>}
    {draft && <div className="progress-memory__detail">
        <div className="progress-memory__detail-title">编辑进展</div>
        <label>标题<input value={draft.title} onChange={(event) => setDraft({ ...draft, title: event.target.value })} /></label>
        <label>关键词（逗号分隔）<input value={draft.keywords.join('，')} onChange={(event) => setDraft({ ...draft, keywords: event.target.value.split(/[,，]/).map((word) => word.trim()).filter(Boolean) })} /></label>
        <label>这一步发生了什么<textarea rows={9} value={draft.body} onChange={(event) => setDraft({ ...draft, body: event.target.value })} /></label>
        <div className="progress-memory__sources">
          来源：{draft.session_id
            ? <button onClick={() => openSource(draft.session_id, draft.start_message_id)} title="定位来源会话片段">
                {draft.session_id.slice(0, 8)} #{draft.start_message_id}–#{draft.end_message_id}
              </button>
            : '手动整理'}
        </div>
        {thread && <div className="progress-memory__thread">
          <div className="progress-memory__thread-title">
            进展链 · {thread.root_title}（{thread.position}/{thread.total}）
            {thread.thread_truncated && <span> · 已截断</span>}
          </div>
          <ol>
            {thread.thread.map((node) => <li key={node.id} className={node.current ? 'progress-memory__thread-item--current' : ''}>
              <button onClick={() => void open(node.id)} title={node.title}>
                <span>{node.at}</span>{node.title}
              </button>
            </li>)}
          </ol>
        </div>}
        <div className="progress-memory__actions">
          <button className="btn" onClick={remove} disabled={busy}>删除</button>
          <button className="btn btn--primary" onClick={() => void save()} disabled={busy || JSON.stringify(draft) === JSON.stringify(selected)}>{busy ? '保存中' : '保存'}</button>
        </div>
      </div>}
    {error && <p className="memory-message memory-message--error">{error}</p>}
    {notice && <p className="memory-message memory-message--success">{notice}</p>}
  </div>
}

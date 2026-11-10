import { Fragment, useEffect, useRef, useState } from 'react'
import { BookOpen, PanelRightClose, Search, X } from 'lucide-react'
import * as api from '@/services/api'
import type { EventMemory, EventMemorySummary, EventMemoryThreadDetail } from '@/types'
import { useUIStore } from '@/stores/uiStore'
import { useSessionStore } from '@/stores/sessionStore'
import { useChatStore } from '@/stores/chatStore'
import { useAppStore } from '@/stores/appStore'
import { formatDateTimeLabel } from '@/utils/timeLabel'
import DateTimePicker from './DateTimePicker'

export default function EventMemoryEditor() {
  const [items, setItems] = useState<EventMemorySummary[]>([])
  const [total, setTotal] = useState(0)
  const [query, setQuery] = useState('')
  const [since, setSince] = useState('')
  const [until, setUntil] = useState('')
  const [selected, setSelected] = useState<EventMemory | null>(null)
  const [draft, setDraft] = useState<EventMemory | null>(null)
  const [thread, setThread] = useState<EventMemoryThreadDetail | null>(null)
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

  const reload = async (search = query, from = since, to = until) => {
    const result = await api.listEventMemories(search, 0, 100, from, to)
    setItems(result.items)
    setTotal(result.total)
  }

  const loadMore = async () => {
    try {
      const result = await api.listEventMemories(query, items.length, 100, since, until)
      setItems((current) => [...current, ...result.items])
      setTotal(result.total)
    } catch (reason) {
      setError(String(reason))
    }
  }

  useEffect(() => {
    const timer = window.setTimeout(() => {
      void reload(query, since, until).catch((reason) => setError(String(reason)))
    }, 200)
    return () => window.clearTimeout(timer)
  }, [query, since, until])

  const open = async (id: string) => {
    setError('')
    setNotice('')
    try {
      const item = await api.getEventMemory(id)
      setSelected(item)
      setDraft({ ...item })
      setThread(await api.getEventThread(id))
    } catch (reason) {
      setError(String(reason))
    }
  }

  // 点左边事件后，右栏事件链可能已经滚到别处：只把右栏滚到当前这步，
  // 不能用 scrollIntoView —— 它会连带滚外层 .settings-panel__body。
  const nodeRefs = useRef<Record<string, HTMLLIElement | null>>({})
  const threadRef = useRef<HTMLDivElement | null>(null)
  useEffect(() => {
    const node = selected ? nodeRefs.current[selected.id] : null
    const box = threadRef.current
    if (!node || !box) return
    // 节点相对滚动容器的位置，把它放到容器垂直中间。
    const offset = node.getBoundingClientRect().top - box.getBoundingClientRect().top
    box.scrollTop += offset - (box.clientHeight - node.offsetHeight) / 2
  }, [selected, thread])

  // 只收起编辑表单，右侧事件链留着，布局仍是双列。
  const closeEditor = () => {
    setDraft(null)
    setError('')
    setNotice('')
  }

  // 收起整个右侧（事件链 + 编辑），回到单列列表。
  const collapseSide = () => {
    setSelected(null)
    setDraft(null)
    setThread(null)
    setError('')
    setNotice('')
  }

  const save = async () => {
    if (!selected || !draft) return
    setBusy(true)
    setError('')
    try {
      const item = await api.saveEventMemory(selected.id, draft)
      setSelected(item)
      setDraft({ ...item })
      setNotice('事件已保存')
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
      message: `确定删除事件“${selected.title}”吗？它的下一步会自动接上它的上一步。`,
      danger: true, confirmText: '删除',
      onConfirm: async () => {
        try {
          await api.deleteEventMemory(selected.id)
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
      showNotice('这条事件的来源会话已删除', 'error')
      return
    }
    const session = sessions.find((item) => item.id === sessionId)
    if (session) selectProject(session.project_id)
    navigateToMemorySource(sessionId, messageId)
    closeSettings()
    void loadMessages(sessionId).catch(() => showNotice('无法打开来源会话', 'error'))
  }

  return <div className={`event-memory ${selected ? 'event-memory--editing' : ''}`} role="tabpanel">
    <div className="event-memory__toolbar">
      <div className="event-memory__filters">
        <label className="event-memory__search">
          <Search size={15} strokeWidth={1.8} aria-hidden="true" />
          <input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="搜索标题、正文或关键词" aria-label="搜索事件记忆" />
        </label>
        {/* 时间区间：传空就是不限，后端按 [start_at, end_at] 与本区间重叠判断。 */}
        <div className="event-memory__range">
          <DateTimePicker value={since} placeholder="开始时间" onChange={setSince} />
          <span className="event-memory__range-sep" aria-hidden="true">至</span>
          <DateTimePicker value={until} placeholder="结束时间" onChange={setUntil} />
        </div>
        {/* 重置常驻右侧：一次清掉关键词和时间区间，无条件时置灰。 */}
        <button
          className="event-memory__reset"
          onClick={() => { setQuery(''); setSince(''); setUntil('') }}
          disabled={!query && !since && !until}
        >重置</button>
      </div>
      <span className="event-memory__count">{query || since || until ? `匹配 ${total} 条` : `共 ${total} 条事件`}</span>
    </div>
    {items.length === 0 ? <div className="event-memory__empty">
      <BookOpen size={22} strokeWidth={1.5} aria-hidden="true" />
      <strong>{query || since || until ? '没有找到匹配的事件' : '还没有事件记忆'}</strong>
      <span>{query || since || until ? '试试其他关键词或时间范围' : '每天整理一次，有实质内容的事会显示在这里'}</span>
    </div> : <div className="event-memory__list">
      {items.map((item) => <button
        key={item.id}
        className={`event-memory__item ${selected?.id === item.id ? 'event-memory__item--selected' : ''}`}
        onClick={() => void open(item.id)}
      >
        <strong>{item.title}</strong>
        <span>{item.snippet}</span>
        <small className="event-memory__meta">
          <span className="event-memory__meta-time">{formatDateTimeLabel(item.start_at)}</span>
          <span className="event-memory__meta-sep" aria-hidden="true">·</span>
          <span className="event-memory__meta-thread" title={`${item.thread.root_title} 第 ${item.thread.position}/${item.thread.total} 步`}>
            {item.thread.root_title} 第 {item.thread.position}/{item.thread.total} 步
          </span>
          <span className="event-memory__meta-sep" aria-hidden="true">·</span>
          <span className="event-memory__meta-use">引用 {item.use_count || 0} 次</span>
        </small>
      </button>)}
      {items.length < total && <button className="event-memory__more" onClick={() => void loadMore()}>加载更多</button>}
    </div>}
    {selected && <div className="event-memory__side">
      {thread && <div className="event-memory__thread" ref={threadRef}>
        <div className="event-memory__thread-title">
          <span className="event-memory__thread-caption">事件链 · {thread.root_title}（{thread.position}/{thread.total}）
            {thread.thread_truncated && <span className="event-memory__thread-truncated"> · 已截断</span>}</span>
          <button className="event-memory__thread-close" onClick={collapseSide} title="收起事件链" aria-label="收起事件链">
            <PanelRightClose size={15} strokeWidth={1.8} aria-hidden="true" />
          </button>
        </div>
        <ol>
          {thread.thread.map((node) => <Fragment key={node.id}>
            <li
              key={node.id}
              ref={(element) => { nodeRefs.current[node.id] = element }}
              className={`event-memory__thread-node-row ${node.current ? 'event-memory__thread-item--current' : ''}`}
            >
              <button className="event-memory__thread-node" onClick={() => void open(node.id)} title={node.title}>
                <span className="event-memory__thread-label">{node.title}</span>
                <span className="event-memory__thread-at">{formatDateTimeLabel(node.start_at)}</span>
              </button>
            </li>
            {draft && selected?.id === node.id && <li className="event-memory__thread-edit">
              <div className="event-memory__detail">
                <div className="event-memory__detail-head">
                  <div className="event-memory__detail-title">编辑事件</div>
                  <button className="event-memory__detail-close" onClick={closeEditor} title="关闭编辑" aria-label="关闭编辑">
                    <X size={15} strokeWidth={1.8} aria-hidden="true" />
                  </button>
                </div>
                <label>标题<input value={draft.title} onChange={(event) => setDraft({ ...draft, title: event.target.value })} /></label>
                <label>关键词（逗号分隔）<input value={draft.keywords.join('，')} onChange={(event) => setDraft({ ...draft, keywords: event.target.value.split(/[,，]/).map((word) => word.trim()).filter(Boolean) })} /></label>
                <label>这一步发生了什么<textarea rows={9} value={draft.body} onChange={(event) => setDraft({ ...draft, body: event.target.value })} /></label>
                <div className="event-memory__sources">
                  来源：{draft.session_id
                    ? <button className="event-memory__source-link" onClick={() => openSource(draft.session_id, draft.start_message_id)} title="定位来源会话片段">
                        {draft.session_id.slice(0, 8)} #{draft.start_message_id}–#{draft.end_message_id}
                      </button>
                    : <span className="event-memory__source-note">手动整理</span>}
                </div>
                <div className="event-memory__actions">
                  <button className="event-memory__delete" onClick={remove} disabled={busy}>删除</button>
                  <button className="btn btn--primary" onClick={() => void save()} disabled={busy || JSON.stringify(draft) === JSON.stringify(selected)}>{busy ? '保存中' : '保存'}</button>
                </div>
              </div>
            </li>}
          </Fragment>)}
        </ol>
      </div>}
    </div>}
    {error && <p className="memory-message memory-message--error">{error}</p>}
    {notice && <p className="memory-message memory-message--success">{notice}</p>}
  </div>
}

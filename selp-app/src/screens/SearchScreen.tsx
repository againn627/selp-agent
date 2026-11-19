import { useEffect, useRef, useState } from 'react'
import * as api from '../api'
import type { SearchSession } from '../types'
import { Icon } from '../icons'

interface Props {
  onBack: () => void
  onOpen: (session: SearchSession) => void
}

function formatTime(timestamp?: number): string {
  if (!timestamp) return ''
  const date = new Date(timestamp * 1000)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${pad(date.getMonth() + 1)}/${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`
}

export default function SearchScreen({ onBack, onOpen }: Props) {
  const [q, setQ] = useState('')
  const [includeTools, setIncludeTools] = useState(false)
  const [sessions, setSessions] = useState<SearchSession[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [searched, setSearched] = useState(false)
  const seqRef = useRef(0)

  useEffect(() => {
    const term = q.trim()
    if (!term) {
      setSessions([])
      setSearched(false)
      setError('')
      return
    }
    // 300ms 防抖 + 请求序号防竞态，与桌面端 SearchDialog 同口径。
    const seq = ++seqRef.current
    const timer = setTimeout(() => {
      setLoading(true)
      api.searchMessages(term, includeTools)
        .then((result) => {
          if (seq !== seqRef.current) return
          setSessions(result.sessions)
          setSearched(true)
          setError('')
        })
        .catch((e) => {
          if (seq !== seqRef.current) return
          setError(e instanceof Error ? e.message : String(e))
        })
        .finally(() => { if (seq === seqRef.current) setLoading(false) })
    }, 300)
    return () => clearTimeout(timer)
  }, [q, includeTools])

  return (
    <div className="screen search-screen">
      <header className="topbar">
        <button className="topbar-icon-btn" onClick={onBack} aria-label="返回">
          <Icon name="chevron-left" size={20} />
        </button>
        <div className="search-box">
          <Icon name="search" size={16} className="search-box__icon" />
          <input
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder="搜索会话标题与对话内容"
            autoFocus
            enterKeyHint="search"
          />
          {q && (
            <button className="search-box__clear" onClick={() => setQ('')} aria-label="清空">
              <Icon name="x" size={15} />
            </button>
          )}
        </div>
      </header>

      <div className="search-options">
        <button
          className={`chip chip--toggle ${includeTools ? 'chip--on' : ''}`}
          onClick={() => setIncludeTools((v) => !v)}
        >
          {includeTools ? '含工具调用与结果' : '只搜对话'}
        </button>
      </div>

      {error && <p className="form-error" role="alert">{error}</p>}
      {loading && <p className="empty-hint">搜索中…</p>}
      {!loading && !error && searched && sessions.length === 0 && (
        <p className="empty-hint">没有找到匹配的会话</p>
      )}
      {!q.trim() && <p className="empty-hint">输入关键词，搜索所有会话的标题和对话内容。</p>}

      <ul className="search-results">
        {sessions.map((session) => (
          <li key={session.session_id}>
            <button className="search-result" onClick={() => onOpen(session)}>
              <div className="search-result__head">
                <span className="search-result__title">{session.title || '新会话'}</span>
                {session.archived && <span className="tag">已归档</span>}
                {session.project_hidden && <span className="tag">项目已隐藏</span>}
                <span className="search-result__time">{formatTime(session.last_at)}</span>
              </div>
              {session.project_name && <div className="search-result__project">{session.project_name}</div>}
              {session.hits.slice(0, 3).map((hit) => (
                <p key={hit.message_id} className="search-result__snippet">{hit.snippet}</p>
              ))}
              {session.hit_count > 3 && (
                <p className="search-result__more">还有 {session.hit_count - 3} 条命中</p>
              )}
            </button>
          </li>
        ))}
      </ul>
    </div>
  )
}

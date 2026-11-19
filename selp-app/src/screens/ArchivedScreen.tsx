import { useEffect, useState } from 'react'
import * as api from '../api'
import type { Project, Session } from '../types'
import { Icon } from '../icons'

interface Props {
  projects: Project[]
  onBack: () => void
  onOpen: (sessionId: string) => void
  onRestored: () => void
}

function formatDate(timestamp?: number): string {
  if (!timestamp) return ''
  const date = new Date(timestamp * 1000)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${date.getFullYear()}/${pad(date.getMonth() + 1)}/${pad(date.getDate())}`
}

/** 已归档会话：与桌面端一致，归档列表独立于会话列表，恢复后才回到项目里。 */
export default function ArchivedScreen({ projects, onBack, onOpen, onRestored }: Props) {
  const [sessions, setSessions] = useState<Session[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  const load = () => {
    setLoading(true)
    api.listArchivedSessions()
      .then((r) => { setSessions(r.sessions); setError('') })
      .catch((e) => setError(e instanceof Error ? e.message : String(e)))
      .finally(() => setLoading(false))
  }

  useEffect(load, [])

  /** 打开归档会话前先恢复，否则会话页拿不到它在列表里的记录。 */
  const openArchived = async (session: Session) => {
    try {
      await api.setSessionArchived(session.id, false)
      onRestored()
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
      return
    }
    onOpen(session.id)
  }

  const restore = async (session: Session) => {
    try {
      await api.setSessionArchived(session.id, false)
      setSessions((prev) => prev.filter((s) => s.id !== session.id))
      onRestored()
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    }
  }

  const projectName = (id: string) => projects.find((p) => p.id === id)?.name ?? ''

  return (
    <div className="screen archived-screen">
      <header className="topbar">
        <button className="topbar-icon-btn" onClick={onBack} aria-label="返回">
          <Icon name="chevron-left" size={20} />
        </button>
        <h1>已归档会话</h1>
      </header>

      {error && <p className="form-error" role="alert">{error}</p>}
      {loading && <p className="empty-hint">加载中…</p>}
      {!loading && sessions.length === 0 && <p className="empty-hint">没有已归档的会话</p>}

      <ul className="session-list archived-list">
        {sessions.map((session) => (
          <li key={session.id} className="archived-row">
            <button
              className="archived-row__main"
              onClick={() => void openArchived(session)}
            >
              <span className="row-title">{session.title || '新会话'}</span>
              <span className="row-meta">
                {projectName(session.project_id)}
                {session.archived_at ? ` · 归档于 ${formatDate(session.archived_at)}` : ''}
              </span>
            </button>
            <button className="archived-row__restore" onClick={() => void restore(session)}>
              <Icon name="restore" size={14} />
              恢复
            </button>
          </li>
        ))}
      </ul>
    </div>
  )
}

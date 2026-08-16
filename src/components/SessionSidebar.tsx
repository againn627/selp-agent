import { useSessionStore } from '@/stores/sessionStore'
import { useAppStore } from '@/stores/appStore'
import { useChatStore } from '@/stores/chatStore'
import { useUIStore } from '@/stores/uiStore'

function formatRelativeTime(timestamp?: number): string {
  if (!timestamp) return '时间未知'
  const seconds = Math.max(0, Math.floor(Date.now() / 1000 - timestamp))
  if (seconds < 60) return '刚刚'
  if (seconds < 3600) return `${Math.floor(seconds / 60)} 分钟前`
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} 小时前`
  if (seconds < 86400 * 30) return `${Math.floor(seconds / 86400)} 天前`
  return new Date(timestamp * 1000).toLocaleDateString('zh-CN')
}

export default function SessionSidebar() {
  const { sessions, currentSessionId, createSession, switchSession, deleteSession } = useSessionStore()
  const { projects, currentProjectHashId, switchProject } = useAppStore()
  const { clearBubbles, loadMessages } = useChatStore()
  const { showConfirm, toggleSidebar } = useUIStore()
  const collapsed = useUIStore((s) => s.sidebarCollapsed)

  const handleNew = async () => {
    await createSession()
    clearBubbles()
  }

  const handleSelect = async (id: string) => {
    if (id === currentSessionId) return
    await switchSession(id)
    clearBubbles()
    await loadMessages(id)
  }

  const handleDelete = (id: string, title: string) => {
    showConfirm({
      message: `确定要删除会话"${title}"吗？`,
      danger: true,
      confirmText: '删除',
      onConfirm: async () => {
        await deleteSession(id)
        const newId = useSessionStore.getState().currentSessionId
        clearBubbles()
        if (newId) await loadMessages(newId)
      },
    })
  }

  const currentProject = projects.find((p) => p.hash_id === currentProjectHashId)
  const projectLabel = currentProject?.path
    ? currentProject.path.split(/[\\/]/).pop()
    : '默认工作区'

  return (
    <div className={`sidebar ${collapsed ? 'sidebar--collapsed' : ''}`}>
      <div className="sidebar__header">
        <button className="sidebar__new-btn" onClick={handleNew}>
          <span>+</span> 新会话
        </button>
      </div>

      <div className="sidebar__list">
        {sessions.map((s) => (
          <div
            key={s.id}
            className={`sidebar__item ${s.id === currentSessionId ? 'sidebar__item--active' : ''}`}
            onClick={() => handleSelect(s.id)}
            title={formatRelativeTime(s.updated_at || s.created_at)}
          >
            <div className="sidebar__item-info">
              <div className="sidebar__item-title" title={s.title}>{s.title}</div>
            </div>
            <button
              className="sidebar__item-delete"
              onClick={(e) => { e.stopPropagation(); handleDelete(s.id, s.title) }}
              title="删除"
            >
              ×
            </button>
          </div>
        ))}
        {sessions.length === 0 && (
          <div style={{ padding: '20px 10px', textAlign: 'center', color: 'var(--text-dim)', fontSize: 'var(--font-sm)' }}>
            暂无会话
          </div>
        )}
      </div>

      <div className="sidebar__footer">
        <button
          className="sidebar__project-btn"
          onClick={() => useUIStore.getState().openSettings('projects')}
          title={currentProject?.path || '默认工作区'}
        >
          <svg className="sidebar__project-icon" width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true">
            <path d="M3.75 6.75A1.75 1.75 0 015.5 5h4l2 2h7A1.75 1.75 0 0120.25 8.75v8.75a1.75 1.75 0 01-1.75 1.75h-13a1.75 1.75 0 01-1.75-1.75V6.75z" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
          <span className="truncate">{projectLabel}</span>
        </button>
      </div>
    </div>
  )
}

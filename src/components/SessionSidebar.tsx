import { useEffect, useMemo, useState, type DragEvent } from 'react'
import { ChevronRight, Folder, GripVertical, LoaderCircle, Settings2 } from 'lucide-react'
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
  return `${Math.floor(seconds / 86400)} 天前`
}

export default function SessionSidebar() {
  const { sessions, currentSessionId, createSession, switchSession, deleteSession, moveSession } = useSessionStore()
  const { projects, currentProjectHashId, selectProject, reorderProjects } = useAppStore()
  const { loadMessages, clearBubbles } = useChatStore()
  const { showConfirm, openSettings, showNotice } = useUIStore()
  const collapsed = useUIStore((state) => state.sidebarCollapsed)
  const visibleProjects = useMemo(() => projects.filter((project) => project.enabled), [projects])
  const [expanded, setExpanded] = useState<Set<string>>(new Set())
  const [draggedProjectId, setDraggedProjectId] = useState<string | null>(null)
  const [dropTarget, setDropTarget] = useState<{ id: string; position: 'before' | 'after' } | null>(null)
  const [draggedSessionId, setDraggedSessionId] = useState<string | null>(null)
  const [sessionDropTarget, setSessionDropTarget] = useState<string | null>(null)

  useEffect(() => {
    setExpanded((current) => {
      if (current.size > 0) return current
      return new Set(visibleProjects.map((project) => project.hash_id))
    })
  }, [visibleProjects])

  const targetProjectId = visibleProjects.some((project) => project.hash_id === currentProjectHashId)
    ? currentProjectHashId
    : visibleProjects[0]?.hash_id

  const handleNew = async () => {
    if (!targetProjectId) return
    const id = await createSession(targetProjectId)
    selectProject(targetProjectId)
    setExpanded((current) => new Set(current).add(targetProjectId))
    clearBubbles()
    await loadMessages(id)
  }

  const handleSelect = async (sessionId: string, projectId: string) => {
    if (sessionId === currentSessionId) return
    switchSession(sessionId)
    selectProject(projectId)
    await loadMessages(sessionId)
  }

  const toggleProject = (projectId: string) => {
    setExpanded((current) => {
      const next = new Set(current)
      next.has(projectId) ? next.delete(projectId) : next.add(projectId)
      return next
    })
  }

  const handleDelete = (id: string, title: string) => {
    showConfirm({
      message: `确定要删除会话“${title}”吗？`,
      danger: true,
      confirmText: '删除',
      onConfirm: async () => {
        await deleteSession(id)
        const nextId = useSessionStore.getState().currentSessionId
        if (nextId) await loadMessages(nextId)
        else clearBubbles()
      },
    })
  }

  const handleDragStart = (event: DragEvent<HTMLElement>, projectId: string) => {
    event.stopPropagation()
    event.dataTransfer.effectAllowed = 'move'
    event.dataTransfer.setData('text/plain', projectId)
    setDraggedProjectId(projectId)
  }

  const handleDragOver = (event: DragEvent<HTMLElement>, projectId: string) => {
    if (!draggedProjectId || draggedProjectId === projectId) return
    event.preventDefault()
    event.dataTransfer.dropEffect = 'move'
    const rect = event.currentTarget.getBoundingClientRect()
    const position = event.clientY < rect.top + rect.height / 2 ? 'before' : 'after'
    setDropTarget({ id: projectId, position })
  }

  const handleDrop = async (event: DragEvent<HTMLElement>, targetId: string) => {
    event.preventDefault()
    const sourceId = draggedProjectId || event.dataTransfer.getData('text/plain')
    const position = dropTarget?.id === targetId ? dropTarget.position : 'before'
    setDraggedProjectId(null)
    setDropTarget(null)
    if (!sourceId || sourceId === targetId) return

    const visibleIds = visibleProjects.map((project) => project.hash_id).filter((id) => id !== sourceId)
    const targetIndex = visibleIds.indexOf(targetId)
    visibleIds.splice(targetIndex + (position === 'after' ? 1 : 0), 0, sourceId)
    let visibleIndex = 0
    const completeOrder = projects.map((project) => (
      project.enabled ? visibleIds[visibleIndex++] : project.hash_id
    ))

    try {
      await reorderProjects(completeOrder)
    } catch (error) {
      console.error('保存项目顺序失败', error)
    }
  }

  const handleDragEnd = () => {
    setDraggedProjectId(null)
    setDropTarget(null)
  }

  const handleSessionDragStart = (event: DragEvent<HTMLElement>, sessionId: string) => {
    event.stopPropagation()
    event.dataTransfer.effectAllowed = 'move'
    event.dataTransfer.setData('application/x-selp-session', sessionId)
    setDraggedSessionId(sessionId)
  }

  const handleSessionDragEnd = () => {
    setDraggedSessionId(null)
    setSessionDropTarget(null)
  }

  const handleSessionDragOver = (event: DragEvent<HTMLElement>, projectId: string) => {
    if (!draggedSessionId) return
    const session = sessions.find((item) => item.id === draggedSessionId)
    if (!session || session.project_id === projectId) return
    event.preventDefault()
    event.dataTransfer.dropEffect = 'move'
    setSessionDropTarget(projectId)
  }

  const handleProjectDrop = async (event: DragEvent<HTMLElement>, projectId: string) => {
    if (draggedSessionId) {
      event.preventDefault()
      const sessionId = draggedSessionId
      setDraggedSessionId(null)
      setSessionDropTarget(null)
      const session = sessions.find((item) => item.id === sessionId)
      if (!session || session.project_id === projectId) return
      try {
        await moveSession(sessionId, projectId)
        selectProject(projectId)
        setExpanded((current) => new Set(current).add(projectId))
        const project = projects.find((item) => item.hash_id === projectId)
        showNotice(`会话已移动到${project?.name || '目标项目'}`)
      } catch (error) {
        showNotice(error instanceof Error ? error.message : '移动会话失败', 'error')
      }
      return
    }
    await handleDrop(event, projectId)
  }

  return (
    <aside className={`sidebar ${collapsed ? 'sidebar--collapsed' : ''}`}>
      <div className="sidebar__header">
        <button className="sidebar__new-btn" onClick={handleNew} disabled={!targetProjectId}>
          <span>+</span> 新会话
        </button>
      </div>

      <div className="sidebar__list">
        <div className="sidebar__section-title">项目</div>
        {visibleProjects.map((project) => {
          const projectSessions = sessions.filter((session) => session.project_id === project.hash_id)
          const isExpanded = expanded.has(project.hash_id)
          const runningCount = projectSessions.filter((session) => session.running).length
          return (
            <section
              className={`sidebar-project ${draggedProjectId === project.hash_id ? 'sidebar-project--dragging' : ''} ${dropTarget?.id === project.hash_id ? `sidebar-project--drop-${dropTarget.position}` : ''} ${sessionDropTarget === project.hash_id ? 'sidebar-project--session-drop' : ''}`}
              key={project.hash_id}
              onDragOver={(event) => { handleSessionDragOver(event, project.hash_id); handleDragOver(event, project.hash_id) }}
              onDrop={(event) => void handleProjectDrop(event, project.hash_id)}
            >
              <button className={`sidebar-project__header ${project.hash_id === currentProjectHashId ? 'sidebar-project__header--selected' : ''}`} onClick={() => { selectProject(project.hash_id); toggleProject(project.hash_id) }} title={project.path || project.name}>
                <ChevronRight className={`sidebar-project__chevron ${isExpanded ? 'sidebar-project__chevron--open' : ''}`} size={14} />
                <Folder size={16} />
                <span className="sidebar-project__name">{project.name}</span>
                {runningCount > 0 && (
                  <span className="sidebar-project__count" title={`正在运行 ${runningCount} 个会话`}>
                    <LoaderCircle size={11} />
                    <span>{runningCount}</span>
                  </span>
                )}
                <span
                  className="sidebar-project__drag-handle"
                  draggable
                  onClick={(event) => event.stopPropagation()}
                  onDragStart={(event) => handleDragStart(event, project.hash_id)}
                  onDragEnd={handleDragEnd}
                  title="拖动调整项目顺序"
                >
                  <GripVertical size={13} />
                </span>
              </button>
              {isExpanded && (
                <div className="sidebar-project__sessions">
                  {projectSessions.map((session) => (
                    <div
                      key={session.id}
                      className={`sidebar__item ${session.id === currentSessionId ? 'sidebar__item--active' : ''}`}
                      onClick={() => void handleSelect(session.id, project.hash_id)}
                      title={formatRelativeTime(session.updated_at || session.created_at)}
                      draggable={!session.running}
                      onDragStart={(event) => handleSessionDragStart(event, session.id)}
                      onDragEnd={handleSessionDragEnd}
                    >
                      {session.running && <span className="sidebar__running" title="正在运行" />}
                      <div className="sidebar__item-info">
                        <div className="sidebar__item-title">{session.title}</div>
                      </div>
                      <button className="sidebar__item-delete" onClick={(event) => { event.stopPropagation(); handleDelete(session.id, session.title) }} title="删除">×</button>
                    </div>
                  ))}
                  {projectSessions.length === 0 && <div className="sidebar-project__empty">暂无会话</div>}
                </div>
              )}
            </section>
          )
        })}
        {visibleProjects.length === 0 && <div className="sidebar__empty">请在项目设置中启用项目</div>}
      </div>

      <div className="sidebar__footer">
        <button className="sidebar__project-btn" onClick={() => openSettings('projects')}>
          <Settings2 size={16} />
          <span>管理项目</span>
          {projects.length > visibleProjects.length && <span className="sidebar__hidden-count">已隐藏 {projects.length - visibleProjects.length}</span>}
        </button>
      </div>
    </aside>
  )
}

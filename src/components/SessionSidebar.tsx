import { useEffect, useMemo, useRef, useState, type DragEvent, type MouseEvent } from 'react'
import { createPortal } from 'react-dom'
import { Archive, ChevronRight, EyeOff, Folder, LoaderCircle, MoreHorizontal, Pencil, Trash2 } from 'lucide-react'
import { useSessionStore } from '@/stores/sessionStore'
import { useAppStore } from '@/stores/appStore'
import { useChatStore } from '@/stores/chatStore'
import { useUIStore } from '@/stores/uiStore'
import { useNewSessionDraftStore } from '@/stores/newSessionDraftStore'
import * as api from '@/services/api'
import type { ProjectConfig, Session } from '@/types'

function formatRelativeTime(timestamp?: number): string {
  if (!timestamp) return '时间未知'
  const seconds = Math.max(0, Math.floor(Date.now() / 1000 - timestamp))
  if (seconds < 60) return '刚刚'
  if (seconds < 3600) return `${Math.floor(seconds / 60)} 分钟前`
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} 小时前`
  return `${Math.floor(seconds / 86400)} 天前`
}

function formatTime(timestamp?: number): string {
  return timestamp ? new Date(timestamp * 1000).toLocaleString('zh-CN', { hour12: false }) : '时间未知'
}

type SidebarMenu = { kind: 'project' | 'session'; id: string; top: number; left: number }

export default function SessionSidebar() {
  const { sessions, currentSessionId, sessionNotices, startNewSession, switchSession, deleteSession, archiveSession, moveSession, updateSessionTitle } = useSessionStore()
  const { projects, currentProjectHashId, selectProject, reorderProjects, fetchProjects, setProjectEnabled } = useAppStore()
  const { loadMessages, clearBubbles } = useChatStore()
  const { showConfirm, openProjectDialog, openSettings, showNotice } = useUIStore()
  const collapsed = useUIStore((state) => state.sidebarCollapsed)
  const visibleProjects = useMemo(() => projects.filter((project) => project.enabled), [projects])
  const [expanded, setExpanded] = useState<Set<string>>(new Set())
  const [draggedProjectId, setDraggedProjectId] = useState<string | null>(null)
  const [dropTarget, setDropTarget] = useState<{ id: string; position: 'before' | 'after' } | null>(null)
  const [draggedSessionId, setDraggedSessionId] = useState<string | null>(null)
  const [sessionDropTarget, setSessionDropTarget] = useState<string | null>(null)
  const [hoveredSession, setHoveredSession] = useState<{ session: Session; top: number; left: number } | null>(null)
  const [hoveredProject, setHoveredProject] = useState<{ id: string; top: number; left: number } | null>(null)
  const [menu, setMenu] = useState<SidebarMenu | null>(null)
  const [editingSession, setEditingSession] = useState<{ id: string; title: string } | null>(null)
  const [savingTitleId, setSavingTitleId] = useState<string | null>(null)
  const projectPreviewTimer = useRef<number | null>(null)
  const projectActionPointerDown = useRef(false)
  // 点击项目标题时由 toggleProject 决定展开状态，避免选中后又被自动展开覆盖。
  const clickedProject = useRef<string | null>(null)

  useEffect(() => {
    setExpanded((current) => {
      if (current.size > 0) return current
      return new Set(visibleProjects.map((project) => project.hash_id))
    })
  }, [visibleProjects])

  useEffect(() => {
    if (!currentProjectHashId) return
    if (clickedProject.current === currentProjectHashId) {
      clickedProject.current = null
      return
    }
    setExpanded((current) => current.has(currentProjectHashId) ? current : new Set(current).add(currentProjectHashId))
  }, [currentProjectHashId])

  useEffect(() => window.electronAPI?.onTaskNotificationClick((sessionId) => {
    void (async () => {
      const session = useSessionStore.getState().sessions.find((item) => item.id === sessionId)
      if (!session) return
      const app = useAppStore.getState()
      if (app.projects.some((project) => project.hash_id === session.project_id && !project.enabled)) {
        await app.setProjectEnabled(session.project_id, true)
      }
      const ui = useUIStore.getState()
      ui.closeSettings()
      ui.closeProviderDialog()
      ui.closeProjectDialog()
      ui.closeConfirm()
      useSessionStore.getState().switchSession(sessionId)
      useAppStore.getState().selectProject(session.project_id)
      setExpanded((current) => new Set(current).add(session.project_id))
      await useChatStore.getState().loadMessages(sessionId)
    })().catch((error) => {
      useUIStore.getState().showNotice(error instanceof Error ? error.message : '打开会话失败', 'error')
    })
  }), [])

  useEffect(() => {
    if (!menu) return
    const close = () => setMenu(null)
    const onKeyDown = (event: KeyboardEvent) => { if (event.key === 'Escape') close() }
    window.addEventListener('scroll', close, true)
    window.addEventListener('resize', close)
    window.addEventListener('keydown', onKeyDown)
    return () => {
      window.removeEventListener('scroll', close, true)
      window.removeEventListener('resize', close)
      window.removeEventListener('keydown', onKeyDown)
    }
  }, [menu])

  useEffect(() => {
    if (!hoveredProject) return
    const close = (event: Event) => {
      if (event.target instanceof Element && event.target.closest('.sidebar-project-preview')) return
      setHoveredProject(null)
    }
    window.addEventListener('scroll', close, true)
    window.addEventListener('resize', close)
    return () => {
      window.removeEventListener('scroll', close, true)
      window.removeEventListener('resize', close)
    }
  }, [hoveredProject])

  useEffect(() => () => {
    if (projectPreviewTimer.current !== null) window.clearTimeout(projectPreviewTimer.current)
  }, [])

  const targetProjectId = visibleProjects.some((project) => project.hash_id === currentProjectHashId)
    ? currentProjectHashId
    : visibleProjects[0]?.hash_id

  const handleNew = () => {
    startNewSession(targetProjectId || '')
    const draft = useNewSessionDraftStore.getState()
    const projectId = visibleProjects.some((project) => project.hash_id === draft.projectId)
      ? draft.projectId : targetProjectId || ''
    if (projectId !== draft.projectId) draft.setProject(projectId)
    if (projectId) {
      selectProject(projectId)
      setExpanded((current) => new Set(current).add(projectId))
    }
    clearBubbles()
    window.requestAnimationFrame(() => document.querySelector<HTMLTextAreaElement>('.input-bar__textarea')?.focus())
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

  const selectSidebarProject = (projectId: string) => {
    if (projectId !== currentProjectHashId) clickedProject.current = projectId
    selectProject(projectId)
    const draft = useNewSessionDraftStore.getState()
    if (draft.active) draft.setProject(projectId)
    toggleProject(projectId)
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

  const saveSessionTitle = async () => {
    if (!editingSession || savingTitleId) return
    const { id, title } = editingSession
    const trimmed = title.trim()
    if (!trimmed) return
    if (trimmed === sessions.find((session) => session.id === id)?.title) {
      setEditingSession(null)
      return
    }
    setSavingTitleId(id)
    try {
      await api.patchSession(id, trimmed)
      updateSessionTitle(id, trimmed)
      setEditingSession(null)
    } catch (error) {
      showNotice(error instanceof Error ? error.message : '重命名会话失败', 'error')
    } finally {
      setSavingTitleId(null)
    }
  }

  const refreshCurrentChat = async () => {
    const nextId = useSessionStore.getState().currentSessionId
    if (nextId) await loadMessages(nextId)
    else clearBubbles()
  }

  const handleArchive = async (id: string) => {
    try {
      setHoveredSession(null)
      await archiveSession(id)
      if (id === currentSessionId) {
        const state = useSessionStore.getState()
        const next = state.sessions.find((session) => visibleProjects.some((project) => project.hash_id === session.project_id))
        state.setSessions(state.sessions, next?.id || '')
        if (next) selectProject(next.project_id)
        await refreshCurrentChat()
      }
      showNotice('会话已归档')
    } catch (error) {
      showNotice(error instanceof Error ? error.message : '归档会话失败', 'error')
    }
  }

  const handleDeleteProject = (projectId: string, name: string) => {
    showConfirm({
      message: `确定要删除项目“${name}”吗？该项目的全部会话（包括已归档会话）也会永久删除。`,
      danger: true,
      confirmText: '删除项目',
      onConfirm: async () => {
        await api.deleteProject(projectId)
        await fetchProjects()
        await useSessionStore.getState().fetchSessions()
        const sessionState = useSessionStore.getState()
        const visible = new Set(useAppStore.getState().projects.filter((project) => project.enabled).map((project) => project.hash_id))
        const next = sessionState.sessions.find((session) => session.id === sessionState.currentSessionId && visible.has(session.project_id))
          || sessionState.sessions.find((session) => visible.has(session.project_id))
        sessionState.setSessions(sessionState.sessions, next?.id || '')
        if (next) selectProject(next.project_id)
        await refreshCurrentChat()
      },
    })
  }

  const showSessionPreview = (session: Session, element: HTMLElement) => {
    if (menu) return
    setHoveredProject(null)
    const rect = element.getBoundingClientRect()
    setHoveredSession({ session, left: Math.min(rect.right + 8, window.innerWidth - 330), top: Math.min(rect.top, window.innerHeight - 190) })
  }

  const showProjectPreview = (project: ProjectConfig, element: HTMLElement) => {
    if (projectPreviewTimer.current !== null) window.clearTimeout(projectPreviewTimer.current)
    if (menu) return
    setHoveredSession(null)
    const rect = element.getBoundingClientRect()
    const directoryCount = (project.path ? 1 : 0) + (project.auxiliary_paths?.length || 0)
    const estimatedHeight = Math.min(window.innerHeight - 16, 90 + directoryCount * 54)
    setHoveredProject({
      id: project.hash_id,
      left: Math.max(8, Math.min(rect.right + 8, window.innerWidth - 392)),
      top: Math.max(8, Math.min(rect.top, window.innerHeight - estimatedHeight - 8)),
    })
  }

  const hideProjectPreviewSoon = () => {
    if (projectPreviewTimer.current !== null) window.clearTimeout(projectPreviewTimer.current)
    projectPreviewTimer.current = window.setTimeout(() => setHoveredProject(null), 120)
  }

  const openMenu = (event: MouseEvent<HTMLButtonElement>, kind: SidebarMenu['kind'], id: string) => {
    event.stopPropagation()
    setHoveredSession(null)
    setHoveredProject(null)
    const rect = event.currentTarget.getBoundingClientRect()
    const height = kind === 'session' || id !== 'default' ? 126 : 90
    const top = rect.bottom + height + 6 <= window.innerHeight ? rect.bottom + 4 : Math.max(8, rect.top - height - 4)
    setMenu({ kind, id, top, left: Math.max(8, Math.min(rect.left, window.innerWidth - 208)) })
  }

  const handleDragStart = (event: DragEvent<HTMLElement>, projectId: string) => {
    if (projectActionPointerDown.current) {
      event.preventDefault()
      return
    }
    event.stopPropagation()
    setHoveredProject(null)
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
    projectActionPointerDown.current = false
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

  const menuProject = menu?.kind === 'project' ? projects.find((project) => project.hash_id === menu.id) : undefined
  const menuSession = menu?.kind === 'session' ? sessions.find((session) => session.id === menu.id) : undefined
  const previewProject = hoveredProject ? projects.find((project) => project.hash_id === hoveredProject.id) : undefined

  return <>
    <aside className={`sidebar ${collapsed ? 'sidebar--collapsed' : ''}`}>
      <div className="sidebar__header">
        <button className="sidebar__new-btn" onClick={handleNew}>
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
              <div
                className={`sidebar-project__header ${project.hash_id === currentProjectHashId ? 'sidebar-project__header--selected' : ''} ${menu?.kind === 'project' && menu.id === project.hash_id ? 'sidebar-project__header--menu-open' : ''}`}
                role="button"
                tabIndex={0}
                draggable
                aria-label={`${project.name}，点击展开或收起，拖动可调整顺序`}
                onClick={() => selectSidebarProject(project.hash_id)}
                onKeyDown={(event) => { if (event.target === event.currentTarget && (event.key === 'Enter' || event.key === ' ')) { event.preventDefault(); selectSidebarProject(project.hash_id) } }}
                onPointerDown={(event) => { if (!(event.target instanceof Element && event.target.closest('.sidebar-project__actions'))) projectActionPointerDown.current = false }}
                onMouseEnter={(event) => showProjectPreview(project, event.currentTarget)}
                onMouseLeave={hideProjectPreviewSoon}
                onFocus={(event) => showProjectPreview(project, event.currentTarget)}
                onBlur={hideProjectPreviewSoon}
                onDragStart={(event) => handleDragStart(event, project.hash_id)}
                onDragEnd={handleDragEnd}
              >
                <ChevronRight className={`sidebar-project__chevron ${isExpanded ? 'sidebar-project__chevron--open' : ''}`} size={13} />
                <Folder size={15} />
                <span className="sidebar-project__name">{project.name}</span>
                {runningCount > 0 && (
                  <span className="sidebar-project__count" title={`正在运行 ${runningCount} 个会话`}>
                    <LoaderCircle size={11} />
                    <span>{runningCount}</span>
                  </span>
                )}
                <span className="sidebar-project__actions">
                  <button className="sidebar-action" onPointerDown={(event) => { event.stopPropagation(); projectActionPointerDown.current = true }} onPointerUp={() => { projectActionPointerDown.current = false }} onPointerCancel={() => { projectActionPointerDown.current = false }} onClick={(event) => openMenu(event, 'project', project.hash_id)} title="更多项目操作" aria-label={`${project.name} 的更多操作`} aria-haspopup="menu" aria-expanded={menu?.kind === 'project' && menu.id === project.hash_id}><MoreHorizontal size={16} /></button>
                </span>
              </div>
              {isExpanded && (
                <div className="sidebar-project__sessions">
                  {projectSessions.map((session) => (
                    <div
                      key={session.id}
                      className={`sidebar__item ${session.id === currentSessionId ? 'sidebar__item--active' : ''} ${menu?.kind === 'session' && menu.id === session.id ? 'sidebar__item--menu-open' : ''}`}
                      onClick={() => void handleSelect(session.id, project.hash_id)}
                      onMouseEnter={(event) => showSessionPreview(session, event.currentTarget)}
                      onMouseLeave={() => setHoveredSession(null)}
                      onFocus={(event) => showSessionPreview(session, event.currentTarget)}
                      onBlur={() => setHoveredSession(null)}
                      draggable={!session.running}
                      onDragStart={(event) => handleSessionDragStart(event, session.id)}
                      onDragEnd={handleSessionDragEnd}
                    >
                      {session.running
                        ? <LoaderCircle className="sidebar__running" size={13} aria-label="正在运行" />
                        : session.id !== currentSessionId && sessionNotices[session.id]
                          ? <span
                              className={`sidebar__notice sidebar__notice--${sessionNotices[session.id]}`}
                              title={{ completed: '已完成，未查看', stopped: '已停止，未查看', error: '运行出错，未查看' }[sessionNotices[session.id]]}
                              aria-label={{ completed: '已完成，未查看', stopped: '已停止，未查看', error: '运行出错，未查看' }[sessionNotices[session.id]]}
                            />
                          : null}
                      <div className="sidebar__item-info">
                        <div className="sidebar__item-title">{session.title}</div>
                      </div>
                      <span className="sidebar__item-actions">
                        <button className="sidebar-action" onClick={(event) => openMenu(event, 'session', session.id)} title="更多会话操作" aria-label={`${session.title} 的更多操作`} aria-haspopup="menu" aria-expanded={menu?.kind === 'session' && menu.id === session.id}><MoreHorizontal size={16} /></button>
                      </span>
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
        <button className="sidebar__footer-btn" onClick={() => openSettings()} title="打开设置" aria-label="更多：打开设置">
          <MoreHorizontal size={16} /><span>更多</span>
        </button>
      </div>
    </aside>
    {menu && createPortal(<>
      <div className="sidebar-menu-backdrop" onClick={() => setMenu(null)} />
      <div className="sidebar-menu" style={{ top: menu.top, left: menu.left }} role="menu" aria-label={menu.kind === 'project' ? '项目操作' : '会话操作'} onKeyDown={(event) => {
        if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return
        const items = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>('button:not(:disabled)'))
        const index = items.indexOf(document.activeElement as HTMLButtonElement)
        items[(index + (event.key === 'ArrowDown' ? 1 : items.length - 1)) % items.length]?.focus()
        event.preventDefault()
      }}>
        {menuProject && <>
          {menuProject.hash_id !== 'default' && <button role="menuitem" autoFocus onClick={() => { setMenu(null); openProjectDialog(menuProject.hash_id) }}><Pencil size={15} />编辑项目</button>}
          <button role="menuitem" autoFocus={menuProject.hash_id === 'default'} onClick={() => { setMenu(null); void setProjectEnabled(menuProject.hash_id, false).catch((error) => showNotice(error instanceof Error ? error.message : '隐藏项目失败', 'error')) }}><EyeOff size={15} />隐藏项目</button>
          {menuProject.hash_id !== 'default' && <><div className="sidebar-menu__divider" /><button className="sidebar-menu__danger" role="menuitem" onClick={() => { setMenu(null); handleDeleteProject(menuProject.hash_id, menuProject.name) }}><Trash2 size={15} />删除项目</button></>}
        </>}
        {menuSession && <>
          <button role="menuitem" autoFocus disabled={savingTitleId === menuSession.id} onClick={() => { setMenu(null); setEditingSession({ id: menuSession.id, title: menuSession.title }) }}><Pencil size={15} />重命名</button>
          <button role="menuitem" disabled={menuSession.running} onClick={() => { setMenu(null); void handleArchive(menuSession.id) }}><Archive size={15} />归档会话</button>
          <div className="sidebar-menu__divider" />
          <button className="sidebar-menu__danger" role="menuitem" onClick={() => { setMenu(null); handleDelete(menuSession.id, menuSession.title) }}><Trash2 size={15} />删除会话</button>
        </>}
      </div>
    </>, document.body)}
    {editingSession && createPortal(
      <div className="dialog-overlay" onClick={() => { if (!savingTitleId) setEditingSession(null) }}>
        <form
          className="dialog rename-session-dialog"
          role="dialog"
          aria-modal="true"
          aria-labelledby="rename-session-title"
          onClick={(event) => event.stopPropagation()}
          onKeyDown={(event) => { if (event.key === 'Escape' && !savingTitleId) setEditingSession(null) }}
          onSubmit={(event) => { event.preventDefault(); void saveSessionTitle() }}
        >
          <div className="dialog__header">
            <span className="dialog__title" id="rename-session-title">重命名会话</span>
            <button type="button" className="dialog__close" aria-label="关闭" disabled={Boolean(savingTitleId)} onClick={() => setEditingSession(null)}>×</button>
          </div>
          <div className="dialog__body">
            <label className="form-label" htmlFor="rename-session-input">会话标题</label>
            <input
              id="rename-session-input"
              className="form-input"
              autoFocus
              maxLength={200}
              value={editingSession.title}
              onFocus={(event) => event.currentTarget.select()}
              onChange={(event) => setEditingSession({ ...editingSession, title: event.target.value })}
            />
          </div>
          <div className="dialog__footer">
            <button type="button" className="btn btn--ghost" disabled={Boolean(savingTitleId)} onClick={() => setEditingSession(null)}>取消</button>
            <button type="submit" className="btn btn--primary" disabled={!editingSession.title.trim() || Boolean(savingTitleId)}>{savingTitleId ? '保存中…' : '保存'}</button>
          </div>
        </form>
      </div>, document.body,
    )}
    {hoveredSession && !menu && createPortal(
      <div className="sidebar-preview" style={{ left: Math.max(8, hoveredSession.left), top: Math.max(8, hoveredSession.top) }} role="tooltip">
        <div className="sidebar-preview__title">{hoveredSession.session.title}</div>
        {hoveredSession.session.preview && <div className="sidebar-preview__content">{hoveredSession.session.preview}</div>}
        <div className="sidebar-preview__time">更新于 {formatTime(hoveredSession.session.updated_at || hoveredSession.session.created_at)} · {formatRelativeTime(hoveredSession.session.updated_at || hoveredSession.session.created_at)}</div>
      </div>, document.body,
    )}
    {previewProject && hoveredProject && !menu && createPortal(
      <div className="sidebar-project-preview" style={{ left: hoveredProject.left, top: hoveredProject.top }} role="tooltip" onMouseEnter={() => { if (projectPreviewTimer.current !== null) window.clearTimeout(projectPreviewTimer.current) }} onMouseLeave={() => setHoveredProject(null)}>
        <div className="sidebar-project-preview__heading"><Folder size={16} /><strong>{previewProject.name}</strong></div>
        <div className="sidebar-project-preview__count">{sessions.filter((session) => session.project_id === previewProject.hash_id).length} 个会话</div>
        <div className="sidebar-project-preview__directories">
          {previewProject.path ? <div className="sidebar-project-preview__directory"><span>主目录</span><div>{previewProject.path}</div></div> : <div className="sidebar-project-preview__empty">未设置固定目录</div>}
          {(previewProject.auxiliary_paths || []).map((path, index) => <div className="sidebar-project-preview__directory" key={`${index}-${path}`}><span>辅助目录 {index + 1}</span><div>{path}</div></div>)}
        </div>
      </div>, document.body,
    )}
  </>
}

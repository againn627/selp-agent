import { useEffect, useMemo, useRef, useState, type DragEvent, type MouseEvent, type PointerEvent as ReactPointerEvent } from 'react'
import { createPortal } from 'react-dom'
import { Archive, ChevronRight, EyeOff, Folder, FolderInput, LoaderCircle, MoreHorizontal, Pencil, Search, Trash2 } from 'lucide-react'
import { useSessionStore } from '@/stores/sessionStore'
import { useAppStore } from '@/stores/appStore'
import { useChatStore } from '@/stores/chatStore'
import { useUIStore } from '@/stores/uiStore'
import { useNewSessionDraftStore } from '@/stores/newSessionDraftStore'
import { useSidebarSectionsStore } from '@/stores/sidebarSectionsStore'
import { useInteractionStore } from '@/stores/interactionStore'
import { useRecentSessions, lastTalkAt, RECENT_VISIBLE_ROWS } from '@/utils/recentSessions'
import { activateSession } from '@/utils/openSession'
import { formatCompactTime, formatFullTime } from '@/utils/timeLabel'
import { sidebarDragScrollSpeed } from '@/utils/sidebarDragScroll'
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

type SidebarMenu = { kind: 'project' | 'session'; id: string; top: number; left: number }

/** 悬停多久才弹预览：太短会让滚动时鼠标掠过就弹，太长又显得迟。 */
const SESSION_PREVIEW_DELAY = 350

export default function SessionSidebar() {
  const { sessions, currentSessionId, sessionNotices, startNewSession, deleteSession, archiveSession, moveSession, updateSessionTitle } = useSessionStore()
  const { projects, currentProjectHashId, selectProject, reorderProjects, fetchProjects, setProjectEnabled } = useAppStore()
  const { loadMessages, clearBubbles } = useChatStore()
  const { showConfirm, openProjectDialog, openSettings, showNotice } = useUIStore()
  const openSearch = useUIStore((state) => state.openSearch)
  const collapsed = useUIStore((state) => state.sidebarCollapsed)
  // 等用户填写的请求：这些会话不算“还在跑”，改成提示条数。
  const pendingInputs = useInteractionStore((state) => state.pending)
  const visibleProjects = useMemo(() => projects.filter((project) => project.enabled), [projects])
  const recentSessions = useRecentSessions()
  const recentCollapsed = useSidebarSectionsStore((state) => state.recentCollapsed)
  const setRecentCollapsed = useSidebarSectionsStore((state) => state.setRecentCollapsed)
  const projectsCollapsed = useSidebarSectionsStore((state) => state.projectsCollapsed)
  const setProjectsCollapsed = useSidebarSectionsStore((state) => state.setProjectsCollapsed)
  const recentHeight = useSidebarSectionsStore((state) => state.recentHeight)
  const setRecentHeight = useSidebarSectionsStore((state) => state.setRecentHeight)
  const projectNames = useMemo(() => new Map(projects.map((project) => [project.hash_id, project.name])), [projects])
  // 每个项目一行，原来逐项目 sessions.filter 是 O(项目×会话)，而且每次重渲染都重算；
  // 改成一次性分组，会话或项目变了才重建。
  const sessionsByProject = useMemo(() => {
    const grouped = new Map<string, Session[]>()
    for (const session of sessions) {
      const list = grouped.get(session.project_id)
      if (list) list.push(session)
      else grouped.set(session.project_id, [session])
    }
    return grouped
  }, [sessions])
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
  const [moveMenu, setMoveMenu] = useState<{ top: number; left: number; maxHeight: number } | null>(null)
  const [movingTo, setMovingTo] = useState<string | null>(null)
  const moveTriggerRef = useRef<HTMLButtonElement>(null)
  const moveSubmenuRef = useRef<HTMLDivElement>(null)
  const projectsListRef = useRef<HTMLDivElement>(null)
  const projectPreviewTimer = useRef<number | null>(null)
  // 会话悬停预览也要延迟：侧栏滚动时鼠标会一路滑过很多行，
  // 每行都立刻 setHoveredSession 就会带着整个侧栏跟着重渲染。
  const sessionPreviewTimer = useRef<number | null>(null)
  const sessionPreviewRaf = useRef(0)
  const recentListRef = useRef<HTMLDivElement | null>(null)
  /** 拖动中的临时高度；松开鼠标才写回 store。 */
  const recentDrag = useRef<{ startY: number; startHeight: number; full: number; min: number; height: number } | null>(null)
  const [dragHeight, setDragHeight] = useState<number | null>(null)
  /** 没手动拖过时，量出刚好显示全部条目的高度，避免最后一条被切成半行。 */
  const [recentFitHeight, setRecentFitHeight] = useState<number | null>(null)
  const projectActionPointerDown = useRef(false)
  // 点击项目标题时由 toggleProject 决定展开状态，避免选中后又被自动展开覆盖。
  const clickedProject = useRef<string | null>(null)

  useEffect(() => {
    if (!draggedProjectId && !draggedSessionId) return
    let frame = 0
    let previousTime = 0
    let point: { x: number; y: number } | null = null
    let stopped = false
    const track = (event: globalThis.DragEvent) => { point = { x: event.clientX, y: event.clientY } }
    const stop = () => { stopped = true; cancelAnimationFrame(frame) }
    const scroll = (time: number) => {
      if (stopped) return
      const list = projectsListRef.current
      if (list && point) {
        const rect = list.getBoundingClientRect()
        if (point.x >= rect.left && point.x <= rect.right) {
          const speed = sidebarDragScrollSpeed(point.y, rect.top, rect.height)
          list.scrollTop += speed * Math.min(32, previousTime ? time - previousTime : 16) / 1000
        }
      }
      previousTime = time
      frame = requestAnimationFrame(scroll)
    }
    window.addEventListener('dragover', track)
    window.addEventListener('drop', stop)
    window.addEventListener('dragend', stop)
    window.addEventListener('blur', stop)
    frame = requestAnimationFrame(scroll)
    return () => {
      stop()
      window.removeEventListener('dragover', track)
      window.removeEventListener('drop', stop)
      window.removeEventListener('dragend', stop)
      window.removeEventListener('blur', stop)
    }
  }, [draggedProjectId, draggedSessionId])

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
      const ui = useUIStore.getState()
      ui.closeSettings()
      ui.closeProviderDialog()
      ui.closeProjectDialog()
      ui.closeConfirm()
      setExpanded((current) => new Set(current).add(session.project_id))
      await activateSession(sessionId)
    })().catch((error) => {
      useUIStore.getState().showNotice(error instanceof Error ? error.message : '打开会话失败', 'error')
    })
  }), [])

  useEffect(() => {
    if (!menu) { setMoveMenu(null); return }
    const close = () => { setMoveMenu(null); setMenu(null) }
    const onScroll = (event: Event) => {
      // Scrolling the project submenu must not dismiss the parent menu.
      if (event.target instanceof Element && event.target.closest('.sidebar-menu')) return
      close()
    }
    const onKeyDown = (event: KeyboardEvent) => { if (event.key === 'Escape') close() }
    window.addEventListener('scroll', onScroll, true)
    window.addEventListener('resize', close)
    window.addEventListener('keydown', onKeyDown)
    return () => {
      window.removeEventListener('scroll', onScroll, true)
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

  // 预览浮层是 position: fixed，不跟着列表滚：一旦列表开始滚就收起，
  // 否则它会挂着不动、还跟着重绘。
  useEffect(() => {
    if (!hoveredSession) return
    const close = () => setHoveredSession(null)
    window.addEventListener('scroll', close, true)
    window.addEventListener('resize', close)
    return () => {
      window.removeEventListener('scroll', close, true)
      window.removeEventListener('resize', close)
    }
  }, [hoveredSession])

  useEffect(() => () => {
    if (projectPreviewTimer.current !== null) window.clearTimeout(projectPreviewTimer.current)
    if (sessionPreviewTimer.current !== null) window.clearTimeout(sessionPreviewTimer.current)
    if (sessionPreviewRaf.current) cancelAnimationFrame(sessionPreviewRaf.current)
  }, [])

  /**
   * 量出“刚好露 5 条”的高度作为默认高度与向下拖的上限：
   * 条目超过 5 条时高度不跟着变高，多的在里面滚；不足 5 条时自动缩到刚好够显示。
   */
  useEffect(() => {
    if (recentCollapsed) return
    const list = recentListRef.current
    if (!list) return
    const measure = () => {
      const rows = Array.from(list.children).map((row) => {
        const element = row as HTMLElement
        return element.offsetHeight + (Number.parseFloat(getComputedStyle(element).marginBottom) || 0)
      })
      const content = rows.reduce((sum, height) => sum + height, 0)
      const visible = rows.slice(0, RECENT_VISIBLE_ROWS).reduce((sum, height) => sum + height, 0)
      // +1 是列表顶部的 1px 内边距。
      const next = visible > 0 ? Math.min(content, visible) + 1 : 0
      setRecentFitHeight((current) => (next > 0 && next !== current ? next : current))
    }
    measure()
    const observer = new ResizeObserver(measure)
    Array.from(list.children).forEach((row) => observer.observe(row))
    return () => observer.disconnect()
  }, [recentCollapsed, recentSessions])

  // 优先用拖动中的值，其次存下的值（且不超过 5 条的固定高度），都没有就刚好露 5 条。
  const recentListHeight = (() => {
    const wanted = dragHeight ?? (recentHeight || undefined)
    if (!wanted) return recentFitHeight ?? undefined
    return recentFitHeight ? Math.min(wanted, recentFitHeight) : wanted
  })()

  /**
   * 拖动“最近”与“项目”之间那条线：向上收缩，向下展开。
   * 向下最多到刚好完整显示 5 条（条目更多就在里面滚），向上最少留一条。
   */
  const startRecentResize = (event: ReactPointerEvent<HTMLDivElement>) => {
    const list = recentListRef.current
    if (!list) return
    event.preventDefault()
    const full = recentFitHeight || list.scrollHeight
    const first = list.firstElementChild as HTMLElement | null
    const min = first ? first.offsetHeight + 2 : 36
    const startHeight = Math.round(list.getBoundingClientRect().height)
    recentDrag.current = { startY: event.clientY, startHeight, full, min, height: startHeight }
    setDragHeight(startHeight)

    const onMove = (moveEvent: PointerEvent) => {
      const drag = recentDrag.current
      if (!drag) return
      const next = Math.min(drag.full, Math.max(drag.min, drag.startHeight + (moveEvent.clientY - drag.startY)))
      drag.height = next
      setDragHeight(next)
    }
    const finish = () => {
      window.removeEventListener('pointermove', onMove)
      window.removeEventListener('pointerup', finish)
      window.removeEventListener('pointercancel', finish)
      const height = recentDrag.current?.height
      recentDrag.current = null
      setDragHeight(null)
      if (height) setRecentHeight(Math.round(height))
    }
    window.addEventListener('pointermove', onMove)
    window.addEventListener('pointerup', finish)
    window.addEventListener('pointercancel', finish)
  }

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

  const handleSelect = async (sessionId: string) => {
    if (sessionId === currentSessionId) return
    const session = sessions.find((item) => item.id === sessionId)
    await activateSession(sessionId)
    if (session) setExpanded((current) => new Set(current).add(session.project_id))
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
        try {
          await deleteSession(id)
          // 与归档一致：当前会话被删后落到可见项目里的会话，
          // 否则列表会选中隐藏项目的会话，看起来像没刷新。
          const state = useSessionStore.getState()
          const next = state.sessions.find((session) => visibleProjects.some((project) => project.hash_id === session.project_id))
          state.setSessions(state.sessions, next?.id || '')
          if (next) selectProject(next.project_id)
          await refreshCurrentChat()
        } catch (error) {
          showNotice(error instanceof Error ? error.message : '删除会话失败', 'error')
        }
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
    if (sessionPreviewTimer.current !== null) window.clearTimeout(sessionPreviewTimer.current)
    // 先延迟 350ms，指针只是滑过就什么都不做；量位置放 rAF 里，不阻塞本次滚动帧。
    sessionPreviewTimer.current = window.setTimeout(() => {
      sessionPreviewTimer.current = null
      if (!element.isConnected) return
      if (sessionPreviewRaf.current) cancelAnimationFrame(sessionPreviewRaf.current)
      sessionPreviewRaf.current = requestAnimationFrame(() => {
        sessionPreviewRaf.current = 0
        if (!element.isConnected) return
        const rect = element.getBoundingClientRect()
        setHoveredSession({
          session,
          left: Math.min(rect.right + 8, window.innerWidth - 330),
          top: Math.min(rect.top, window.innerHeight - 190),
        })
      })
    }, SESSION_PREVIEW_DELAY)
  }

  const hideSessionPreview = () => {
    if (sessionPreviewTimer.current !== null) {
      window.clearTimeout(sessionPreviewTimer.current)
      sessionPreviewTimer.current = null
    }
    if (sessionPreviewRaf.current) {
      cancelAnimationFrame(sessionPreviewRaf.current)
      sessionPreviewRaf.current = 0
    }
    setHoveredSession(null)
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
    setMoveMenu(null)
    setHoveredSession(null)
    setHoveredProject(null)
    const rect = event.currentTarget.getBoundingClientRect()
    const height = kind === 'session' ? 160 : id !== 'default' ? 126 : 90
    const top = rect.bottom + height + 6 <= window.innerHeight ? rect.bottom + 4 : Math.max(8, rect.top - height - 4)
    setMenu({ kind, id, top, left: Math.max(8, Math.min(rect.left, window.innerWidth - 208)) })
  }

  const openMoveMenu = (trigger: HTMLButtonElement) => {
    if (trigger.disabled) return
    const row = trigger.getBoundingClientRect()
    const parent = trigger.closest('.sidebar-menu')?.getBoundingClientRect() || row
    const maxHeight = Math.min(300, window.innerHeight - 16)
    const height = Math.min(maxHeight, visibleProjects.length * 34 + 10)
    const left = parent.right + 220 <= window.innerWidth - 8 ? parent.right : parent.left - 220
    setMoveMenu({
      left: Math.max(8, left),
      top: Math.max(8, Math.min(row.top, window.innerHeight - height - 8)),
      maxHeight,
    })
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
    const rect = (event.currentTarget.querySelector('.sidebar-project__header') || event.currentTarget).getBoundingClientRect()
    const position = event.clientY < rect.top + rect.height / 2 ? 'before' : 'after'
    setDropTarget({ id: projectId, position })
  }

  const handleDrop = async (event: DragEvent<HTMLElement>, targetId: string) => {
    event.preventDefault()
    const sourceId = draggedProjectId || event.dataTransfer.getData('text/plain')
    const rect = (event.currentTarget.querySelector('.sidebar-project__header') || event.currentTarget).getBoundingClientRect()
    const position = event.clientY < rect.top + rect.height / 2 ? 'before' : 'after'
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
    hideSessionPreview()
    setHoveredProject(null)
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

  const moveSessionToProject = async (sessionId: string, projectId: string): Promise<boolean> => {
    try {
      await moveSession(sessionId, projectId)
      if (useSessionStore.getState().currentSessionId === sessionId) selectProject(projectId)
      setExpanded((current) => new Set(current).add(projectId))
      requestAnimationFrame(() => projectsListRef.current?.querySelector(`[data-project-id="${CSS.escape(projectId)}"]`)?.scrollIntoView({ block: 'nearest' }))
      const project = projects.find((item) => item.hash_id === projectId)
      showNotice(`会话已移动到${project?.name || '目标项目'}`)
      return true
    } catch (error) {
      showNotice(error instanceof Error ? error.message : '移动会话失败', 'error')
      return false
    }
  }

  const handleProjectDrop = async (event: DragEvent<HTMLElement>, projectId: string) => {
    if (draggedSessionId) {
      event.preventDefault()
      const sessionId = draggedSessionId
      setDraggedSessionId(null)
      setSessionDropTarget(null)
      const session = sessions.find((item) => item.id === sessionId)
      if (!session || session.project_id === projectId) return
      await moveSessionToProject(sessionId, projectId)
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

      {/* 最近对话：按最后一次对话时间排，只显示最近 5 条；不跟着项目列表滚动。 */}
      {recentSessions.length > 1 && (
        <div className="sidebar-recent">
          <button className="sidebar-section-header" onClick={() => setRecentCollapsed(!recentCollapsed)} aria-expanded={!recentCollapsed}>
            <ChevronRight className={`sidebar-project__chevron ${recentCollapsed ? '' : 'sidebar-project__chevron--open'}`} size={13} />
            <span>最近</span>
          </button>
          {!recentCollapsed && (
            <div className="sidebar-recent__list" ref={recentListRef} style={recentListHeight ? { height: recentListHeight } : undefined}>
              {recentSessions.map((session) => {
                const isCurrent = session.id === currentSessionId
                const notice = sessionNotices[session.id]
                return (
                  <div
                    key={session.id}
                    className={`sidebar__item sidebar-recent__item ${isCurrent ? 'sidebar__item--active' : ''} ${menu?.kind === 'session' && menu.id === session.id ? 'sidebar__item--menu-open' : ''}`}
                    onClick={() => { if (!isCurrent) void handleSelect(session.id) }}
                    onMouseEnter={(event) => showSessionPreview(session, event.currentTarget)}
                    onMouseLeave={hideSessionPreview}
                    onFocus={(event) => showSessionPreview(session, event.currentTarget)}
                    onBlur={hideSessionPreview}
                  >
                    <span className="sidebar__item-status">
                      {pendingInputs[session.id]
                        ? <span className="sidebar__input-dot" title={`${pendingInputs[session.id]} 项信息等待填写`} aria-label={`${pendingInputs[session.id]} 项信息等待填写`} />
                        : session.running
                          ? <LoaderCircle className="sidebar__running" size={13} aria-label="正在运行" />
                          : notice
                            ? <span className={`sidebar__notice sidebar__notice--${notice}`} title={{ completed: '已完成，未查看', stopped: '已停止，未查看', error: '运行出错，未查看' }[notice]} />
                            : null}
                    </span>
                    <div className="sidebar__item-info">
                      <div className="sidebar__item-title">{session.title}</div>
                    </div>
                    {/* 与项目内会话行同一套：时间与悬停才出现的“更多”共用一个槽位。 */}
                    <span className="sidebar__item-meta">
                      <span className="sidebar__item-time">{formatCompactTime(lastTalkAt(session))}</span>
                      <span className="sidebar__item-actions">
                        <button className="sidebar-action" onClick={(event) => openMenu(event, 'session', session.id)} title="更多会话操作" aria-label={`${session.title} 的更多操作`} aria-haspopup="menu" aria-expanded={menu?.kind === 'session' && menu.id === session.id}><MoreHorizontal size={16} /></button>
                      </span>
                    </span>
                  </div>
                )
              })}
            </div>
          )}
          {/* 拉这根线调整“最近”区高度：向上收、向下展，到底就刚好露出全部条目。 */}
          <div
            className="sidebar-recent__resize"
            role="separator"
            aria-orientation="horizontal"
            aria-label="拖动调整最近对话区高度"
            title="拖动调整高度"
            onPointerDown={startRecentResize}
          />
        </div>
      )}

      <div className="sidebar__projects">
        {/* 项目区头：一行 26px，点一下收起整片项目。放在滚动容器外，滚动时不动。 */}
        <div className="sidebar__section-row">
          <button className="sidebar-section-header" onClick={() => setProjectsCollapsed(!projectsCollapsed)} aria-expanded={!projectsCollapsed}>
            <ChevronRight className={`sidebar-project__chevron ${projectsCollapsed ? '' : 'sidebar-project__chevron--open'}`} size={13} />
            <span>项目</span>
          </button>
          <button className="sidebar__search-btn" onClick={openSearch} title="搜索会话（Ctrl+K）" aria-label="搜索会话">
            <Search size={14} strokeWidth={1.9} />
          </button>
        </div>
        <div className="sidebar__list" ref={projectsListRef} onDragOver={(event) => {
          if (draggedProjectId || draggedSessionId) { event.preventDefault(); event.dataTransfer.dropEffect = 'move' }
        }}>
          {!projectsCollapsed && visibleProjects.map((project) => {
            const projectSessions = sessionsByProject.get(project.hash_id) || []
            // Temporarily fold session rows while sorting projects; restoring
            // the original expanded set on drop keeps long-distance moves short.
            const isExpanded = !draggedProjectId && expanded.has(project.hash_id)
            // 等填写的会话仍然占着一次运行，但对用户来说已经是“撚到你了”，不再算进转圈数。
            const runningCount = projectSessions.filter((session) => session.running && !pendingInputs[session.id]).length
            const pendingCount = projectSessions.reduce((sum, session) => sum + (pendingInputs[session.id] || 0), 0)
            return (
              <section
                className={`sidebar-project ${draggedProjectId === project.hash_id ? 'sidebar-project--dragging' : ''} ${dropTarget?.id === project.hash_id ? `sidebar-project--drop-${dropTarget.position}` : ''} ${sessionDropTarget === project.hash_id ? 'sidebar-project--session-drop' : ''}`}
                key={project.hash_id}
                data-project-id={project.hash_id}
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
                  {/* 文件夹图标放进与会话行状态图标同宽同位置的槽里，项目名和会话标题对齐。 */}
                  <span className="sidebar-project__icon"><Folder size={15} /></span>
                  <span className="sidebar-project__name">{project.name}</span>
                  {runningCount > 0 && (
                    <span className="sidebar-project__count" title={`正在运行 ${runningCount} 个会话`}>
                      <LoaderCircle size={11} />
                      <span>{runningCount}</span>
                    </span>
                  )}
                  {pendingCount > 0 && (
                    <span className="sidebar__input-count" title={`${pendingCount} 项信息等待填写`}>{pendingCount}</span>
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
                        onClick={() => void handleSelect(session.id)}
                        onMouseEnter={(event) => showSessionPreview(session, event.currentTarget)}
                        onMouseLeave={hideSessionPreview}
                        onFocus={(event) => showSessionPreview(session, event.currentTarget)}
                        onBlur={hideSessionPreview}
                        draggable={!session.running}
                        onDragStart={(event) => handleSessionDragStart(event, session.id)}
                        onDragEnd={handleSessionDragEnd}
                      >
                        {/* 状态槽固定宽度：与最近区同一套行布局，标题始终从同一处开始。 */}
                        <span className="sidebar__item-status">
                          {pendingInputs[session.id]
                            ? <span className="sidebar__input-dot" title={`${pendingInputs[session.id]} 项信息等待填写`} aria-label={`${pendingInputs[session.id]} 项信息等待填写`} />
                            : session.running
                              ? <LoaderCircle className="sidebar__running" size={13} aria-label="正在运行" />
                              : sessionNotices[session.id]
                                ? <span
                                    className={`sidebar__notice sidebar__notice--${sessionNotices[session.id]}`}
                                    title={{ completed: '已完成，未查看', stopped: '已停止，未查看', error: '运行出错，未查看' }[sessionNotices[session.id]]}
                                    aria-label={{ completed: '已完成，未查看', stopped: '已停止，未查看', error: '运行出错，未查看' }[sessionNotices[session.id]]}
                                  />
                                : null}
                        </span>
                        <div className="sidebar__item-info">
                          <div className="sidebar__item-title">{session.title}</div>
                        </div>
                        {/* 时间与悬停才出现的“更多”占同一个槽位：不占用行高，也不会撑动标题。 */}
                        <span className="sidebar__item-meta">
                          <span className="sidebar__item-time">{formatCompactTime(lastTalkAt(session))}</span>
                          <span className="sidebar__item-actions">
                            <button className="sidebar-action" onClick={(event) => openMenu(event, 'session', session.id)} title="更多会话操作" aria-label={`${session.title} 的更多操作`} aria-haspopup="menu" aria-expanded={menu?.kind === 'session' && menu.id === session.id}><MoreHorizontal size={16} /></button>
                          </span>
                        </span>
                      </div>
                    ))}
                    {projectSessions.length === 0 && <div className="sidebar-project__empty">暂无会话</div>}
                  </div>
                )}
              </section>
            )
          })}
          {!projectsCollapsed && visibleProjects.length === 0 && <div className="sidebar__empty">请在项目设置中启用项目</div>}
        </div>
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
          .filter(item => item.closest('[role="menu"]') === event.currentTarget)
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
          <div className="sidebar-menu__submenu-group" onMouseEnter={() => { if (moveTriggerRef.current) openMoveMenu(moveTriggerRef.current) }} onMouseLeave={() => setMoveMenu(null)}>
            <button ref={moveTriggerRef} className="sidebar-menu__submenu-trigger" role="menuitem" aria-haspopup="menu" aria-expanded={Boolean(moveMenu)} disabled={menuSession.running || Boolean(movingTo)} title={menuSession.running ? '会话运行结束后可移动' : '选择目标项目'} onClick={(event) => openMoveMenu(event.currentTarget)} onKeyDown={(event) => {
              if (event.key !== 'ArrowRight') return
              event.preventDefault()
              openMoveMenu(event.currentTarget)
              requestAnimationFrame(() => moveSubmenuRef.current?.querySelector<HTMLButtonElement>('button:not(:disabled)')?.focus())
            }}><FolderInput size={15} /><span>移动到</span><ChevronRight size={14} /></button>
            {moveMenu && <div ref={moveSubmenuRef} className="sidebar-menu sidebar-menu--submenu" style={moveMenu} role="menu" aria-label="移动到项目" onKeyDown={(event) => {
              event.stopPropagation()
              if (event.key === 'ArrowLeft' || event.key === 'Escape') {
                event.preventDefault()
                setMoveMenu(null)
                moveTriggerRef.current?.focus()
              } else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
                event.preventDefault()
                const items = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>('button:not(:disabled)'))
                const index = items.indexOf(document.activeElement as HTMLButtonElement)
                items[(index + (event.key === 'ArrowDown' ? 1 : items.length - 1)) % items.length]?.focus()
              }
            }}>
              {visibleProjects.map((project) => <button type="button" role="menuitem" key={project.hash_id} disabled={Boolean(movingTo) || menuSession.running || menuSession.project_id === project.hash_id} title={project.path || project.name} onClick={() => {
                if (movingTo) return
                const sessionId = menuSession.id
                setMovingTo(project.hash_id)
                void moveSessionToProject(sessionId, project.hash_id).then((moved) => {
                  if (moved) setMenu(current => current?.kind === 'session' && current.id === sessionId ? null : current)
                }).finally(() => setMovingTo(null))
              }}>
                <Folder size={15} /><span>{project.name}</span>
                {menuSession.project_id === project.hash_id ? <small>当前项目</small> : movingTo === project.hash_id ? <LoaderCircle size={13} /> : null}
              </button>)}
              {!visibleProjects.length && <span className="sidebar-menu__empty">暂无可移动的项目</span>}
            </div>}
          </div>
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
        <div className="sidebar-preview__heading">
          <span className="sidebar-preview__title">{hoveredSession.session.title}</span>
          {/* 所属项目：标题右侧的小标签，带文件夹图标，一眼看出是哪个项目。 */}
          {projectNames.get(hoveredSession.session.project_id) && (
            <span className="sidebar-preview__project">
              <Folder size={11} />
              <span className="sidebar-preview__project-name">{projectNames.get(hoveredSession.session.project_id)}</span>
            </span>
          )}
        </div>
        {hoveredSession.session.preview && <div className="sidebar-preview__content">{hoveredSession.session.preview}</div>}
        <div className="sidebar-preview__time">最后对话 {formatFullTime(lastTalkAt(hoveredSession.session))} · {formatRelativeTime(lastTalkAt(hoveredSession.session))}</div>
      </div>, document.body,
    )}
    {previewProject && hoveredProject && !menu && createPortal(
      <div className="sidebar-project-preview" style={{ left: hoveredProject.left, top: hoveredProject.top }} role="tooltip" onMouseEnter={() => { if (projectPreviewTimer.current !== null) window.clearTimeout(projectPreviewTimer.current) }} onMouseLeave={() => setHoveredProject(null)}>
        <div className="sidebar-project-preview__heading"><Folder size={16} /><strong>{previewProject.name}</strong></div>
        <div className="sidebar-project-preview__count">{(sessionsByProject.get(previewProject.hash_id) || []).length} 个会话</div>
        <div className="sidebar-project-preview__directories">
          {previewProject.path ? <div className="sidebar-project-preview__directory"><span>主目录</span><div>{previewProject.path}</div></div> : <div className="sidebar-project-preview__empty">未设置固定目录</div>}
          {(previewProject.auxiliary_paths || []).map((path, index) => <div className="sidebar-project-preview__directory" key={`${index}-${path}`}><span>辅助目录 {index + 1}</span><div>{path}</div></div>)}
        </div>
      </div>, document.body,
    )}
  </>
}

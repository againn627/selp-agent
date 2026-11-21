import { useEffect, useRef, useState } from 'react'
import type { Project, Session } from '../types'
import { Icon } from '../icons'
import { ActionSheet, type ActionItem } from '../components/Sheet'

export type SessionOutcome = 'completed' | 'error' | 'stopped' | 'input'

interface Props {
  /** 连接的是测试版（开发模式）时，标题旁显示「开发版」徽章。 */
  isDev: boolean
  projects: Project[]
  sessions: Session[]
  /** 未查看的任务结果：sessionId -> outcome。 */
  notices: Record<string, SessionOutcome>
  loading: boolean
  error: string
  refreshing: boolean
  onRefresh: () => void
  onOpen: (session: Session) => void
  onNewSession: () => void
  onSearch: () => void
  onArchived: () => void
  onNewProject: () => void
  onLogout: () => void
  onSessionAction: (session: Session, action: SessionAction) => void
  onProjectAction: (project: Project, action: ProjectAction) => void
}

export type SessionAction = 'rename' | 'move' | 'archive' | 'delete'
export type ProjectAction = 'new-session' | 'rename' | 'hide' | 'show' | 'delete'

/** 下拉刷新：指示器最多跟手到这个高度（带阻尼，手指走 2px 走 1px）。 */
const PULL_MAX = 96
/** 松手时下拉高度超过这个值才真正刷新，否则回弹。 */
const PULL_RELEASE = 56
/** 「最近」最多显示条数，与桌面端 RECENT_LIMIT 一致。 */
const RECENT_LIMIT = 10

function formatTime(timestamp?: number): string {
  if (!timestamp) return ''
  const date = new Date(timestamp * 1000)
  const now = new Date()
  const pad = (n: number) => String(n).padStart(2, '0')
  if (date.toDateString() === now.toDateString()) return `${pad(date.getHours())}:${pad(date.getMinutes())}`
  const yesterday = new Date(now.getTime() - 86400000)
  if (date.toDateString() === yesterday.toDateString()) return '昨天'
  if (date.getFullYear() === now.getFullYear()) return `${pad(date.getMonth() + 1)}/${pad(date.getDate())}`
  return `${date.getFullYear()}/${pad(date.getMonth() + 1)}/${pad(date.getDate())}`
}

/**
 * 会话首页：标题 + 搜索 + 更多；列表按项目分组，下拉刷新。
 * 模型选择不在首页——它属于对话输入区，放任务页里。
 */
export default function SessionsScreen({
  isDev, projects, sessions, notices, loading, error, refreshing,
  onRefresh, onOpen, onNewSession, onSearch, onArchived, onNewProject, onLogout,
  onSessionAction, onProjectAction,
}: Props) {
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set())
  // 「最近」整块可折叠，跟桌面端侧栏一致；折叠状态只需当前页记住，和项目分组一样用局部 state。
  const [recentCollapsed, setRecentCollapsed] = useState(false)
  const [menuSession, setMenuSession] = useState<Session | null>(null)
  const [menuProject, setMenuProject] = useState<Project | null>(null)
  const [headerMenu, setHeaderMenu] = useState(false)
  const [pull, setPull] = useState(0)

  const scrollRef = useRef<HTMLDivElement>(null)
  /** 手势起点：null 表示当前没在下拉。 */
  const dragRef = useRef<{ startY: number; active: boolean } | null>(null)

  const visibleProjects = projects.filter((p) => p.enabled !== false)
  const hiddenProjects = projects.filter((p) => p.enabled === false)
  const byProject = new Map<string, Session[]>()
  for (const session of sessions) {
    const list = byProject.get(session.project_id)
    if (list) list.push(session)
    else byProject.set(session.project_id, [session])
  }

  // 「最近」：与桌面端一致——只算可见项目下的会话，按最后一次对话时间倒序，最多 10 条。
  // 显示口径与下面项目列表完全相同（同一套行渲染），只是这里跨项目按时间重排并限量。
  const visibleProjectIds = new Set(visibleProjects.map((p) => p.id))
  const recentSessions = sessions
    .filter((s) => visibleProjectIds.has(s.project_id))
    .slice()
    .sort((a, b) => (b.last_message_at || b.created_at || 0) - (a.last_message_at || a.created_at || 0))
    .slice(0, RECENT_LIMIT)

  /** 会话行：最近区与项目列表共用，保证显示逻辑一模一样。 */
  const renderSessionRow = (session: Session) => (
    <li key={session.id} className="session-row">
      <button className="session-row__main" onClick={() => onOpen(session)}>
        <span className="session-row__dot">
          {notices[session.id]
            ? <span className={`notice-dot notice-dot--${notices[session.id]}`} title={{ error: '运行出错，未查看', stopped: '已停止，未查看', input: '有信息待填写', completed: '已完成，未查看' }[notices[session.id]]} />
            : session.running && <Icon name="loader" size={13} className="running-spin" label="运行中" />}
        </span>
        <span className="row-title">{session.title || '新会话'}</span>
        <span className="row-meta">{formatTime(session.last_message_at || session.created_at)}</span>
      </button>
      <button
        className="session-row__more"
        onClick={() => { setMenuProject(null); setMenuSession(session) }}
        aria-label={`${session.title || '新会话'} 的操作`}
      >
        <Icon name="more" size={18} />
      </button>
    </li>
  )

  // 刷新完成后收起下拉指示器。
  useEffect(() => { if (!refreshing) setPull(0) }, [refreshing])

  const headerItems: ActionItem[] = [
    { key: 'archived', label: '已归档会话', icon: 'archive' },
    { key: 'logout', label: '退出登录', icon: 'logout', danger: true },
  ]

  const sessionMenu: ActionItem[] = menuSession
    ? [
        { key: 'rename', label: '重命名', icon: 'chat' },
        { key: 'move', label: '移动到其他项目', icon: 'folder' },
        {
          key: 'archive', label: '归档会话', icon: 'archive',
          disabled: Boolean(menuSession.running),
          hint: menuSession.running ? '运行中' : undefined,
        },
        { key: 'delete', label: '删除会话', icon: 'trash', danger: true },
      ]
    : []

  const projectMenu: ActionItem[] = (() => {
    if (!menuProject) return []
    const items: ActionItem[] = [
      { key: 'new-session', label: '在此项目新建会话', icon: 'plus' },
      menuProject.enabled === false
        ? { key: 'show', label: '显示项目', icon: 'eye' }
        : { key: 'hide', label: '隐藏项目', icon: 'eye-off' },
    ]
    // 默认工作区没有目录，重命名会因缺少目录被后端拒绝，直接不给入口。
    if (menuProject.path || menuProject.root_path) {
      items.push({ key: 'rename', label: '重命名项目', icon: 'folder' })
    }
    if (menuProject.id !== 'default') {
      items.push({ key: 'delete', label: '删除项目', icon: 'trash', danger: true })
    }
    return items
  })()

  const toggleProject = (projectId: string) => setCollapsed((prev) => {
    const next = new Set(prev)
    if (next.has(projectId)) next.delete(projectId)
    else next.add(projectId)
    return next
  })

  /* ── 下拉刷新：只在列表已经滚到顶部时接管手势 ── */

  const onTouchStart = (e: React.TouchEvent) => {
    const el = scrollRef.current
    if (!el || el.scrollTop > 0 || refreshing) { dragRef.current = null; return }
    dragRef.current = { startY: e.touches[0].clientY, active: true }
  }

  const onTouchMove = (e: React.TouchEvent) => {
    const drag = dragRef.current
    if (!drag?.active) return
    const delta = e.touches[0].clientY - drag.startY
    const el = scrollRef.current
    if (delta <= 0 || (el && el.scrollTop > 0)) {
      dragRef.current = null
      setPull(0)
      return
    }
    // 阻尼：手指走 2px，指示器走 1px，避免拉过头后回弹太硬。
    setPull(Math.min(delta * 0.5, PULL_MAX))
  }

  const onTouchEnd = () => {
    const drag = dragRef.current
    dragRef.current = null
    if (!drag?.active) return
    if (pull >= PULL_RELEASE) onRefresh()
    else setPull(0)
  }

  const pulling = pull > 0

  return (
    <div className="screen sessions-screen">
      <header className="topbar">
        <h1>会话</h1>
        {isDev && <span className="dev-badge">开发版</span>}
        <button className="topbar-icon-btn" onClick={onSearch} aria-label="搜索会话">
          <Icon name="search" size={21} />
        </button>
        <button className="topbar-icon-btn" onClick={() => setHeaderMenu(true)} aria-label="更多操作">
          <Icon name="more" size={21} />
        </button>
      </header>

      {error && <p className="form-error" role="alert">{error}</p>}

      <div
        className="sessions-scroll"
        ref={scrollRef}
        onTouchStart={onTouchStart}
        onTouchMove={onTouchMove}
        onTouchEnd={onTouchEnd}
        onTouchCancel={onTouchEnd}
      >
        <div
          className="pull-indicator"
          style={{ height: pulling || refreshing ? `${Math.max(pull, refreshing ? 44 : 0)}px` : 0 }}
          aria-hidden={!pulling && !refreshing}
        >
          <span className={`pull-indicator__spinner ${refreshing ? 'pull-indicator__spinner--spinning' : ''}`}>
            <Icon name="refresh" size={16} />
          </span>
          <span className="pull-indicator__text">
            {refreshing ? '正在刷新…' : pull >= PULL_RELEASE ? '松开刷新' : '下拉刷新'}
          </span>
        </div>

        {/* 最近：与桌面端一致，跨项目按最后一次对话时间倒序取前 10 条；超过 1 条才显示；点标题可折叠。 */}
        {recentSessions.length > 1 && (
          <div className="recent-block">
            <button
              className="section-head section-head--toggle"
              onClick={() => setRecentCollapsed((value) => !value)}
              aria-expanded={!recentCollapsed}
            >
              <Icon
                name="chevron-down"
                size={15}
                className={`section-head__chevron ${recentCollapsed ? 'section-head__chevron--collapsed' : ''}`}
              />
              <span className="section-head__title">最近</span>
              <span className="section-head__count">{recentSessions.length}</span>
            </button>
            {!recentCollapsed && (
              <ul className="session-list recent-block__list">
                {recentSessions.map(renderSessionRow)}
              </ul>
            )}
          </div>
        )}

        <div className="section-head">
          <span className="section-head__title">项目</span>
          <button className="section-head__action" onClick={onNewProject}>
            <Icon name="plus" size={15} />
            新建项目
          </button>
        </div>

        {loading && sessions.length === 0 && <p className="empty-hint">加载中…</p>}

        {!loading && visibleProjects.length === 0 && (
          <div className="empty-state">
            <p className="empty-state__title">还没有项目</p>
            <p className="empty-state__text">项目对应电脑上的一个目录，新建后就能在里面开始对话。</p>
          </div>
        )}

        {visibleProjects.map((project) => {
          const list = byProject.get(project.id) ?? []
          const open = !collapsed.has(project.id)
          const running = list.some((s) => s.running)
          return (
            <section key={project.id} className="project-group">
              <div className="project-group__row">
                <button
                  className="project-group__head"
                  onClick={() => toggleProject(project.id)}
                  aria-expanded={open}
                >
                  <Icon
                    name="chevron-down"
                    size={15}
                    className={`project-group__chevron ${open ? '' : 'project-group__chevron--collapsed'}`}
                  />
                  <Icon name="folder" size={16} className="project-group__folder" />
                  <span className="project-group__name">{project.name}</span>
                  {running && <Icon name="loader" size={14} className="running-spin" label="有任务运行中" />}
                  <span className="project-group__count">{list.length}</span>
                </button>
                <button
                  className="project-group__more"
                  onClick={() => { setMenuSession(null); setMenuProject(project) }}
                  aria-label={`${project.name} 的操作`}
                >
                  <Icon name="more" size={18} />
                </button>
              </div>

              {open && (
                <ul className="session-list">
                  {list.map(renderSessionRow)}
                  {list.length === 0 && <li className="project-group__empty">暂无会话</li>}
                </ul>
              )}
            </section>
          )
        })}

        {hiddenProjects.length > 0 && (
          <>
            <div className="section-head section-head--sub">
              <span className="section-head__title">已隐藏</span>
              <span className="section-head__count">{hiddenProjects.length}</span>
            </div>
            <div className="hidden-projects">
              {hiddenProjects.map((project) => (
                <div key={project.id} className="hidden-row">
                  <Icon name="eye-off" size={16} className="hidden-row__icon" />
                  <span className="hidden-row__name">{project.name}</span>
                  <button
                    className="hidden-row__action"
                    onClick={() => onProjectAction(project, 'show')}
                  >显示</button>
                </div>
              ))}
            </div>
          </>
        )}
      </div>

      {/* 新会话：右下角悬浮按钮，拇指能直接够到，不占列表空间。 */}
      <button className="fab" onClick={onNewSession} aria-label="新会话">
        <Icon name="plus" size={26} />
      </button>

      <ActionSheet
        open={headerMenu}
        title="会话"
        items={headerItems}
        onClose={() => setHeaderMenu(false)}
        onPick={(key: string) => {
          setHeaderMenu(false)
          if (key === 'archived') onArchived()
          else if (key === 'logout') onLogout()
        }}
      />

      <ActionSheet
        open={Boolean(menuSession)}
        title={menuSession?.title || '会话'}
        items={sessionMenu}
        onClose={() => setMenuSession(null)}
        onPick={(key: string) => {
          const session = menuSession
          setMenuSession(null)
          if (session) onSessionAction(session, key as SessionAction)
        }}
      />

      <ActionSheet
        open={Boolean(menuProject)}
        title={menuProject?.name}
        items={projectMenu}
        onClose={() => setMenuProject(null)}
        onPick={(key: string) => {
          const project = menuProject
          setMenuProject(null)
          if (project) onProjectAction(project, key as ProjectAction)
        }}
      />
    </div>
  )
}

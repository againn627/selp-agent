import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import * as api from './api'
import type { GlobalEvent } from './api'
import type { ActiveModel, DraftProject, Project, Provider, SearchSession, Session } from './types'
import { useTask } from './useTask'
import { useGlobalEvents } from './useGlobalEvents'
import LoginScreen from './screens/LoginScreen'
import SessionsScreen, { type ProjectAction, type SessionAction } from './screens/SessionsScreen'
import TaskScreen from './screens/TaskScreen'
import SearchScreen from './screens/SearchScreen'
import ArchivedScreen from './screens/ArchivedScreen'
import { ConfirmSheet, PromptSheet, Sheet } from './components/Sheet'
import Toast from './components/Toast'
import { DirectoryPicker } from './components/DirectoryPicker'
import { Icon } from './icons'
import { notifyTask, notifyInputRequired, requestNotificationPermission, isPageVisible } from './notifier'
import './app.css'

type Route =
  | { name: 'sessions' }
  | { name: 'task'; sessionId: string }
  | { name: 'draft' }
  | { name: 'search' }
  | { name: 'archived' }

/** 草稿：项目和会话都要等第一条消息才落库。 */
interface DraftState {
  projectId: string | null
  newProject: DraftProject | null
}

export default function App() {
  const [ready, setReady] = useState(false)
  const [authed, setAuthed] = useState(false)
  const [route, setRoute] = useState<Route>({ name: 'sessions' })
  const [projects, setProjects] = useState<Project[]>([])
  const [sessions, setSessions] = useState<Session[]>([])
  const [providers, setProviders] = useState<Provider[]>([])
  const [defaultModel, setDefaultModel] = useState<ActiveModel | null>(null)
  const [sessionModels, setSessionModels] = useState<Record<string, ActiveModel | null>>({})
  const [modelSaving, setModelSaving] = useState(false)
  const modelVersions = useRef(new Map<string, number>())
  /** 语音模块总开关：关闭时隐藏语音输入与播报按钮。默认开，兼容老配置。 */
  const [speechEnabled, setSpeechEnabled] = useState(true)
  const [draft, setDraft] = useState<DraftState>({ projectId: null, newProject: null })
  const [bootError, setBootError] = useState('')
  const [listLoading, setListLoading] = useState(false)
  /** 连的是测试版（开发模式）时为 true，用于顶栏「开发版」标识。 */
  const [isDev, setIsDev] = useState(false)
  /** 下拉刷新手势的进行中标记（与首次加载的 loading 区分）。 */
  const [refreshing, setRefreshing] = useState(false)
  /** 未查看的任务结果标记：sessionId -> outcome，对齐桌面端的未读圆点。 */
  const [sessionNotices, setSessionNotices] = useState<Record<string, 'completed' | 'error' | 'stopped' | 'input'>>({})

  // 弹层状态
  const [renaming, setRenaming] = useState<Session | null>(null)
  const [moving, setMoving] = useState<Session | null>(null)
  const [archiving, setArchiving] = useState<Session | null>(null)
  const [deleting, setDeleting] = useState<Session | null>(null)
  const [projectDialog, setProjectDialog] = useState<{ mode: 'create' | 'rename'; project?: Project } | null>(null)
  const [hidingProject, setHidingProject] = useState<Project | null>(null)
  const [deletingProject, setDeletingProject] = useState<Project | null>(null)

  const activeSession = route.name === 'task'
    ? sessions.find((s) => s.id === route.sessionId) ?? null
    : null

  const modelSessionId = route.name === 'task' ? route.sessionId : null
  const activeModel = modelSessionId ? sessionModels[modelSessionId] ?? null : defaultModel
  const refreshSessionModel = useCallback(async (id: string) => {
    const version = (modelVersions.current.get(id) || 0) + 1
    modelVersions.current.set(id, version)
    const data = await api.getSessionModel(id)
    if (modelVersions.current.get(id) === version) setSessionModels(prev => ({ ...prev, [id]: data.model }))
  }, [])
  useEffect(() => {
    if (authed && modelSessionId) void refreshSessionModel(modelSessionId).catch(() => undefined)
  }, [authed, modelSessionId, refreshSessionModel])

  // 事件回调里要读最新的会话列表，避免闭包拿到旧值。
  const sessionsRef = useRef<Session[]>([])
  sessionsRef.current = sessions

  const refreshSessions = useCallback(async () => {
    const r = await api.listSessions()
    setSessions(r.sessions)
    return r.sessions
  }, [])

  const refreshProjects = useCallback(async () => {
    const r = await api.listProjects()
    setProjects(r.projects)
    return r.projects
  }, [])

  const refreshConfig = useCallback(async () => {
    const cfg = await api.getConfig()
    setSpeechEnabled(cfg.ui?.speech_enabled !== false)
  }, [])

  const refreshProviders = useCallback(async () => {
    const r = await api.listProviders()
    const list = await Promise.all(r.providers.map(async (provider) => {
      if (provider.type !== 'codebuddy') return provider
      const catalog = await api.listCodeBuddyModels(provider.id).catch(() => null)
      return { ...provider, models: catalog?.models || [] }
    }))
    setProviders(list)
    setDefaultModel(r.active)
  }, [])

  /** 草稿会话发第一条消息时才真正建项目。 */
  const resolveDraftProject = useCallback(async (): Promise<string> => {
    if (draft.newProject) {
      const saved = await api.saveProject({
        name: draft.newProject.name,
        path: draft.newProject.path,
        auxiliary_paths: draft.newProject.auxiliary_paths ?? [],
      })
      await refreshProjects()
      return saved.hash_id
    }
    return draft.projectId || projects.find((p) => p.enabled !== false)?.id || 'default'
  }, [draft, projects, refreshProjects])

  const task = useTask({
    model: activeModel,
    modelSaving,
    // 草稿态不给 sessionId：真实的会话 id 由 useTask 内部创建后通过 resolvedId 暴露。
    sessionId: route.name === 'task' ? route.sessionId : null,
    // 会话在跑（可能是在电脑端发起的）：打开就自动接上实时过程。
    running: Boolean(activeSession?.running),
    resolveProjectId: resolveDraftProject,
    initialTitle: activeSession?.title ?? '',
    onTitleGenerated: useCallback((sid: string, title: string) => {
      setSessions((prev) => prev.map((s) => s.id === sid ? { ...s, title } : s))
    }, []),
    onSessionCreated: useCallback((created: Session) => {
      setSessions((prev) => prev.some((s) => s.id === created.id) ? prev : [created, ...prev])
      // 会话落库后切到真实会话路由，但输入/流状态留在同一个 useTask 实例上。
      setRoute({ name: 'task', sessionId: created.id })
      setDraft({ projectId: null, newProject: null })
      void refreshSessions().catch(() => undefined)
    }, [refreshSessions]),
  })

  // 启动：探测运行模式（免鉴权），有令牌则校验，否则进登录页
  useEffect(() => {
    let alive = true
    // /api/health 免鉴权，失败就当安装版处理，不阻塞启动。
    void api.getHealth()
      .then((info) => { if (alive) setIsDev(info.app_mode === 'development') })
      .catch(() => undefined)
    const init = async () => {
      // 扫码配对：URL 带 access_code 时用其自动登录，并记住访问码供日后续期。
      const urlCode = new URLSearchParams(window.location.search).get('access_code')?.trim().toUpperCase()
      if (urlCode) {
        try {
          await api.login(urlCode)
          // 清掉地址栏参数，避免刷新时重复登录。
          const clean = new URL(window.location.href)
          clean.searchParams.delete('access_code')
          window.history.replaceState({}, '', clean.pathname + clean.search + clean.hash)
          if (alive) setAuthed(true)
        } catch {
          if (alive) setAuthed(false)
        } finally {
          if (alive) setReady(true)
        }
        return
      }
      // 用记忆的访问码续期：配一次后长期可用（token 过期仍是“未登录”，此处补登）。
      const renew = async (): Promise<boolean> => {
        const saved = api.getAccessCode()
        if (!saved) return false
        try { await api.login(saved); return true } catch { return false }
      }
      if (!api.getToken()) {
        const ok = await renew()
        if (!alive) return
        setAuthed(ok)
        setReady(true)
        return
      }
      try {
        let { valid } = await api.verify()
        // 令牌失效但记得访问码：自动续期一次，无需重新输码。
        if (!valid) valid = await renew()
        if (!alive) return
        setAuthed(valid)
        if (!valid) api.clearAuth()
      } catch {
        if (alive) setAuthed(false)
      } finally {
        if (alive) setReady(true)
      }
    }
    void init()
    return () => { alive = false }
  }, [])

  const onLoggedIn = useCallback(() => {
    setAuthed(true)
    setBootError('')
    // 登录是明确的用户手势，借这个时机申请系统通知权限。
    void requestNotificationPermission()
  }, [])

  // 已登录：拉项目、会话、模型
  useEffect(() => {
    if (!authed) return
    void refreshProjects().catch((e) => setBootError(e instanceof Error ? e.message : String(e)))
    void refreshProviders().catch(() => undefined)
    void refreshConfig().catch(() => undefined)
    setListLoading(true)
    void refreshSessions()
      .catch((e) => setBootError(e instanceof Error ? e.message : String(e)))
      .finally(() => setListLoading(false))
  }, [authed, refreshSessions, refreshProjects, refreshProviders, refreshConfig])

  /** 任务结果到达：发通知 + 记未读。标题从会话列表查，查不到回退默认文案。 */
  const handleRunOutcome = useCallback((event: GlobalEvent, outcome: 'completed' | 'error' | 'cancelled') => {
    const sessionId = typeof event.session_id === 'string' ? event.session_id : ''
    const runId = typeof event.run_id === 'string' ? event.run_id : undefined
    const title = sessionsRef.current.find((item) => item.id === sessionId)?.title || '会话任务'
    const viewing = route.name === 'task' && route.sessionId === sessionId && isPageVisible()

    const config = {
      completed: { tone: 'success' as const, label: '任务已完成', body: title },
      error: { tone: 'error' as const, label: '任务失败', body: String(event.error || title) },
      cancelled: { tone: 'warning' as const, label: '任务已取消', body: title },
    }[outcome]

    const sent = notifyTask({
      runId,
      tone: config.tone,
      title: `Selp Agent · ${config.label}`,
      body: config.body,
      sessionId,
    })
    // 没在看该会话才记未读；正看着就既不记未读也不重复提醒。
    if (sent && sessionId && !viewing) {
      const key = outcome === 'cancelled' ? 'stopped' : outcome
      setSessionNotices((prev) => ({ ...prev, [sessionId]: key }))
    }
  }, [route])

  // 全局状态同步：任意端的变更都让本端重拉对应数据，保证两端一致。
  const handleGlobalEvent = useCallback((event: GlobalEvent) => {
    const type = event.type
    if (type === 'session.model.changed' && event.session_id) {
      void refreshSessionModel(event.session_id).catch(() => undefined)
    }
    if (type === 'resync' && route.name === 'task') {
      void refreshSessionModel(route.sessionId).catch(() => undefined)
    }
    if (type === 'resync' || type === 'config.changed') {
      void refreshProjects().catch(() => undefined)
      void refreshSessions().catch(() => undefined)
      void refreshProviders().catch(() => undefined)
      if (type === 'config.changed') void refreshConfig().catch(() => undefined)
      return
    }
    if (type.startsWith('project.')) {
      void refreshProjects().catch(() => undefined)
      if (type === 'project.deleted') void refreshSessions().catch(() => undefined)
      return
    }
    // 任务结束：弹通知（成功/失败/取消），与桌面端对齐；失败也弹。
    if (type === 'run.finished' || type === 'run.error' || type === 'run.cancelled') {
      handleRunOutcome(event, type === 'run.finished' ? 'completed' : type === 'run.error' ? 'error' : 'cancelled')
    }
    if (type.startsWith('session.') || type.startsWith('run.') || type.startsWith('message.')) {
      void refreshSessions().catch(() => undefined)
    }
    // 当前会话内容变了（他端落库消息/补充、任务起止）：用 DB 快照收敛时间线，
    // 与桌面端 App.tsx 的 relevant 分支对齐。message.created 现在也覆盖补充落库。
    // 本机正在推流时 useTask.loadHistory 会早退，不会冲掉逐帧渲染的临时气泡。
    // 会话隔离：只有「路由当前会话」与「useTask 内部会话」一致时才处理，
    // 且事件的 session_id 必须等于它。新建会话时 resolvedId 会先于路由更新，
    // 若只用 route.sessionId 过滤，旧会话的事件可能让新会话误接管旧流、串入消息。
    const currentSid = route.name === 'task' ? route.sessionId : null
    const activeSid = currentSid && currentSid === task.resolvedId ? currentSid : null
    if (activeSid && event.session_id === activeSid && (
      type === 'message.created' || type === 'run.started'
      || type === 'run.finished' || type === 'run.cancelled' || type === 'run.error'
      || type === 'message.rewound' || type === 'message.supplemented'
      || type === 'interaction.responded'
    )) {
      // message.rewound 是他端作废历史：refreshTimeline 拉全量快照重建，不残留旧气泡。
      void task.refreshTimeline()
    }
    // run 终态单独刷新：不受本机推流的早退限制，确保两端状态一致（哪怕本机 SSE 仍在收尾）。
    if (activeSid && event.session_id === activeSid && (
      type === 'run.started' || type === 'run.finished' || type === 'run.cancelled' || type === 'run.error'
    )) {
      task.refreshRuns(activeSid)
    }
    // 桌面端在当前会话发起/结束任务：跟进该 run 的实时过程。
    if (activeSid && event.session_id === activeSid && type.startsWith('run.')) {
      void task.syncExternalRun(typeof event.run_id === 'string' ? event.run_id : undefined)
    }
    // 他端填写了用户输入请求：即时清掉本端该会话的“待填写”标记（轮询仍作兜底）。
    if (type === 'interaction.responded') {
      window.dispatchEvent(new Event('selp-interactions'))
    }
  }, [refreshSessions, refreshProjects, refreshProviders, refreshConfig, refreshSessionModel, route, task, handleRunOutcome])

  useGlobalEvents(authed, handleGlobalEvent)

  // 待填写请求：每 3 秒轮询兜底，新请求发通知并在会话列表记黄色未读。
  // 他端填写会由 interaction.responded 事件即时清标记；seen 在 notifier 内部按 request_id 去重。
  useEffect(() => {
    if (!authed) return
    let alive = true
    const poll = () => {
      void api.pendingInteractions().then(({ requests }) => {
        if (!alive || !requests.length) return
        for (const request of requests) {
          const sessionTitle = sessionsRef.current.find((item) => item.id === request.session_id)?.title || ''
          const viewing = route.name === 'task' && route.sessionId === request.session_id && isPageVisible()
          if (!notifyInputRequired({ requestId: request.id, sessionId: request.session_id, title: request.title, sessionTitle })) continue
          if (!viewing) setSessionNotices((prev) => prev[request.session_id] ? prev : { ...prev, [request.session_id]: 'input' })
        }
      }).catch(() => undefined)
    }
    poll()
    const timer = setInterval(poll, 3000)
    return () => { alive = false; clearInterval(timer) }
  }, [authed, route])

  // 交互表单提交/取消后，清掉对应会话的黄色“待填写”未读标记。
  useEffect(() => {
    const clearInputNotice = () => setSessionNotices((prev) => {
      const next = Object.fromEntries(Object.entries(prev).filter(([, outcome]) => outcome !== 'input'))
      return Object.keys(next).length === Object.keys(prev).length ? prev : next
    })
    window.addEventListener('selp-interactions', clearInputNotice)
    return () => window.removeEventListener('selp-interactions', clearInputNotice)
  }, [])

  // 系统通知点击后以 /?session=<id> 打开/切到该会话；只在登录后处理一次。
  useEffect(() => {
    if (!authed) return
    const sessionId = new URLSearchParams(window.location.search).get('session')
    if (!sessionId) return
    // 清掉地址栏参数，避免刷新时反复跳转。
    window.history.replaceState({}, '', window.location.pathname)
    const open = () => {
      if (sessionsRef.current.some((item) => item.id === sessionId)) openSession(sessionId)
      else void refreshSessions().then(() => openSession(sessionId)).catch(() => undefined)
    }
    if (sessionsRef.current.length) open()
    else setTimeout(open, 300)
    // 只在登录态切换时执行一次；openSession/refreshSessions 为稳定回调。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [authed])

  const logout = () => {
    api.clearAuth()
    setAuthed(false)
    setRoute({ name: 'sessions' })
    setDraft({ projectId: null, newProject: null })
  }

  const openSessions = useCallback(() => {
    setRoute({ name: 'sessions' })
    setDraft({ projectId: null, newProject: null })
    setListLoading(true)
    void refreshSessions().catch(() => undefined).finally(() => setListLoading(false))
  }, [refreshSessions])

  const startDraft = (projectId: string) => {
    setDraft({ projectId, newProject: null })
    setRoute({ name: 'draft' })
  }

  /** 首页「新会话」默认落到第一个可用项目，不弹选择器；项目可以在任务页顶部改。 */
  const newSessionDefault = () => {
    startDraft(projects.find((p) => p.enabled !== false)?.id ?? 'default')
  }

  /** 下拉刷新：项目、会话一起重拉，失败不弹窗，保持当前列表。 */
  const refreshAll = async () => {
    setRefreshing(true)
    setBootError('')
    try {
      await Promise.all([refreshProjects(), refreshSessions()])
    } catch (e) {
      setBootError(e instanceof Error ? e.message : String(e))
    } finally {
      setRefreshing(false)
    }
  }

  const openSession = (sessionId: string) => {
    setDraft({ projectId: null, newProject: null })
    setSessionNotices((prev) => {
      if (!prev[sessionId]) return prev
      const next = { ...prev }
      delete next[sessionId]
      return next
    })
    if (!sessionsRef.current.some((s) => s.id === sessionId)) {
      // 刚从归档恢复/搜索进来的会话可能还不在列表里，先拉一次再跳。
      void refreshSessions().then(() => setRoute({ name: 'task', sessionId })).catch(() => setRoute({ name: 'task', sessionId }))
      return
    }
    setRoute({ name: 'task', sessionId })
  }

  /** 搜索命中的可能是归档会话或隐藏项目里的会话：先恢复，再打开（与桌面端一致）。 */
  const openSearchHit = async (hit: SearchSession) => {
    try {
      if (hit.archived) {
        await api.setSessionArchived(hit.session_id, false)
        await refreshSessions()
      }
      if (hit.project_hidden && hit.project_id) {
        await api.setProjectEnabled(hit.project_id, true)
        await refreshProjects()
      }
    } catch (e) {
      setBootError(e instanceof Error ? e.message : String(e))
    }
    openSession(hit.session_id)
  }

  /* ── 会话操作 ── */

  const handleSessionAction = (session: Session, action: SessionAction) => {
    if (action === 'rename') setRenaming(session)
    else if (action === 'move') setMoving(session)
    else if (action === 'archive') setArchiving(session)
    else if (action === 'delete') setDeleting(session)
  }

  const submitRename = async (title: string) => {
    if (!renaming) return
    setRenaming(null)
    try {
      await api.renameSession(renaming.id, title)
      setSessions((prev) => prev.map((s) => s.id === renaming.id ? { ...s, title } : s))
    } catch (e) {
      setBootError(e instanceof Error ? e.message : String(e))
    }
  }

  const submitArchive = async () => {
    if (!archiving) return
    const target = archiving
    setArchiving(null)
    try {
      await api.setSessionArchived(target.id, true)
      setSessions((prev) => prev.filter((s) => s.id !== target.id))
      if (route.name === 'task' && route.sessionId === target.id) openSessions()
    } catch (e) {
      setBootError(e instanceof Error ? e.message : String(e))
    }
  }

  const submitDelete = async () => {
    if (!deleting) return
    const target = deleting
    setDeleting(null)
    try {
      await api.deleteSession(target.id)
      setSessions((prev) => prev.filter((s) => s.id !== target.id))
      if (route.name === 'task' && route.sessionId === target.id) openSessions()
    } catch (e) {
      setBootError(e instanceof Error ? e.message : String(e))
    }
  }

  const submitMove = async (projectId: string) => {
    if (!moving) return
    const target = moving
    setMoving(null)
    try {
      await api.moveSession(target.id, projectId)
      setSessions((prev) => prev.map((s) => s.id === target.id ? { ...s, project_id: projectId } : s))
    } catch (e) {
      setBootError(e instanceof Error ? e.message : String(e))
    }
  }

  /* ── 项目操作 ── */

  const handleProjectAction = (project: Project, action: ProjectAction) => {
    if (action === 'new-session') {
      setDraft({ projectId: project.id, newProject: null })
      setRoute({ name: 'draft' })
    } else if (action === 'rename') {
      setProjectDialog({ mode: 'rename', project })
    } else if (action === 'hide') {
      setHidingProject(project)
    } else if (action === 'show') {
      void api.setProjectEnabled(project.id, true)
        .then(() => refreshProjects())
        .catch((e) => setBootError(e instanceof Error ? e.message : String(e)))
    } else if (action === 'delete') {
      setDeletingProject(project)
    }
  }

  /** 新建/编辑项目：与桌面端一致，点保存即落库；新建后选中并进入草稿会话。 */
  const submitProjectDialog = async (name: string, path: string, auxiliaryPaths: string[]) => {
    const mode = projectDialog?.mode
    const project = projectDialog?.project
    setProjectDialog(null)
    try {
      const saved = await api.saveProject({
        hash_id: mode === 'rename' ? project?.id : undefined,
        name,
        path: path || project?.path || '',
        auxiliary_paths: auxiliaryPaths,
      })
      await refreshProjects()
      if (mode !== 'rename') {
        // 项目已落库，直接选中它进入草稿会话（列表里立刻能看到）。
        setDraft({ projectId: saved.hash_id, newProject: null })
        setRoute({ name: 'draft' })
      }
    } catch (e) {
      setBootError(e instanceof Error ? e.message : String(e))
    }
  }

  const submitHideProject = async () => {
    if (!hidingProject) return
    const target = hidingProject
    setHidingProject(null)
    try {
      await api.setProjectEnabled(target.id, false)
      await refreshProjects()
    } catch (e) {
      setBootError(e instanceof Error ? e.message : String(e))
    }
  }

  const submitDeleteProject = async () => {
    if (!deletingProject) return
    const target = deletingProject
    setDeletingProject(null)
    try {
      await api.deleteProject(target.id)
      await Promise.all([refreshProjects(), refreshSessions()])
    } catch (e) {
      setBootError(e instanceof Error ? e.message : String(e))
    }
  }

  const switchToModel = (providerId: string, modelId: string, effort = activeModel?.reasoning_effort ?? 'high') => {
    if (modelSaving) return
    const model = { provider_id: providerId, model_id: modelId, reasoning_effort: effort }
    const sid = modelSessionId
    setModelSaving(true)
    const version = sid ? (modelVersions.current.get(sid) || 0) + 1 : 0
    if (sid) modelVersions.current.set(sid, version)
    const request = sid ? api.setSessionModel(sid, model) : api.switchModel(providerId, modelId, effort)
    void request.then(() => {
      if (sid) {
        if (modelVersions.current.get(sid) === version) setSessionModels(prev => ({ ...prev, [sid]: model }))
      } else setDefaultModel(model)
    }).catch(e => setBootError(e instanceof Error ? e.message : String(e)))
      .finally(() => setModelSaving(false))
  }

  /** 只改思考程度：沿用当前模型，走同一个通用切换接口（与桌面端一致）。 */
  const switchEffort = (effort: string) => {
    if (!activeModel) return
    switchToModel(activeModel.provider_id, activeModel.model_id, effort)
  }

  /** 从某条消息新建分支会话，刷新列表后跳过去（与桌面端 requestFork 一致）。 */
  const handleFork = async (messageId: number) => {
    const sid = task.resolvedId
    if (!sid) return
    try {
      const created = await api.forkSession(sid, messageId)
      await refreshSessions()
      openSession(created.id)
    } catch (e) {
      setBootError(e instanceof Error ? e.message : String(e))
    }
  }

  /* ── 草稿任务页的会话视图 ── */

  const draftSession = useMemo<Session>(() => ({
    id: task.resolvedId ?? '',
    project_id: draft.projectId ?? '',
    title: '',
    created_at: Date.now() / 1000,
  }), [task.resolvedId, draft.projectId])

  const draftProjectLabel = draft.newProject?.name
    || projects.find((p) => p.id === draft.projectId)?.name
    || undefined

  if (!ready) return <div className="app-loading">正在启动…</div>
  if (!authed) return <LoginScreen onLoggedIn={onLoggedIn} />

  return (
    <div className="app-shell">
      {route.name === 'sessions' && (
        <SessionsScreen
          isDev={isDev}
          projects={projects}
          sessions={sessions}
          notices={sessionNotices}
          loading={listLoading}
          error={bootError}
          refreshing={refreshing}
          onRefresh={() => { void refreshAll() }}
          onOpen={(session) => openSession(session.id)}
          onNewSession={newSessionDefault}
          onSearch={() => setRoute({ name: 'search' })}
          onArchived={() => setRoute({ name: 'archived' })}
          onNewProject={() => setProjectDialog({ mode: 'create' })}
          onLogout={logout}
          onSessionAction={handleSessionAction}
          onProjectAction={handleProjectAction}
        />
      )}

      {(route.name === 'task' || route.name === 'draft') && (
        <TaskScreen
          isDev={isDev}
          session={route.name === 'task' ? activeSession ?? draftSession : draftSession}
          draft={route.name === 'draft'}
          projects={projects}
          providers={providers}
          activeModel={activeModel}
          modelSaving={modelSaving}
          draftProjectLabel={draftProjectLabel}
          speechEnabled={speechEnabled}
          task={task}
          onBack={openSessions}
          onPickProject={(projectId) => setDraft({ projectId, newProject: null })}
          onCreateProject={() => setProjectDialog({ mode: 'create' })}
          onSessionAction={(target, action) => handleSessionAction(target, action)}
          onSwitchModel={switchToModel}
          onSwitchEffort={switchEffort}
          onFork={(messageId) => void handleFork(messageId)}
        />
      )}

      {route.name === 'search' && (
        <SearchScreen
          onBack={() => setRoute({ name: 'sessions' })}
          onOpen={(hit) => { void openSearchHit(hit) }}
        />
      )}

      {route.name === 'archived' && (
        <ArchivedScreen
          projects={projects}
          onBack={() => setRoute({ name: 'sessions' })}
          onOpen={(sessionId) => openSession(sessionId)}
          onRestored={() => { void refreshSessions().catch(() => undefined) }}
        />
      )}

      <PromptSheet
        open={Boolean(renaming)}
        title="重命名会话"
        label="标题"
        initialValue={renaming?.title ?? ''}
        placeholder="给这个会话起个名字"
        onCancel={() => setRenaming(null)}
        onSubmit={(value) => void submitRename(value)}
      />

      <Sheet open={Boolean(moving)} title="移动到项目" onClose={() => setMoving(null)}>
        <ul className="action-list">
          {projects.filter((p) => p.enabled !== false).map((project) => (
            <li key={project.id}>
              <button
                className={`action-item ${moving?.project_id === project.id ? 'action-item--active' : ''}`}
                onClick={() => void submitMove(project.id)}
              >
                <span className="action-item__icon"><Icon name="folder" size={16} /></span>
                <span className="action-item__label">{project.name}</span>
                {moving?.project_id === project.id && <Icon name="check" size={15} />}
              </button>
            </li>
          ))}
        </ul>
      </Sheet>

      <ConfirmSheet
        open={Boolean(archiving)}
        title="归档会话"
        message={`「${archiving?.title || '新会话'}」将从会话列表移出，可在「已归档」里恢复。`}
        confirmText="归档"
        onCancel={() => setArchiving(null)}
        onConfirm={() => void submitArchive()}
      />

      <ConfirmSheet
        open={Boolean(deleting)}
        title="删除会话"
        message={`「${deleting?.title || '新会话'}」及其消息会被永久删除，无法恢复。`}
        confirmText="删除"
        danger
        onCancel={() => setDeleting(null)}
        onConfirm={() => void submitDelete()}
      />

      <ProjectDialog
        open={Boolean(projectDialog)}
        mode={projectDialog?.mode ?? 'create'}
        project={projectDialog?.project}
        onCancel={() => setProjectDialog(null)}
        onSubmit={(name, path, auxiliaryPaths) => void submitProjectDialog(name, path, auxiliaryPaths)}
      />

      <ConfirmSheet
        open={Boolean(hidingProject)}
        title="隐藏项目"
        message={`「${hidingProject?.name}」会从列表里收起，随时可以再显示出来。`}
        confirmText="隐藏"
        onCancel={() => setHidingProject(null)}
        onConfirm={() => void submitHideProject()}
      />

      <ConfirmSheet
        open={Boolean(deletingProject)}
        title="删除项目"
        message={`「${deletingProject?.name}」及其全部会话都会被删除，无法恢复。`}
        confirmText="删除"
        danger
        onCancel={() => setDeletingProject(null)}
        onConfirm={() => void submitDeleteProject()}
      />

      <Toast />
    </div>
  )
}

/** 项目表单：名称 + 一个或多个电脑目录（第一个为主目录），与桌面端一致。 */
function ProjectDialog({ open, mode, project, onCancel, onSubmit }: {
  open: boolean
  mode: 'create' | 'rename'
  project?: Project
  onCancel: () => void
  onSubmit: (name: string, path: string, auxiliaryPaths: string[]) => void
}) {
  const [name, setName] = useState('')
  const [paths, setPaths] = useState<string[]>([''])
  const [pickerIndex, setPickerIndex] = useState<number | null>(null)

  useEffect(() => {
    if (!open) return
    setName(project?.name ?? '')
    const initial = [project?.path ?? project?.root_path ?? '', ...(project?.auxiliary_paths ?? [])].filter(Boolean)
    setPaths(initial.length ? initial : [''])
  }, [open, project])

  const filled = paths.map((p) => p.trim()).filter(Boolean)
  // 新建要求至少一个目录（项目就是“在哪个目录里干活”）；重命名只改名称也允许。
  const valid = Boolean(name.trim()) && (mode === 'rename' || filled.length > 0)

  const setPathAt = (index: number, value: string) =>
    setPaths((prev) => prev.map((p, i) => i === index ? value : p))
  const setMain = (index: number) =>
    setPaths((prev) => [prev[index], ...prev.filter((_, i) => i !== index)])
  const removePath = (index: number) =>
    setPaths((prev) => prev.length === 1 ? [''] : prev.filter((_, i) => i !== index))

  const submit = () => {
    if (!valid || filled.length === 0) return
    onSubmit(name.trim(), filled[0], filled.slice(1))
  }

  return (
    <Sheet
      open={open}
      title={mode === 'rename' ? '编辑项目' : '新建项目'}
      onClose={onCancel}
      footer={(
        <>
          <button className="btn-ghost sheet__btn" onClick={onCancel}>取消</button>
          <button
            className="btn-primary sheet__btn"
            disabled={!valid}
            onClick={submit}
          >{mode === 'rename' ? '保存' : '开始对话'}</button>
        </>
      )}
    >
      <div className="field-stack">
        <label className="field">
          <span className="field__label">项目名称</span>
          <input value={name} onChange={(e) => setName(e.target.value)} placeholder="例如：新闻快报（留空用主目录名）" />
        </label>

        <p className="field__hint field__hint--block">
          第一个目录为主目录，命令默认在主目录执行；其它目录用于参考和跨项目文件操作。
        </p>

        <div className="project-dirs">
          {paths.map((value, index) => (
            <div className="project-dir" key={index}>
              <div className="project-dir__head">
                <Icon name="folder" size={15} />
                <span className="project-dir__label">{index === 0 ? '主目录' : `辅助目录 ${index}`}</span>
                {index > 0 && (
                  <button type="button" className="project-dir__main" onClick={() => setMain(index)}>设为主目录</button>
                )}
                <button type="button" className="project-dir__remove" onClick={() => removePath(index)} aria-label="移除目录">
                  <Icon name="trash" size={15} />
                </button>
              </div>
              <span className="dir-field">
                <input
                  value={value}
                  onChange={(e) => setPathAt(index, e.target.value)}
                  placeholder="例如：F:\\AI\\新闻快报"
                  autoCapitalize="off"
                  autoCorrect="off"
                  spellCheck={false}
                />
                <button
                  type="button"
                  className="dir-field__browse"
                  onClick={() => setPickerIndex(index)}
                  aria-label="浏览电脑目录"
                >浏览</button>
              </span>
            </div>
          ))}
        </div>

        <button type="button" className="project-dirs__add" onClick={() => setPaths((prev) => [...prev, ''])}>
          <Icon name="plus" size={16} /> 添加目录
        </button>
        <p className="field__hint">可点「浏览」选择电脑上的目录，也可直接手动输入。点「开始对话」即创建项目。</p>
      </div>
      <DirectoryPicker
        open={pickerIndex !== null}
        initialPath={pickerIndex !== null ? paths[pickerIndex] : undefined}
        onClose={() => setPickerIndex(null)}
        onSelect={(selected) => {
          if (pickerIndex !== null) setPathAt(pickerIndex, selected)
          setPickerIndex(null)
        }}
      />
    </Sheet>
  )
}

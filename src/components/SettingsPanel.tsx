import { useEffect, useMemo, useState, type ReactNode } from 'react'
import { useUIStore, type SettingsTab } from '@/stores/uiStore'
import { useAppStore } from '@/stores/appStore'
import { useChatStore } from '@/stores/chatStore'
import { useSessionStore } from '@/stores/sessionStore'
import * as api from '@/services/api'
import type { MemoryOverview, MemoryScope, ProjectConfig, RuntimeComponentId, RuntimeComponentStatus, RuntimeStatus, Session, Skill } from '@/types'
import { Archive, ArchiveRestore, Brain, Coins, FolderKanban, KeyRound, LoaderCircle, Mic, Server, Settings, Smartphone, Sparkles, Wrench } from 'lucide-react'
import CredentialSettings from './CredentialSettings'
import RemoteSettings from './RemoteSettings'
import SpeechSetup from './SpeechSetup'
import ProviderSettings from './ProviderSettings'
import EventMemoryEditor from './EventMemoryEditor'
import MemoryActivity from './MemoryActivity'
import GeneralSettings, { type CloseAction } from './GeneralSettings'
import UsagePanel from './UsagePanel'
import { useBackgroundStore } from '@/stores/backgroundStore'
import type { BackgroundConfig } from '@/types'

type MemoryTab = MemoryScope | 'events'

const TABS: { key: SettingsTab; label: string }[] = [
  { key: 'projects', label: '项目' },
  { key: 'general', label: '通用' },
  { key: 'memory', label: '记忆' },
  { key: 'skills', label: '技能' },
  { key: 'providers', label: '模型' },
  { key: 'credentials', label: '密码' },
  { key: 'speech', label: '语音' },
  { key: 'remote', label: '远程访问' },
  { key: 'runtime', label: '运行环境' },
  { key: 'archived', label: '已归档会话' },
  { key: 'usage', label: '用量统计' },
]

const TAB_ICONS = {
  providers: Server,
  projects: FolderKanban,
  archived: Archive,
  memory: Brain,
  skills: Sparkles,
  general: Settings,
  credentials: KeyRound,
  remote: Smartphone,
  runtime: Wrench,
  speech: Mic,
  usage: Coins,
} as const

const RUNTIME_PHASE_LABELS: Record<NonNullable<RuntimeComponentStatus['phase']>, string> = {
  waiting: '等待安装',
  preparing: '正在准备',
  downloading: '正在下载',
  extracting: '正在解压',
  installing: '正在安装依赖',
  verifying: '正在验证',
}

function formatSessionTime(session: Session): string {
  const timestamp = session.last_message_at || session.created_at
  return timestamp ? new Date(timestamp * 1000).toLocaleString('zh-CN', { hour12: false }) : '时间未知'
}

export default function SettingsPanel() {
  const { settingsOpen, settingsTab, memorySection, memoryActivityJobId, closeSettings, setSettingsTab, setMemorySection, openProjectDialog, showConfirm, showNotice } = useUIStore()
  const { projects, currentProjectHashId, skills, config, fetchProjects, fetchSkills, fetchConfig, saveAppConfig, setProjectEnabled, selectProject } = useAppStore()
  const currentSessionId = useSessionStore((state) => state.currentSessionId)
  // 设置页项目列表：默认工作区固定最上面，其余按最近活跃（有聊天）倒序，
  // 没聊天的按创建时间先后排在后面。
  const sortedProjects = useMemo(() => [...projects].sort((a, b) => {
    const defaultLeft = a.hash_id === 'default' ? 0 : 1
    const defaultRight = b.hash_id === 'default' ? 0 : 1
    if (defaultLeft !== defaultRight) return defaultLeft - defaultRight
    const left = a.last_active_at ?? 0
    const right = b.last_active_at ?? 0
    if (left !== right) return right - left
    if (left) return 0
    return (a.created_at ?? 0) - (b.created_at ?? 0)
  }), [projects])
  const refreshContextTokens = useChatStore((state) => state.refreshContextTokens)
  const [selectedSkill, setSelectedSkill] = useState<Skill | null>(null)
  const [skillQuery, setSkillQuery] = useState('')
  const [memoryOverview, setMemoryOverview] = useState<MemoryOverview | null>(null)
  const [memoryProjectId, setMemoryProjectId] = useState('')
  const [memoryScope, setMemoryScope] = useState<MemoryTab>('global')
  const [memoryToggleSaving, setMemoryToggleSaving] = useState(false)
  const [speechToggleSaving, setSpeechToggleSaving] = useState(false)
  const [memoryDrafts, setMemoryDrafts] = useState<Record<MemoryScope, string>>({ global: '', project: '' })
  const [memoryLoading, setMemoryLoading] = useState(false)
  const [memorySaving, setMemorySaving] = useState<MemoryScope | null>(null)
  const [memoryError, setMemoryError] = useState('')
  const [runtimeStatus, setRuntimeStatus] = useState<RuntimeStatus | null>(null)
  const [runtimeError, setRuntimeError] = useState('')
  const [runtimeAction, setRuntimeAction] = useState<RuntimeComponentId | null>(null)
  const [compactThreshold, setCompactThreshold] = useState(150_000)
  const [fontScale, setFontScale] = useState(1.08)
  const [closeAction, setCloseAction] = useState<CloseAction>('ask')
  const [keepTokens, setKeepTokens] = useState(70_000)
  const [generalLoading, setGeneralLoading] = useState(false)
  const [generalSaving, setGeneralSaving] = useState(false)
  const [generalError, setGeneralError] = useState('')
  const [archivedSessions, setArchivedSessions] = useState<Session[]>([])
  const [archivedLoading, setArchivedLoading] = useState(false)
  const [archivedError, setArchivedError] = useState('')
  const [archivedRefreshKey, setArchivedRefreshKey] = useState(0)
  const [restoringSessionId, setRestoringSessionId] = useState<string | null>(null)
  const background = useBackgroundStore((state) => state.background)
  const [backgroundBusy, setBackgroundBusy] = useState(false)

  useEffect(() => {
    if (!settingsOpen || settingsTab !== 'archived') return
    let disposed = false
    setArchivedLoading(true)
    setArchivedError('')
    void api.listArchivedSessions()
      .then(({ sessions }) => { if (!disposed) setArchivedSessions(sessions) })
      .catch((error) => { if (!disposed) setArchivedError(error instanceof Error ? error.message : '加载已归档会话失败') })
      .finally(() => { if (!disposed) setArchivedLoading(false) })
    return () => { disposed = true }
  }, [settingsOpen, settingsTab, archivedRefreshKey])

  useEffect(() => {
    if (settingsOpen && settingsTab === 'skills') {
      void fetchSkills()
    }
  }, [settingsOpen, settingsTab, fetchSkills])

  // 打开项目页时刷新一次：最近活跃时间会随对话变化，不能只用启动时的缓存。
  useEffect(() => {
    if (settingsOpen && settingsTab === 'projects') {
      void fetchProjects().catch(() => undefined)
    }
  }, [settingsOpen, settingsTab, fetchProjects])

  useEffect(() => {
    if (settingsOpen && settingsTab === 'general') {
      setGeneralLoading(true)
      void fetchConfig()
        .catch(() => setGeneralError('无法获取通用配置'))
        .finally(() => setGeneralLoading(false))
    } else if (settingsOpen && settingsTab === 'speech') {
      void fetchConfig().catch(() => undefined)
    }
  }, [settingsOpen, settingsTab, fetchConfig])

  useEffect(() => {
    if (!config || settingsTab !== 'general') return
    const threshold = Number(config.memory?.compact_threshold)
    const keep = Number(config.memory?.keep_tokens)
    const scale = Number(config.ui?.fontScale)
    if (Number.isFinite(threshold)) setCompactThreshold(threshold)
    if (Number.isFinite(keep)) setKeepTokens(keep)
    if (Number.isFinite(scale)) setFontScale(scale)
    const action = config.ui?.closeAction
    if (action === 'ask' || action === 'quit' || action === 'tray') setCloseAction(action)
  }, [config, settingsTab])

  useEffect(() => {
    if (!settingsOpen) {
      setMemoryProjectId('')
      setMemoryOverview(null)
      return
    }
    if (settingsTab === 'memory') {
      setMemoryProjectId(currentProjectHashId || 'default')
    }
  }, [settingsOpen, settingsTab])

  useEffect(() => {
    if (!settingsOpen || settingsTab !== 'memory') return
    void fetchConfig()
    const projectId = memoryProjectId || currentProjectHashId || 'default'
    let disposed = false
    setMemoryLoading(true)
    setMemoryError('')
    void api.getMemories(projectId)
      .then((overview) => {
        if (disposed) return
        setMemoryOverview(overview)
        setMemoryDrafts({ global: overview.global.content, project: overview.project.content })
      })
      .catch((error) => {
        if (!disposed) setMemoryError(error instanceof Error ? error.message : '无法获取记忆')
      })
      .finally(() => {
        if (!disposed) setMemoryLoading(false)
      })
    return () => { disposed = true }
  }, [settingsOpen, settingsTab, memoryProjectId, currentProjectHashId, fetchConfig])

  useEffect(() => {
    if (!settingsOpen || settingsTab !== 'runtime') return
    let disposed = false
    let fetching = false
    const refresh = async () => {
      if (fetching) return
      fetching = true
      try {
        const status = await api.getRuntimeStatus()
        if (!disposed) {
          setRuntimeStatus(status)
          setRuntimeError('')
        }
      } catch (error) {
        if (!disposed) setRuntimeError(error instanceof Error ? error.message : '无法获取运行环境状态')
      } finally {
        fetching = false
      }
    }
    void refresh()
    const timer = window.setInterval(() => void refresh(), 1500)
    return () => {
      disposed = true
      window.clearInterval(timer)
    }
  }, [settingsOpen, settingsTab])

  if (!settingsOpen) return null

  const handleRestoreSession = async (session: Session) => {
    if (restoringSessionId) return
    setRestoringSessionId(session.id)
    let restored = false
    try {
      const previousId = useSessionStore.getState().currentSessionId
      await useSessionStore.getState().restoreSession(session.id)
      restored = true
      setArchivedSessions((items) => items.filter((item) => item.id !== session.id))
      const nextId = useSessionStore.getState().currentSessionId
      if (nextId !== previousId) {
        if (nextId) await useChatStore.getState().loadMessages(nextId)
        else useChatStore.getState().clearBubbles()
      }
      if (projects.some((project) => project.hash_id === session.project_id && !project.enabled)) {
        await setProjectEnabled(session.project_id, true)
      }
      selectProject(session.project_id)
      showNotice('会话已恢复')
    } catch (error) {
      const detail = error instanceof Error ? error.message : '未知错误'
      showNotice(restored ? `会话已恢复，但后续操作失败：${detail}` : `恢复会话失败：${detail}`, 'error')
    } finally {
      setRestoringSessionId(null)
    }
  }

  const handleDeleteProject = (hashId: string, path: string) => {
    showConfirm({
      message: `确定要删除项目“${path.split(/[\\/]/).pop()}”吗？该项目的全部会话（包括已归档会话）也会永久删除。`, danger: true, confirmText: '删除项目',
      onConfirm: async () => {
        await api.deleteProject(hashId)
        await fetchProjects()
        await useSessionStore.getState().fetchSessions()
        const sessionState = useSessionStore.getState()
        const visible = new Set(useAppStore.getState().projects.filter((project) => project.enabled).map((project) => project.hash_id))
        const next = sessionState.sessions.find((session) => session.id === sessionState.currentSessionId && visible.has(session.project_id))
          || sessionState.sessions.find((session) => visible.has(session.project_id))
        sessionState.setSessions(sessionState.sessions, next?.id || '')
        if (next) await useChatStore.getState().loadMessages(next.id)
        else useChatStore.getState().clearBubbles()
      },
    })
  }

  const handleDeleteSkill = (name: string) => {
    showConfirm({
      message: `确定要删除技能"${name}"吗？此操作不可撤销。`, danger: true, confirmText: '删除',
      onConfirm: async () => { await api.deleteSkill(name); await fetchSkills(); setSelectedSkill(null) },
    })
  }

  const handleSetSkillEnabled = async (name: string, enabled: boolean) => {
    await api.setSkillEnabled(name, enabled)
    await fetchSkills()
    if (selectedSkill?.name === name) {
      setSelectedSkill((skill) => skill ? { ...skill, enabled } : null)
    }
  }

  const handleViewSkill = async (name: string) => setSelectedSkill(await api.getSkill(name))
  const handleSaveMemory = async (scope: MemoryScope) => {
    setMemorySaving(scope)
    setMemoryError('')
    try {
      const result = await api.saveMemory(scope, memoryDrafts[scope], memoryProjectId || currentProjectHashId || 'default', memoryOverview?.[scope].revision)
      setMemoryOverview((overview) => overview ? { ...overview, [scope]: result.memory } : overview)
      setMemoryDrafts((drafts) => ({ ...drafts, [scope]: result.memory.content }))
      showNotice(`${scope === 'global' ? '全局' : '项目'}记忆已保存`)
    } catch (error) {
      setMemoryError(error instanceof Error ? error.message : '无法保存记忆')
    } finally {
      setMemorySaving(null)
    }
  }

  const handleSpeechToggle = async (enabled: boolean) => {
    setSpeechToggleSaving(true)
    try {
      await saveAppConfig({ ui: { speech_enabled: enabled } })
      showNotice(enabled ? '语音功能已开启' : '语音功能已关闭，输入与播报按钮已隐藏')
    } catch (reason) {
      showNotice(reason instanceof Error ? reason.message : '切换语音功能失败', 'error')
    } finally {
      setSpeechToggleSaving(false)
    }
  }

  const handleAutomaticMemoryChange = async (enabled: boolean) => {
    setMemoryToggleSaving(true)
    setMemoryError('')
    try {
      await saveAppConfig({ memory: { automatic_enabled: enabled } })
      showNotice(enabled ? '自动记忆已开启' : '自动记忆已关闭')
      if (currentSessionId) await refreshContextTokens(currentSessionId)
    } catch (reason) {
      setMemoryError(reason instanceof Error ? reason.message : '切换记忆模式失败')
    } finally {
      setMemoryToggleSaving(false)
    }
  }

  /** 压缩方案选中即保存，没有“保存配置”按钮，改完立刻生效。 */
  const handleSaveCompaction = async (threshold: number, keep: number) => {
    setCompactThreshold(threshold)
    setKeepTokens(keep)
    setGeneralSaving(true)
    setGeneralError('')
    try {
      await saveAppConfig({ memory: { compact_threshold: threshold, keep_tokens: keep } })
      if (currentSessionId) await refreshContextTokens(currentSessionId)
    } catch (error) {
      setGeneralError(error instanceof Error ? error.message : '无法保存压缩设置')
      // 保存失败就把 UI 退回后端实际值，避免界面显示的和生效的不一致。
      await fetchConfig().catch(() => undefined)
    } finally {
      setGeneralSaving(false)
    }
  }

  const handleSelectBackground = async () => {
    if (!window.electronAPI) {
      setGeneralError('浏览器里无法选择本地图片')
      return
    }
    setBackgroundBusy(true)
    setGeneralError('')
    try {
      const picked = await window.electronAPI.selectBackground()
      if (!picked) return
      // 先存新配置再删旧图：反过来的话保存失败时，配置还指着已被删掉的文件。
      const previous = background.name
      await saveAppConfig({ ui: { background: { ...background, name: picked.name } } })
      if (previous && previous !== picked.name) {
        await window.electronAPI.removeBackground(previous).catch(() => undefined)
      }
    } catch (error) {
      setGeneralError(error instanceof Error ? error.message : '无法设置背景图')
    } finally {
      setBackgroundBusy(false)
    }
  }

  const handleRemoveBackground = async () => {
    if (!window.electronAPI) return
    setBackgroundBusy(true)
    setGeneralError('')
    try {
      await saveAppConfig({ ui: { background: { ...background, name: '' } } })
      await window.electronAPI.removeBackground(background.name).catch(() => undefined)
    } catch (error) {
      setGeneralError(error instanceof Error ? error.message : '无法清除背景图')
    } finally {
      setBackgroundBusy(false)
    }
  }

  /** 字体大小档位：点一下即时生效并写盘（--font-scale 由 App 监听 config 应用）。 */
  const handleFontScaleChange = (scale: number) => {
    setFontScale(scale)
    // 立即应用，不等后端往返；App 的 config 监听随后会以同一值再设一次，幂等。
    document.documentElement.style.setProperty('--font-scale', String(scale))
    void saveAppConfig({ ui: { fontScale: scale } }).catch((error) => {
      setGeneralError(error instanceof Error ? error.message : '无法保存字体大小')
    })
  }

  /** 关闭窗口时点一下立即生效并写盘。 */
  const handleCloseActionChange = (action: CloseAction) => {
    setCloseAction(action)
    void saveAppConfig({ ui: { closeAction: action } }).catch((error) => {
      setGeneralError(error instanceof Error ? error.message : '无法保存关闭行为')
    })
  }

  /** 遮罩浓度、面板模糊都是档位选择，点一下立即生效并写盘。 */
  const handleBackgroundChange = (patch: Partial<BackgroundConfig>) => {
    const next = { ...background, ...patch }
    useBackgroundStore.getState().apply(next)
    if (!next.name) return
    void saveAppConfig({ ui: { background: next } }).catch((error) => {
      setGeneralError(error instanceof Error ? error.message : '无法保存外观设置')
    })
  }

  const handleMemoryProjectChange = (projectId: string) => {
    if (projectId === memoryProjectId) return
    const dirty = Boolean(memoryOverview) && (
      memoryDrafts.global !== memoryOverview!.global.content
      || memoryDrafts.project !== memoryOverview!.project.content
    )
    const changeProject = () => setMemoryProjectId(projectId)
    if (!dirty) {
      changeProject()
      return
    }
    showConfirm({
      message: '当前记忆有未保存的修改，切换项目后修改将丢失。确定继续吗？',
      confirmText: '继续切换',
      onConfirm: changeProject,
    })
  }

  const handleInstallRuntime = async (component: RuntimeComponentId, force: boolean) => {
    setRuntimeAction(component)
    setRuntimeError('')
    try {
      const status = await api.installRuntime(component, force)
      setRuntimeStatus(status)
    } catch (error) {
      setRuntimeError(error instanceof Error ? error.message : '无法启动运行环境安装')
      try { setRuntimeStatus(await api.getRuntimeStatus()) } catch { /* 保留原状态 */ }
    } finally {
      setRuntimeAction(null)
    }
  }

  const requestRuntimeInstall = (component: RuntimeComponentStatus) => {
    const reinstall = component.status === 'ready'
    if (!reinstall) {
      void handleInstallRuntime(component.id, false)
      return
    }
    showConfirm({
      message: `确定要重新安装 ${component.name} 吗？安装期间相关命令将暂时不可用。`,
      confirmText: '重新安装',
      onConfirm: () => { void handleInstallRuntime(component.id, true) },
    })
  }
  const query = skillQuery.trim().toLocaleLowerCase()
  const filteredSkills = skills.filter((skill) => !query || `${skill.name} ${skill.description}`.toLocaleLowerCase().includes(query))

  return (
    <>
      <div className="settings-overlay" onClick={closeSettings} />
      <div className="settings-panel" role="dialog" aria-modal="true" aria-labelledby="settings-title"
        onKeyDown={(event) => { if (event.key === 'Escape') closeSettings() }}>
        <div className="settings-panel__header">
          <span className="settings-panel__title" id="settings-title">设置</span>
          <button className="dialog__close" onClick={closeSettings} aria-label="关闭设置" autoFocus>×</button>
        </div>
        <div className="settings-panel__content">
          <nav className="settings-panel__tabs" aria-label="设置分类">
            {TABS.map((tab) => {
              const Icon = TAB_ICONS[tab.key]
              return (
                <button key={tab.key} className={`settings-tab ${settingsTab === tab.key ? 'settings-tab--active' : ''}`}
                  onClick={() => setSettingsTab(tab.key)} aria-label={tab.label}
                  aria-current={settingsTab === tab.key ? 'page' : undefined} title={tab.label}>
                  <Icon size={18} strokeWidth={1.8} aria-hidden="true" />
                  <span>{tab.label}</span>
                </button>
              )
            })}
          </nav>

          <div className={`settings-panel__body ${settingsTab === 'memory' && memorySection === 'activity' ? 'settings-panel__body--memory-activity' : ''}`}>
          {settingsTab === 'credentials' && <CredentialSettings />}
          {settingsTab === 'remote' && <RemoteSettings />}
          {settingsTab === 'providers' && <ProviderSettings />}
          {settingsTab === 'usage' && <UsagePanel />}

          {settingsTab === 'projects' && (
            <SettingsSection title="项目" count={projects.length} onAdd={() => openProjectDialog()}>
              <div className="settings-list">
                {sortedProjects.map((project) => {
                  const auxiliaryCount = project.auxiliary_paths?.length || 0
                  return (
                    <div key={project.hash_id} className={`settings-list__item ${project.enabled ? '' : 'settings-list__item--disabled'}`}>
                      <StatusDot active={project.enabled} />
                      <ListInfo
                        title={project.name}
                        description={`${project.path || '未关联固定目录'}${auxiliaryCount ? ` · ${auxiliaryCount} 个辅助目录` : ''}`}
                      />
                      <div className="settings-list__actions">
                        <IconButton title={project.enabled ? '从侧栏隐藏' : '在侧栏显示'} onClick={() => setProjectEnabled(project.hash_id, !project.enabled)}><PowerIcon /></IconButton>
                        {project.hash_id !== 'default' && <IconButton title="编辑项目" onClick={() => openProjectDialog(project.hash_id)}><EditIcon /></IconButton>}
                        {project.hash_id !== 'default' && <IconButton title="删除项目" danger onClick={() => handleDeleteProject(project.hash_id, project.path)}><TrashIcon /></IconButton>}
                      </div>
                    </div>
                  )
                })}
              </div>
            </SettingsSection>
          )}

          {settingsTab === 'archived' && (
            <div className="settings-section">
              <div className="section-header">
                <SectionHeading title="已归档会话" count={archivedLoading || archivedError ? 0 : archivedSessions.length} />
                <button className="btn btn--secondary" disabled={archivedLoading} onClick={() => setArchivedRefreshKey((key) => key + 1)}>刷新</button>
              </div>
              <div className="settings-list">
                {archivedLoading ? <div className="settings-list__empty">加载中…</div>
                  : archivedError ? <div className="settings-list__empty">{archivedError}</div>
                    : archivedSessions.length === 0 ? <div className="settings-list__empty">暂无已归档会话</div>
                      : archivedSessions.map((session) => (
                        <div className="settings-list__item" key={session.id}>
                          <div className="settings-list__info">
                            <div className="settings-list__title truncate" title={session.title}>{session.title}</div>
                            <div className="settings-list__description">
                              项目：{projects.find((project) => project.hash_id === session.project_id)?.name || '未知项目'} · 最后对话：{formatSessionTime(session)}
                            </div>
                          </div>
                          <button className="archived-session__restore" disabled={Boolean(restoringSessionId)} onClick={() => void handleRestoreSession(session)}>
                            <ArchiveRestore size={14} />{restoringSessionId === session.id ? '恢复中…' : '恢复'}
                          </button>
                        </div>
                      ))}
              </div>
            </div>
          )}

          {settingsTab === 'memory' && (
            <div className={`memory-page ${memorySection === 'activity' ? 'memory-page--activity' : ''}`}>
              <div className="memory-page__tabs" role="tablist" aria-label="记忆页面">
                <button className={`memory-page__tab ${memorySection === 'content' ? 'memory-page__tab--active' : ''}`}
                  onClick={() => setMemorySection('content')} role="tab" aria-selected={memorySection === 'content'}>记忆内容</button>
                <button className={`memory-page__tab ${memorySection === 'activity' ? 'memory-page__tab--active' : ''}`}
                  onClick={() => setMemorySection('activity')} role="tab" aria-selected={memorySection === 'activity'}>执行记录</button>
              </div>
              <div hidden={memorySection !== 'content'}>
                <MemorySettings
                  overview={memoryOverview}
                  projects={projects}
                  projectId={memoryProjectId || currentProjectHashId || 'default'}
                  scope={memoryScope}
                  drafts={memoryDrafts}
                  loading={memoryLoading}
                  saving={memorySaving}
                  error={memoryError}
                  automaticEnabled={config?.memory?.automatic_enabled ?? true}
                  toggleSaving={memoryToggleSaving}
                  onAutomaticChange={(enabled) => { void handleAutomaticMemoryChange(enabled) }}
                  onScopeChange={(scope) => { setMemoryScope(scope); setMemoryError('') }}
                  onProjectChange={handleMemoryProjectChange}
                  onDraftChange={(scope, content) => setMemoryDrafts((drafts) => ({ ...drafts, [scope]: content }))}
                  onSave={(scope) => { void handleSaveMemory(scope) }}
                />
              </div>
              {memorySection === 'activity' && <MemoryActivity key={memoryActivityJobId || 'all'} requestedJobId={memoryActivityJobId} />}
            </div>
          )}

          {settingsTab === 'skills' && (
            <div className="settings-section">
              <div className="section-header section-header--skills">
                <SectionHeading title="技能" count={skills.length} />
                <label className="skill-search">
                  <SearchIcon />
                  <input value={skillQuery} onChange={(event) => setSkillQuery(event.target.value)} placeholder="搜索技能" aria-label="搜索技能" />
                </label>
              </div>
              {skills.length === 0 ? <EmptyState text="暂无技能。" /> : (
                <>
                  <div className="settings-list">
                    {filteredSkills.map((skill) => (
                      <div key={skill.name} className={`settings-list__item ${selectedSkill?.name === skill.name ? 'settings-list__item--active' : ''} ${skill.enabled ? '' : 'settings-list__item--disabled'}`}>
                        <StatusDot active={skill.enabled} />
                        <button className="settings-list__info settings-list__info--button" onClick={() => handleViewSkill(skill.name)}>
                          <span className="settings-list__title">{skill.name}</span>
                          <span className="settings-list__description settings-list__description--clamped">{skill.description}</span>
                        </button>
                        <div className="settings-list__actions">
                          <IconButton title={skill.enabled ? '禁用技能' : '启用技能'} onClick={() => handleSetSkillEnabled(skill.name, !skill.enabled)}><PowerIcon /></IconButton>
                          <IconButton title="查看详情" onClick={() => handleViewSkill(skill.name)}><EyeIcon /></IconButton>
                          <IconButton title="卸载技能" danger onClick={() => handleDeleteSkill(skill.name)}><TrashIcon /></IconButton>
                        </div>
                      </div>
                    ))}
                    {filteredSkills.length === 0 && <div className="settings-list__empty">没有匹配的技能</div>}
                  </div>
                  {selectedSkill && (
                    <section className="skill-detail">
                      <div className="skill-detail__header">
                        <div>
                          <div className="skill-detail__title">{selectedSkill.name}</div>
                          <div className="skill-detail__description">{selectedSkill.description}</div>
                        </div>
                        <IconButton title="关闭详情" onClick={() => setSelectedSkill(null)}><CloseIcon /></IconButton>
                      </div>
                      {selectedSkill.skill_md && <pre className="skill-detail__readme">{selectedSkill.skill_md}</pre>}
                    </section>
                  )}
                </>
              )}
            </div>
          )}

          {settingsTab === 'general' && (
            <GeneralSettings
              compactThreshold={compactThreshold}
              keepTokens={keepTokens}
              generalLoading={generalLoading || generalSaving}
              error={generalError}
              background={background}
              backgroundBusy={backgroundBusy}
              fontScale={fontScale}
              closeAction={closeAction}
              onFontScaleChange={handleFontScaleChange}
              onCloseActionChange={handleCloseActionChange}
              onSaveCompaction={(threshold, keep) => { void handleSaveCompaction(threshold, keep) }}
              onSelectBackground={() => { void handleSelectBackground() }}
              onRemoveBackground={() => { void handleRemoveBackground() }}
              onBackgroundChange={handleBackgroundChange}
            />
          )}

          {settingsTab === 'speech' && (
            <div className="settings-section">
              <label className="memory-auto-toggle">
                <span className="memory-auto-toggle__copy">
                  <strong>启用语音功能</strong>
                  <small>关闭后，语音输入与语音播报按钮都会隐藏</small>
                </span>
                <input
                  type="checkbox"
                  checked={config?.ui?.speech_enabled !== false}
                  disabled={speechToggleSaving}
                  onChange={(event) => { void handleSpeechToggle(event.target.checked) }}
                />
                <span className="memory-auto-toggle__switch" aria-hidden="true" />
              </label>
              <SpeechSetup />
            </div>
          )}

          {settingsTab === 'runtime' && (
            <RuntimeSettings
              status={runtimeStatus}
              error={runtimeError}
              action={runtimeAction}
              onInstall={requestRuntimeInstall}
            />
          )}
          </div>
        </div>
      </div>
    </>
  )
}

function MemorySettings({ overview, projects, projectId, scope, drafts, loading, saving, error, automaticEnabled, toggleSaving, onAutomaticChange, onProjectChange, onScopeChange, onDraftChange, onSave }: {
  overview: MemoryOverview | null
  projects: ProjectConfig[]
  projectId: string
  scope: MemoryTab
  drafts: Record<MemoryScope, string>
  loading: boolean
  saving: MemoryScope | null
  error: string
  automaticEnabled: boolean
  toggleSaving: boolean
  onAutomaticChange: (enabled: boolean) => void
  onProjectChange: (projectId: string) => void
  onScopeChange: (scope: MemoryTab) => void
  onDraftChange: (scope: MemoryScope, content: string) => void
  onSave: (scope: MemoryScope) => void
}) {
  const document = scope === 'global' ? overview?.global : scope === 'project' ? overview?.project : null
  const content = scope === 'global' ? drafts.global : scope === 'project' ? drafts.project : ''
  const maxChars = overview?.max_chars || 2000
  const tooLong = content.length > maxChars
  const dirty = document ? content !== document.content : false
  const savingCurrent = saving === scope
  const scopeLabel = scope === 'global' ? '全局记忆' : '项目记忆'

  return (
    <div className="settings-section memory-settings">
      <label className="memory-auto-toggle">
        <span className="memory-auto-toggle__copy">
          <strong>自动记忆</strong>
          <small>自动提取并整理有长期价值的信息</small>
        </span>
        <input type="checkbox" checked={automaticEnabled} disabled={toggleSaving} onChange={(event) => onAutomaticChange(event.target.checked)} />
        <span className="memory-auto-toggle__switch" aria-hidden="true" />
      </label>
      <div className="memory-scope-tabs" role="tablist" aria-label="记忆范围">
        <button className={`memory-scope-tab ${scope === 'global' ? 'memory-scope-tab--active' : ''}`} onClick={() => onScopeChange('global')} role="tab" aria-selected={scope === 'global'}>全局记忆</button>
        <button className={`memory-scope-tab ${scope === 'project' ? 'memory-scope-tab--active' : ''}`} onClick={() => onScopeChange('project')} role="tab" aria-selected={scope === 'project'}>项目记忆</button>
        <button className={`memory-scope-tab ${scope === 'events' ? 'memory-scope-tab--active' : ''}`} onClick={() => onScopeChange('events')} role="tab" aria-selected={scope === 'events'}>事件记忆</button>
      </div>
      {error && <div className="memory-message memory-message--error">{error}</div>}
      {scope === 'events' ? <EventMemoryEditor /> : !overview && loading ? <div className="runtime-loading">正在加载记忆...</div> : (
        <div className="memory-editor" role="tabpanel">
          <div className="memory-editor__meta">
            <div>
              <div className="memory-editor__title">{scopeLabel}</div>
              <div className="memory-editor__description">{scope === 'global' ? '适用于所有工作区' : `仅适用于 ${overview?.project_name || '当前工作区'}`}</div>
            </div>
            {scope === 'project' && <select
              className="memory-project-select"
              value={projectId}
              onChange={(event) => onProjectChange(event.target.value)}
              disabled={loading || saving !== null}
              aria-label="选择记忆项目"
              title="选择要查看的项目记忆"
            >
              {projects.map((project) => (
                <option key={project.hash_id} value={project.hash_id}>
                  {project.name}{project.enabled ? '' : '（已隐藏）'}
                </option>
              ))}
            </select>}
          </div>
          <div className="memory-editor__path" title={document?.path}>{document?.path || '尚未创建记忆文件'}</div>
          <textarea
            className="memory-editor__input"
            value={content}
            onChange={(event) => onDraftChange(scope as MemoryScope, event.target.value)}
            placeholder={`暂无${scopeLabel}`}
            aria-label={scopeLabel}
            spellCheck={false}
          />
          <div className="memory-editor__footer">
            <span className={`memory-editor__count ${tooLong ? 'memory-editor__count--error' : ''}`}>{content.length} / {maxChars}</span>
            <button className="btn btn--primary memory-save" disabled={!dirty || tooLong || loading || savingCurrent} onClick={() => onSave(scope as MemoryScope)}>
              <SaveIcon />
              <span>{savingCurrent ? '保存中' : dirty ? '保存' : '已保存'}</span>
            </button>
          </div>
        </div>
      )}
    </div>
  )
}

function RuntimeSettings({ status, error, action, onInstall }: {
  status: RuntimeStatus | null
  error: string
  action: RuntimeComponentId | null
  onInstall: (component: RuntimeComponentStatus) => void
}) {
  const readyCount = status?.components.filter((component) => component.status === 'ready').length || 0
  const totalCount = status?.components.length || 0
  return (
    <div className="settings-section runtime-settings">
      <div className="section-header">
        <SectionHeading title="运行环境" count={readyCount} />
        <span className={`runtime-summary ${totalCount > 0 && readyCount === totalCount ? 'runtime-summary--ready' : ''}`}>{readyCount}/{totalCount} 已就绪</span>
      </div>
      {error && <div className="runtime-global-error">{error}</div>}
      {!status ? <div className="runtime-loading">正在检测运行环境...</div> : (
        <div className="settings-list">
          {status.components.map((component) => {
            const installing = component.status === 'installing'
            const disabled = status.busy || action !== null
            const statusText = getRuntimeStatusText(component)
            return (
              <div key={component.id} className="settings-list__item runtime-item">
                <span className={`runtime-status-dot runtime-status-dot--${component.status}`} />
                <div className="settings-list__info runtime-item__info">
                  <div className="runtime-item__heading">
                    <span className="settings-list__title">{component.name}</span>
                    {component.version && <span className="runtime-version">v{component.version}</span>}
                  </div>
                  <div className={`runtime-item__state runtime-item__state--${component.status}`}>{statusText}</div>
                  <div className="runtime-item__path" title={component.path}>{component.path}</div>
                  {component.error && <div className="runtime-item__error" title={component.error}>{component.error}</div>}
                </div>
                <div className="settings-list__actions runtime-item__actions">
                  {installing ? (
                    <span className="runtime-item__installing" aria-label="安装中" title="安装中">
                      <LoaderCircle size={15} className="runtime-icon--spinning" />
                    </span>
                  ) : component.managed ? (
                    <IconButton
                      title={component.status === 'ready' ? `重新安装 ${component.name}` : `安装 ${component.name}`}
                      disabled={disabled}
                      onClick={() => onInstall(component)}
                    >
                      {component.status === 'ready' ? <RefreshIcon /> : <DownloadIcon />}
                    </IconButton>
                  ) : <span>系统提供</span>}
                </div>
              </div>
            )
          })}
        </div>
      )}
      {status && <div className="runtime-root" title={status.root}>安装目录：{status.root}</div>}
    </div>
  )
}

function getRuntimeStatusText(component: RuntimeComponentStatus): string {
  if (component.status === 'ready') return component.error ? '已就绪，上次重装失败' : '已就绪'
  if (component.status === 'installing') return component.phase ? RUNTIME_PHASE_LABELS[component.phase] : '正在安装'
  if (component.status === 'error') return '安装失败'
  return '未安装'
}

function SettingsSection({ title, count, onAdd, children }: { title: string; count: number; onAdd: () => void; children: ReactNode }) {
  return <div className="settings-section"><div className="section-header"><SectionHeading title={title} count={count} /><button className="btn btn--secondary" onClick={onAdd}>+ 添加</button></div>{children}</div>
}

function SectionHeading({ title, count }: { title: string; count: number }) {
  return <div className="section-header__heading"><span className="section-header__title">{title}</span><span className="section-header__count">{count}</span></div>
}

function ListInfo({ title, description }: { title: string; description: string }) {
  return <div className="settings-list__info"><div className="settings-list__title truncate">{title}</div><div className="settings-list__description truncate">{description}</div></div>
}

function EmptyState({ text }: { text: string }) { return <div className="empty-state">{text}</div> }
function StatusDot({ active }: { active: boolean }) { return <span className={`settings-list__status ${active ? 'settings-list__status--active' : ''}`} /> }

function IconButton({ title, onClick, danger, disabled, children }: { title: string; onClick: () => void; danger?: boolean; disabled?: boolean; children: ReactNode }) {
  return <button className={`icon-action ${danger ? 'icon-action--danger' : ''}`} onClick={onClick} disabled={disabled} title={title} aria-label={title}>{children}</button>
}

const EditIcon = () => <svg width="15" height="15" viewBox="0 0 24 24" fill="none"><path d="M13.5 5.5l5 5M4.75 19.25l3.1-.6L19 7.5a1.4 1.4 0 000-2l-.5-.5a1.4 1.4 0 00-2 0L5.35 16.15l-.6 3.1z" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" /></svg>
const TrashIcon = () => <svg width="15" height="15" viewBox="0 0 24 24" fill="none"><path d="M4 7h16M9 7V4.75h6V7M7 7l.75 12.25h8.5L17 7M10 10.5v5M14 10.5v5" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" /></svg>
const PowerIcon = () => <svg width="15" height="15" viewBox="0 0 24 24" fill="none"><path d="M12 3v9M7.3 5.8a8 8 0 109.4 0" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" /></svg>
const EyeIcon = () => <svg width="15" height="15" viewBox="0 0 24 24" fill="none"><path d="M2.75 12s3.25-5.25 9.25-5.25S21.25 12 21.25 12 18 17.25 12 17.25 2.75 12 2.75 12z" stroke="currentColor" strokeWidth="1.7" strokeLinejoin="round" /><circle cx="12" cy="12" r="2.25" stroke="currentColor" strokeWidth="1.7" /></svg>
const SearchIcon = () => <svg width="14" height="14" viewBox="0 0 24 24" fill="none"><circle cx="11" cy="11" r="6.5" stroke="currentColor" strokeWidth="1.8" /><path d="M16 16l4 4" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" /></svg>
const CloseIcon = () => <svg width="14" height="14" viewBox="0 0 14 14" fill="none"><path d="M2 2l10 10M12 2L2 12" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" /></svg>
const RefreshIcon = () => <svg width="15" height="15" viewBox="0 0 24 24" fill="none"><path d="M20 7v5h-5M4 17v-5h5M6.1 8.5A7 7 0 0118.3 7L20 12M4 12l1.7 5A7 7 0 0017.9 15.5" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" /></svg>
const SaveIcon = () => <svg width="14" height="14" viewBox="0 0 24 24" fill="none"><path d="M5 4h12l2 2v14H5V4zM8 4v6h8V4M8 20v-6h8v6" stroke="currentColor" strokeWidth="1.7" strokeLinejoin="round" /></svg>
const DownloadIcon = () => <svg width="15" height="15" viewBox="0 0 24 24" fill="none"><path d="M12 3v12M7.5 10.5L12 15l4.5-4.5M5 20h14" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" /></svg>

import { useEffect, useState } from 'react'
import * as api from '@/services/api'
import { isSessionWatched, useSessionStore } from '@/stores/sessionStore'
import { useUIStore } from '@/stores/uiStore'
import { useChatStore } from '@/stores/chatStore'
import { useAppStore } from '@/stores/appStore'
import TitleBar from '@/components/TitleBar'
import SessionSidebar from '@/components/SessionSidebar'
import ChatPanel from '@/components/ChatPanel'
import SettingsPanel from '@/components/SettingsPanel'
import ProviderDialog from '@/components/ProviderDialog'
import ProjectDialog from '@/components/ProjectDialog'
import ConfirmDialog from '@/components/ConfirmDialog'
import CloseChoiceDialog from '@/components/CloseChoiceDialog'
import Toast from '@/components/Toast'
import CopyContextMenu from '@/components/CopyContextMenu'
import AnnotationDialog from '@/components/AnnotationDialog'
import SelectionToolbar from '@/components/SelectionToolbar'
import SessionSwitcher from '@/components/SessionSwitcher'
import SearchDialog from '@/components/SearchDialog'
import { useBrowserStore } from '@/stores/browserStore'
import WorkspacePanel from '@/components/WorkspacePanel'
import BackgroundLayer from '@/components/BackgroundLayer'
import { useWorkspaceStore } from '@/stores/workspaceStore'
import { applyTaskBadge, type TaskBadgeKind } from '@/utils/taskBadge'
import { useInteractionStore, watchPendingInteractions } from '@/stores/interactionStore'
import { subscribeGlobalEvents, type GlobalEvent } from '@/services/globalEvents'
import { useAnnotationStore } from '@/stores/annotationStore'

export default function App() {
  const [ready, setReady] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const currentSessionId = useSessionStore(state=>state.currentSessionId)
  const previewVisible = useWorkspaceStore((state) => state.visible)
  const fontScale = useAppStore((state) => state.config?.ui?.fontScale)

  // 全局字号倍率：只改 --font-scale，字号变量据此 calc 缩放，布局容器尺寸不变，
  // 不会把 100% 高度的布局挤出视口。配置变化（含手机端改的）即时生效。
  useEffect(() => {
    document.documentElement.style.setProperty('--font-scale', String(fontScale ?? 1.08))
  }, [fontScale])

  // 等填写的请求一出现就要能被看到：侧栏标记、任务栏角标和系统通知都靠它。
  useEffect(() => (ready ? watchPendingInteractions() : undefined), [ready])

  useEffect(() => {
    const receive = (state: import('@/types').BrowserState) => {useBrowserStore.setState(state);useWorkspaceStore.getState().syncBrowser(state)}
    void window.electronAPI?.browserState().then(receive).catch(()=>undefined)
    return window.electronAPI?.onBrowserState(receive)
  }, [currentSessionId])

  useEffect(() => window.electronAPI?.onWorkspaceLink((url) => useWorkspaceStore.getState().open(url)), [])

  // 会话切换时加载该会话的备注，供原文高亮与输入框汇总使用。
  useEffect(() => {
    if (ready && currentSessionId) void useAnnotationStore.getState().loadSession(currentSessionId)
  }, [ready, currentSessionId])

  // 任务栏角标：失败红 > 待填写黄 > 已完成绿；数量是三类未读之和，只按最高优先级挑颜色。
  useEffect(() => {
    const sync = () => {
      const outcomes = Object.values(useSessionStore.getState().sessionNotices)
      const failed = outcomes.filter((outcome) => outcome === 'error').length
      const done = outcomes.filter((outcome) => outcome === 'completed' || outcome === 'stopped').length
      const waiting = useInteractionStore.getState().total
      const kind: TaskBadgeKind = failed > 0 ? 'error' : waiting > 0 ? 'input' : 'completed'
      applyTaskBadge(failed + done + waiting, kind)
    }
    sync()
    const offSession = useSessionStore.subscribe((state, previous) => {
      if (state.sessionNotices !== previous.sessionNotices) sync()
    })
    const offInteraction = useInteractionStore.subscribe((state, previous) => {
      if (state.total !== previous.total) sync()
    })
    return () => {
      offSession()
      offInteraction()
    }
  }, [])

  // 全局状态同步：手机端等操作同一后端时，本端据此刷新，避免两端状态各算各的。
  useEffect(() => {
    if (!ready) return
    const onEvent = (event: GlobalEvent) => {
      const type = event.type
      if (type === 'resync') {
        const sid = useSessionStore.getState().currentSessionId
        if (sid) void useAppStore.getState().fetchSessionModel(sid).catch(() => undefined)
      }
      if (type === 'session.model.changed' && typeof event.session_id === 'string') {
        void useAppStore.getState().fetchSessionModel(event.session_id).catch(() => undefined)
      }
      if (type === 'resync' || type === 'config.changed' || type.startsWith('project.')) {
        void useAppStore.getState().fetchAll()
      }
      if (type === 'resync' || type.startsWith('session.') || type.startsWith('run.') || type.startsWith('message.')) {
        void useSessionStore.getState().fetchSessions().then(() => {
          // 全局事件刷新侧栏；内容和回退始终由当前会话的有序事件流处理。
          const relevant = type === 'run.started' || type === 'message.created'
            || type === 'run.finished' || type === 'run.cancelled' || type === 'run.error'
            || type === 'message.rewound' || type === 'message.supplemented'
            || type === 'interaction.responded'
          if (!relevant) return
          const current = useSessionStore.getState().currentSessionId
          if (current && event.session_id === current) {
            // 仅确保订阅存在，不重置游标，也不用列表事件替换当前消息。
            if (type === 'message.rewound' || type === 'message.created' || type === 'run.started') {
              void useChatStore.getState().reloadInvalidated(current)
            } else {
              void useChatStore.getState().loadMessages(current)
            }
          }
          // 他端填写了用户输入请求：即时刷新待填角标（轮询仍作兜底）。
          if (type === 'interaction.responded') {
            window.dispatchEvent(new Event('selp-interactions'))
          }
        })
      }
    }
    return subscribeGlobalEvents(onEvent)
  }, [ready])

  // 一旦用户真的在看当前会话（窗口回到前台、关掉设置或弹窗），就把它的未查看标记收掉。
  // 这里不查 DOM：订阅回调里 React 还没重新渲染，只看 store 状态；
  // 并先确认确实有标记再清，否则清除本身会再触发一次订阅。
  useEffect(() => {
    const dismissIfWatched = () => {
      const session = useSessionStore.getState()
      const current = session.currentSessionId
      if (!current || !session.sessionNotices[current]) return
      if (isSessionWatched(current, false)) session.dismissCurrentNotice()
    }
    const offSession = useSessionStore.subscribe(dismissIfWatched)
    const offUI = useUIStore.subscribe(dismissIfWatched)
    window.addEventListener('focus', dismissIfWatched)
    return () => {
      offSession()
      offUI()
      window.removeEventListener('focus', dismissIfWatched)
    }
  }, [])

  useEffect(() => {
    async function init() {
      try {
        await api.initBackendUrl()
        await useAppStore.getState().fetchAll()
        await useSessionStore.getState().fetchSessions()
        const sid = useSessionStore.getState().currentSessionId
        if (sid) {
          const session = useSessionStore.getState().sessions.find((item) => item.id === sid)
          if (session?.project_id) useAppStore.getState().selectProject(session.project_id)
          await useChatStore.getState().loadMessages(sid)
        } else {
          const projectId = useAppStore.getState().projects.find((project) => project.enabled)?.hash_id
          if (projectId) useSessionStore.getState().startNewSession(projectId)
        }
      } catch (e: any) {
        setError(e.message)
      } finally {
        setReady(true)
      }
    }
    init()
  }, [])

  if (!ready) {
    return (
      <div style={{
        height: '100vh', display: 'flex', alignItems: 'center', justifyContent: 'center',
        background: 'var(--bg-base)', color: 'var(--text-dim)', fontSize: 'var(--font-lg)',
      }}>
        {error || '加载中...'}
      </div>
    )
  }

  return (
    <div className="app-layout">
      <BackgroundLayer />
      <TitleBar />
      <div className={`workspace ${previewVisible ? 'workspace--preview-open' : ''}`}>
        <SessionSidebar />
        <ChatPanel />
        <WorkspacePanel />
      </div>
      <SettingsPanel />
      <ProviderDialog />
      <ProjectDialog />
      <ConfirmDialog />
      <CloseChoiceDialog />
      <Toast />
      <CopyContextMenu />
      <SelectionToolbar />
      <AnnotationDialog />
      <SessionSwitcher />
      <SearchDialog />
    </div>
  )
}

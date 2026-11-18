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
import Toast from '@/components/Toast'
import CopyContextMenu from '@/components/CopyContextMenu'
import SessionSwitcher from '@/components/SessionSwitcher'
import SearchDialog from '@/components/SearchDialog'
import { useBrowserStore } from '@/stores/browserStore'
import WorkspacePanel from '@/components/WorkspacePanel'
import BackgroundLayer from '@/components/BackgroundLayer'
import { useWorkspaceStore } from '@/stores/workspaceStore'
import { applyTaskBadge, type TaskBadgeKind } from '@/utils/taskBadge'
import { useInteractionStore, watchPendingInteractions } from '@/stores/interactionStore'
import { subscribeGlobalEvents, type GlobalEvent } from '@/services/globalEvents'

export default function App() {
  const [ready, setReady] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const currentSessionId = useSessionStore(state=>state.currentSessionId)
  const previewVisible = useWorkspaceStore((state) => state.visible)

  // 等填写的请求一出现就要能被看到：侧栏标记、任务栏角标和系统通知都靠它。
  useEffect(() => (ready ? watchPendingInteractions() : undefined), [ready])

  useEffect(() => {
    const receive = (state: import('@/types').BrowserState) => {useBrowserStore.setState(state);useWorkspaceStore.getState().syncBrowser(state)}
    void window.electronAPI?.browserState().then(receive).catch(()=>undefined)
    return window.electronAPI?.onBrowserState(receive)
  }, [currentSessionId])

  useEffect(() => window.electronAPI?.onWorkspaceLink((url) => useWorkspaceStore.getState().open(url)), [])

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
      if (type === 'resync' || type === 'config.changed' || type.startsWith('project.')) {
        void useAppStore.getState().fetchAll()
      }
      if (type.startsWith('session.') || type.startsWith('run.') || type.startsWith('message.')) {
        void useSessionStore.getState().fetchSessions().then(() => {
          // 全局事件只同步会话列表与按钮状态，不重载当前会话的消息时间线。
          // 消息内容由本端 run 级 SSE 流逐帧渲染；run.finished 等结束回声若
          // 触发 loadMessages，会用 DB 快照整体替换正在渲染的气泡（且每条都是
          // 新 id），导致对话区整屏闪烁。
          // 仅 run.started 需要接一次历史：外部端在当前会话发起任务时本端没有
          // SSE 流，loadMessages 据最新 running 状态启动恢复轮询来收敛进度；
          // 本端刚发起的任务此时 controller 已在，loadMessages 内部会跳过。
          if (type !== 'run.started') return
          const current = useSessionStore.getState().currentSessionId
          if (current && event.session_id === current) {
            void useChatStore.getState().loadMessages(current)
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
      <Toast />
      <CopyContextMenu />
      <SessionSwitcher />
      <SearchDialog />
    </div>
  )
}

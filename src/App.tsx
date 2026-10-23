import { useEffect, useState } from 'react'
import * as api from '@/services/api'
import { useSessionStore } from '@/stores/sessionStore'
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
import { useBrowserStore } from '@/stores/browserStore'
import WorkspacePanel from '@/components/WorkspacePanel'
import { useWorkspaceStore } from '@/stores/workspaceStore'

export default function App() {
  const [ready, setReady] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const currentSessionId = useSessionStore(state=>state.currentSessionId)
  const previewVisible = useWorkspaceStore((state) => state.visible)

  useEffect(() => {
    const receive = (state: import('@/types').BrowserState) => {useBrowserStore.setState(state);useWorkspaceStore.getState().syncBrowser(state)}
    void window.electronAPI?.browserState().then(receive).catch(()=>undefined)
    return window.electronAPI?.onBrowserState(receive)
  }, [currentSessionId])

  useEffect(() => window.electronAPI?.onWorkspaceLink((url) => useWorkspaceStore.getState().open(url)), [])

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
    </div>
  )
}

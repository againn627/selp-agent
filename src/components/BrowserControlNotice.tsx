import { useState, type ReactNode } from 'react'
import TaskNotice from './TaskNotice'
import { useBrowserStore } from '@/stores/browserStore'
import { useSessionStore } from '@/stores/sessionStore'
import { useNewSessionDraftStore } from '@/stores/newSessionDraftStore'
import { useUIStore } from '@/stores/uiStore'

/** 接管提示独立于预览面板：面板隐藏、标签清空时仍有归还入口。 */
export default function BrowserControlNotice({ fallback = null }: { fallback?: ReactNode }) {
  const sessionId = useSessionStore(s => s.currentSessionId)
  const draftActive = useNewSessionDraftStore(s => s.active)
  const paused = useBrowserStore(s => s.paused)
  const pausedSession = useBrowserStore(s => s.pausedSession)
  const [returning, setReturning] = useState(false)
  if (draftActive || !sessionId || !paused || (pausedSession !== '*' && pausedSession !== sessionId)) return fallback

  const resume = async () => {
    if (returning) return
    setReturning(true)
    try {
      if (!window.electronAPI) throw new Error('请在桌面端归还浏览器控制权')
      await window.electronAPI.browserControl('resume', pausedSession)
    } catch (error) {
      useUIStore.getState().showNotice(error instanceof Error ? error.message : '归还浏览器控制权失败', 'error')
    } finally {
      setReturning(false)
    }
  }

  return (
    <TaskNotice tone="warning" text="用户接管浏览器中，归还后 Agent 可继续执行。"
      action={{ label: returning ? '正在归还…' : '归还 Agent', onClick: () => void resume(), disabled: returning }} />
  )
}

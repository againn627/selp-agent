import { useAppStore } from '@/stores/appStore'
import { useChatStore } from '@/stores/chatStore'
import { useSessionStore } from '@/stores/sessionStore'

/**
 * 打开一个会话：切会话 → 选中它的项目 → 载入消息。
 * 侧栏、最近区、Ctrl+Tab 走同一条路径，避免各处实现不一致（尤其是记录访问历史）。
 */
export async function activateSession(sessionId: string): Promise<void> {
  const session = useSessionStore.getState().sessions.find((item) => item.id === sessionId)
  if (!session) return
  const app = useAppStore.getState()
  if (app.projects.some((project) => project.hash_id === session.project_id && !project.enabled)) {
    await app.setProjectEnabled(session.project_id, true)
  }
  useSessionStore.getState().switchSession(sessionId)
  app.selectProject(session.project_id)
  await useChatStore.getState().loadMessages(sessionId)
}

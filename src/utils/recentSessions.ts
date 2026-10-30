import { useMemo } from 'react'
import { useAppStore } from '@/stores/appStore'
import { useSessionStore } from '@/stores/sessionStore'
import type { Session } from '@/types'

/** 侧栏“最近”默认露出的条数：超过就在里面滚，高度不跟着变。 */
export const RECENT_VISIBLE_ROWS = 5
export const RECENT_LIMIT = 10

/**
 * 会话最后一次对话的时间（秒）。排序和时间显示都用它。
 * 不用 updated_at：改标题、归档、写计划都会把它顶到当前时间，那不是“对话过”。
 */
export function lastTalkAt(session: Session): number {
  return session.last_message_at || session.created_at || 0
}

/**
 * 最近对话过的会话，按最后一次对话时间倒序。
 *
 * includeCurrent 给 Ctrl+Tab 用：正在看的会话即使很久没说话也要在列表里，
 * 否则切出去就切不回来了。侧栏“最近”保持纯时间序，不塞这一条。
 */
export function useRecentSessions(limit = RECENT_LIMIT, includeCurrent = false): Session[] {
  const sessions = useSessionStore((state) => state.sessions)
  const currentSessionId = useSessionStore((state) => state.currentSessionId)
  const projects = useAppStore((state) => state.projects)

  return useMemo(() => {
    const enabled = new Set(projects.filter((project) => project.enabled).map((project) => project.hash_id))
    const ordered = sessions
      .filter((session) => enabled.has(session.project_id))
      .sort((a, b) => lastTalkAt(b) - lastTalkAt(a))
    const list = ordered.slice(0, limit)
    if (includeCurrent && currentSessionId && limit > 0 && !list.some((session) => session.id === currentSessionId)) {
      const current = ordered.find((session) => session.id === currentSessionId)
      if (current) list.splice(limit - 1, 1, current)
    }
    return list
  }, [sessions, currentSessionId, projects, limit, includeCurrent])
}

import { useComposerDraftStore } from './composerDraftStore'
import { create } from 'zustand'
import type { Session, ActiveModel } from '@/types'
import * as api from '@/services/api'
import { useNewSessionDraftStore } from './newSessionDraftStore'
import { useUIStore } from './uiStore'

export type SessionOutcome = 'completed' | 'stopped' | 'error'

interface SessionState {
  sessions: Session[]
  currentSessionId: string
  sessionNotices: Record<string, SessionOutcome>
  memorySourceTarget: { sessionId: string; messageId: number } | null
  fetchSessions: () => Promise<void>
  createSession: (projectId: string, model?: ActiveModel | null) => Promise<string>
  startNewSession: (projectId: string) => void
  switchSession: (id: string) => void
  navigateToMemorySource: (sessionId: string, messageId: number) => void
  clearMemorySourceTarget: () => void
  deleteSession: (id: string) => Promise<void>
  archiveSession: (id: string) => Promise<void>
  restoreSession: (id: string) => Promise<void>
  moveSession: (id: string, projectId: string) => Promise<void>
  updateSessionTitle: (id: string, title: string) => void
  setSessionRunning: (id: string, running: boolean, outcome?: SessionOutcome) => void
  markSessionTalked: (id: string, at?: number) => void
  dismissCurrentNotice: () => void
  setSessions: (sessions: Session[], currentId: string) => void
}

// Local stream events take priority over list responses while a run starts/ends.
const runningOverrides = new Map<string, { running: boolean; revision: number }>()
let runningRevision = 0
let latestFetch = 0

function withoutNotice(ids: Record<string, SessionOutcome>, id: string) {
  const next = { ...ids }
  delete next[id]
  return next
}

/** 当前会话、窗口在前台、没被设置面板或弹窗开关遮住。 */
function baseWatching(id: string, currentSessionId: string): boolean {
  if (currentSessionId !== id || !document.hasFocus()) return false
  const ui = useUIStore.getState()
  return !ui.settingsOpen && !ui.providerDialogOpen && !ui.projectDialogOpen && !ui.confirmDialog
}

/**
 * 用户是否正看着这个会话。
 * checkDom 为 true 时额外排除会话重命名等不经过 uiStore 的临时弹窗；
 * 在 store 订阅回调里调用要传 false，那时 React 还没重新渲染，DOM 类是旧的。
 */
export function isSessionWatched(id: string, checkDom = true): boolean {
  if (!baseWatching(id, useSessionStore.getState().currentSessionId)) return false
  return checkDom ? !document.querySelector('.dialog-overlay') : true
}

/** 任务完成时要不要记“未查看”：临时弹窗（如重命名）盖住时也当没看见。 */
function isWatching(id: string, currentSessionId: string): boolean {
  return baseWatching(id, currentSessionId) && !document.querySelector('.dialog-overlay')
}

export const useSessionStore = create<SessionState>((set, get) => ({
  sessions: [],
  currentSessionId: '',
  sessionNotices: {},
  memorySourceTarget: null,

  fetchSessions: async () => {
    const request = ++latestFetch
    const requestedAtRevision = runningRevision
    const data = await api.listSessions()
    if (request !== latestFetch) return
    const current = get().currentSessionId
    const currentSessionId = useNewSessionDraftStore.getState().active
      ? '' : data.sessions.some(session => session.id === current) ? current : data.sessions[0]?.id || ''
    const sessions = data.sessions.map(session => {
      let override = runningOverrides.get(session.id)
      // A response may predate a stream event received while it was in flight.
      // A request started after that event reads the committed backend state;
      // release its override so it cannot mask later runs on another client.
      if (override && override.revision <= requestedAtRevision) {
        runningOverrides.delete(session.id)
        override = undefined
      }
      const previous = get().sessions.find(item => item.id === session.id)
      return {
        ...session,
        // 本地刚对话过的时间不能被旧快照抹回去（刚发完消息时列表可能还没落库）。
        last_message_at: Math.max(session.last_message_at || 0, previous?.last_message_at || 0) || session.last_message_at,
        running: override === undefined ? session.running : override.running,
      }
    })
    const existingIds = new Set(sessions.map(session => session.id))
    for (const id of runningOverrides.keys()) if (!existingIds.has(id)) runningOverrides.delete(id)
    const sessionNotices = Object.fromEntries(Object.entries(get().sessionNotices)
      .filter(([id]) => existingIds.has(id) && !baseWatching(id, currentSessionId)))
    set({ sessions, currentSessionId, sessionNotices })
  },

  createSession: async (projectId, model) => {
    const { id } = await api.createSession(projectId, '新会话', model)
    // A list requested before creation cannot remove the newly selected session.
    ++latestFetch
    useNewSessionDraftStore.getState().finish()
    set((state) => ({
      currentSessionId: id,
      sessionNotices: withoutNotice(state.sessionNotices, id),
      sessions: [{ id, project_id: projectId, title: '新会话', created_at: Date.now() / 1000 }, ...state.sessions],
    }))
    void get().fetchSessions().catch(() => undefined)
    return id
  },

  startNewSession: (projectId) => {
    useNewSessionDraftStore.getState().open(projectId)
    set({ currentSessionId: '', memorySourceTarget: null })
  },
  switchSession: (id: string) => {
    useNewSessionDraftStore.getState().close()
    set(state => ({ currentSessionId: id, memorySourceTarget: null, sessionNotices: withoutNotice(state.sessionNotices, id) }))
  },
  navigateToMemorySource: (sessionId, messageId) => {
    useNewSessionDraftStore.getState().close()
    set(state => ({ currentSessionId: sessionId, memorySourceTarget: { sessionId, messageId }, sessionNotices: withoutNotice(state.sessionNotices, sessionId) }))
  },
  clearMemorySourceTarget: () => set({ memorySourceTarget: null }),

  deleteSession: async (id: string) => {
    await api.deleteSession(id)
    useComposerDraftStore.getState().clear(id)
    await get().fetchSessions()
  },

  archiveSession: async (id: string) => {
    await api.setSessionArchived(id, true)
    await get().fetchSessions()
  },

  restoreSession: async (id: string) => {
    await api.setSessionArchived(id, false)
    await get().fetchSessions()
  },

  moveSession: async (id: string, projectId: string) => {
    await api.moveSession(id, projectId)
    await get().fetchSessions()
  },

  updateSessionTitle: (id, title) => set({
    sessions: get().sessions.map((session) => session.id === id ? { ...session, title } : session),
  }),

  /**
   * 本地记一笔“刚对话过”。
   * 列表的 last_message_at 只在请求 /api/sessions 时更新，而流式对话要等到结束才刷新，
   * 于是刚开始对话的会话在“最近”里一直排不上去；这里在收到 user_message 时就地修正时间。
   */
  markSessionTalked: (id, at) => set(state => ({
    sessions: state.sessions.map(session => session.id === id ? { ...session, last_message_at: at ?? Date.now() / 1000 } : session),
  })),

  setSessionRunning: (id, running, outcome) => {
    runningOverrides.set(id, { running, revision: ++runningRevision })
    set(state => {
      const sessionNotices = running || isWatching(id, state.currentSessionId)
        ? withoutNotice(state.sessionNotices, id)
        : outcome ? { ...state.sessionNotices, [id]: outcome } : state.sessionNotices
      return {
        sessions: state.sessions.map(session => session.id === id ? { ...session, running } : session),
        sessionNotices,
      }
    })
  },

  dismissCurrentNotice: () => set(state => ({
    sessionNotices: withoutNotice(state.sessionNotices, state.currentSessionId),
  })),

  setSessions: (sessions, currentId) => {
    const currentSessionId = useNewSessionDraftStore.getState().active ? '' : currentId
    set(state => ({
      sessions: sessions.map(session => {
        const local = state.sessions.find(item => item.id === session.id)
        return {
          ...session,
          // 兜底：服务端快照还没有这条消息时，不要把它刚对话过的时间抹回旧值。
          last_message_at: Math.max(session.last_message_at || 0, local?.last_message_at || 0) || session.last_message_at,
          running: runningOverrides.get(session.id)?.running ?? session.running,
        }
      }),
      currentSessionId,
      sessionNotices: withoutNotice(state.sessionNotices, currentSessionId),
    }))
  },
}))

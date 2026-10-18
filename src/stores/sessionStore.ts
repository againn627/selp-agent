import { create } from 'zustand'
import type { Session } from '@/types'
import * as api from '@/services/api'

interface SessionState {
  sessions: Session[]
  currentSessionId: string
  memorySourceTarget: { sessionId: string; messageId: number } | null
  fetchSessions: () => Promise<void>
  createSession: (projectId: string) => Promise<string>
  switchSession: (id: string) => void
  navigateToMemorySource: (sessionId: string, messageId: number) => void
  clearMemorySourceTarget: () => void
  deleteSession: (id: string) => Promise<void>
  archiveSession: (id: string) => Promise<void>
  restoreSession: (id: string) => Promise<void>
  moveSession: (id: string, projectId: string) => Promise<void>
  updateSessionTitle: (id: string, title: string) => void
  setSessionRunning: (id: string, running: boolean) => void
  setSessions: (sessions: Session[], currentId: string) => void
}

export const useSessionStore = create<SessionState>((set, get) => ({
  sessions: [],
  currentSessionId: '',
  memorySourceTarget: null,

  fetchSessions: async () => {
    const data = await api.listSessions()
    const current = get().currentSessionId
    set({
      sessions: data.sessions,
      currentSessionId: data.sessions.some((session) => session.id === current)
        ? current
        : data.sessions[0]?.id || '',
    })
  },

  createSession: async (projectId) => {
    const { id } = await api.createSession(projectId, '新会话')
    await get().fetchSessions()
    set({ currentSessionId: id })
    return id
  },

  switchSession: (id: string) => set({ currentSessionId: id, memorySourceTarget: null }),
  navigateToMemorySource: (sessionId, messageId) => set({ currentSessionId: sessionId, memorySourceTarget: { sessionId, messageId } }),
  clearMemorySourceTarget: () => set({ memorySourceTarget: null }),

  deleteSession: async (id: string) => {
    await api.deleteSession(id)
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

  setSessionRunning: (id, running) => set({
    sessions: get().sessions.map((session) => session.id === id ? { ...session, running } : session),
  }),

  setSessions: (sessions, currentId) => set({ sessions, currentSessionId: currentId }),
}))

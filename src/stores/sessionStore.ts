import { create } from 'zustand'
import type { Session } from '@/types'
import * as api from '@/services/api'

interface SessionState {
  sessions: Session[]
  currentSessionId: string
  fetchSessions: () => Promise<void>
  createSession: () => Promise<string>
  switchSession: (id: string) => Promise<void>
  deleteSession: (id: string) => Promise<void>
  updateSessionTitle: (id: string, title: string) => void
  setSessions: (sessions: Session[], currentId: string) => void
}

export const useSessionStore = create<SessionState>((set, get) => ({
  sessions: [],
  currentSessionId: '',

  fetchSessions: async () => {
    const data = await api.listSessions()
    set({ sessions: data.sessions, currentSessionId: data.current_session_id })
  },

  createSession: async () => {
    const { id } = await api.createSession('新会话')
    await get().fetchSessions()
    set({ currentSessionId: id })
    return id
  },

  switchSession: async (id: string) => {
    await api.switchSession(id)
    set({ currentSessionId: id })
    await get().fetchSessions()
  },

  deleteSession: async (id: string) => {
    const result = await api.deleteSession(id)
    set({ sessions: result.sessions, currentSessionId: result.current_session_id })
  },

  updateSessionTitle: (id, title) => set({
    sessions: get().sessions.map((session) => session.id === id ? { ...session, title } : session),
  }),

  setSessions: (sessions, currentId) => set({ sessions, currentSessionId: currentId }),
}))

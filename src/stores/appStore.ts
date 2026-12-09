import { create } from 'zustand'
import type { ProviderConfig, ActiveModel, CodeBuddyCatalogModel, ProjectConfig, AppConfig, Skill, AppStatus } from '@/types'
import * as api from '@/services/api'
import { useSessionStore } from './sessionStore'
import { useChatStore } from './chatStore'
import { useNewSessionDraftStore } from './newSessionDraftStore'

const sessionModelVersions = new Map<string, number>()
const sessionModelWrites = new Map<string, Promise<unknown>>()

const catalogVersions = new Map<string, number>()

interface AppDataState {
  providers: ProviderConfig[]
  sessionModels: Record<string, ActiveModel | null>
  fetchSessionModel: (sessionId: string) => Promise<void>
  activeModel: ActiveModel | null
  codeBuddyModels: Record<string, CodeBuddyCatalogModel[]>
  projects: ProjectConfig[]
  currentProjectHashId: string
  config: AppConfig | null
  skills: Skill[]
  status: AppStatus | null

  fetchProviders: () => Promise<void>
  fetchCodeBuddyModels: (providerId: string) => Promise<void>
  clearCodeBuddyModels: (providerId: string) => void
  fetchProjects: () => Promise<void>
  fetchConfig: () => Promise<void>
  fetchSkills: () => Promise<void>
  fetchStatus: () => Promise<void>
  fetchAll: () => Promise<void>
  switchModel: (providerId: string, modelId: string, reasoningEffort?: string, sessionId?: string) => Promise<void>
  selectProject: (hashId: string) => void
  setProjectEnabled: (hashId: string, enabled: boolean) => Promise<void>
  reorderProjects: (projectIds: string[]) => Promise<void>
  saveAppConfig: (config: Partial<AppConfig>) => Promise<void>
}

export const useAppStore = create<AppDataState>((set, get) => ({
  providers: [],
  activeModel: null,
  sessionModels: {},
  codeBuddyModels: {},
  projects: [],
  currentProjectHashId: '',
  config: null,
  skills: [],
  status: null,

  fetchProviders: async () => {
    const data = await api.listProviders()
    const ids = new Set(data.providers.filter(p => p.type === 'codebuddy').map(p => p.id))
    set(state => ({ providers: data.providers, activeModel: data.active,
      codeBuddyModels: Object.fromEntries(Object.entries(state.codeBuddyModels).filter(([id]) => ids.has(id))),
    }))
  },

  fetchCodeBuddyModels: async (providerId) => {
    const version = (catalogVersions.get(providerId) || 0) + 1
    catalogVersions.set(providerId, version)
    try {
      const data = await api.listCodeBuddyModels(providerId)
      if (catalogVersions.get(providerId) === version
        && get().providers.some(p => p.id === providerId && p.type === 'codebuddy')) {
        set(state => ({ codeBuddyModels: { ...state.codeBuddyModels, [providerId]: data.models } }))
      }
    } catch (error) {
      if (catalogVersions.get(providerId) === version) get().clearCodeBuddyModels(providerId)
      throw error
    }
  },
  clearCodeBuddyModels: (providerId) => {
    catalogVersions.set(providerId, (catalogVersions.get(providerId) || 0) + 1)
    set(state => {
      const next = { ...state.codeBuddyModels }
      delete next[providerId]
      return { codeBuddyModels: next }
    })
  },

  fetchProjects: async () => {
    const data = await api.listProjects()
    const current = get().currentProjectHashId
    const visibleProjectId = data.projects.find((project) => project.enabled)?.hash_id || ''
    const fallback = visibleProjectId || 'default'
    const draft = useNewSessionDraftStore.getState()
    if (draft.active && !data.projects.some((project) => project.hash_id === draft.projectId && project.enabled)) {
      draft.setProject(visibleProjectId)
    }
    set({
      projects: data.projects,
      currentProjectHashId: draft.active ? useNewSessionDraftStore.getState().projectId
        : data.projects.some((project) => project.hash_id === current && project.enabled) ? current : fallback,
    })
  },

  fetchConfig: async () => {
    const cfg = await api.getConfig()
    set({ config: cfg })
  },

  fetchSkills: async () => {
    const data = await api.listSkills()
    set({ skills: data.skills })
  },

  fetchStatus: async () => {
    const status = await api.getStatus()
    set({ status })
  },

  fetchAll: async () => {
    await Promise.all([
      get().fetchProviders(),
      get().fetchProjects(),
      get().fetchConfig(),
      get().fetchSkills(),
      get().fetchStatus(),
    ])
  },

  fetchSessionModel: async (sessionId) => {
    const pending = sessionModelWrites.get(sessionId)
    if (pending) await pending.catch(() => undefined)
    const version = (sessionModelVersions.get(sessionId) || 0) + 1
    sessionModelVersions.set(sessionId, version)
    const data = await api.getSessionModel(sessionId)
    if (sessionModelVersions.get(sessionId) === version) {
      set(state => ({ sessionModels: { ...state.sessionModels, [sessionId]: data.model } }))
    }
  },

  switchModel: async (providerId, modelId, reasoningEffort = 'high', sessionId) => {
    const model = { provider_id: providerId, model_id: modelId, reasoning_effort: reasoningEffort }
    if (sessionId) {
      const version = (sessionModelVersions.get(sessionId) || 0) + 1
      sessionModelVersions.set(sessionId, version)
      const request = api.setSessionModel(sessionId, model)
      sessionModelWrites.set(sessionId, request)
      try {
        const data = await request
        if (sessionModelVersions.get(sessionId) === version) {
          set(state => ({ sessionModels: { ...state.sessionModels, [sessionId]: data.model } }))
        }
      } finally {
        if (sessionModelWrites.get(sessionId) === request) sessionModelWrites.delete(sessionId)
      }
    } else {
      await api.switchModel(providerId, modelId, reasoningEffort)
      set({ activeModel: model })
      await get().fetchStatus()
    }
  },

  selectProject: (hashId: string) => set({ currentProjectHashId: hashId }),

  setProjectEnabled: async (hashId: string, enabled: boolean) => {
    await api.setProjectEnabled(hashId, enabled)
    await get().fetchProjects()
    await useSessionStore.getState().fetchSessions()
    if (useNewSessionDraftStore.getState().active) return
    const visible = new Set(get().projects.filter((project) => project.enabled).map((project) => project.hash_id))
    const sessionState = useSessionStore.getState()
    const current = sessionState.sessions.find((session) => session.id === sessionState.currentSessionId)
    if (!current || !visible.has(current.project_id)) {
      const next = sessionState.sessions.find((session) => visible.has(session.project_id))
      sessionState.setSessions(sessionState.sessions, next?.id || '')
      if (next) await useChatStore.getState().loadMessages(next.id)
      else useChatStore.getState().clearBubbles()
    }
  },

  reorderProjects: async (projectIds: string[]) => {
    const previous = get().projects
    const projectsById = new Map(previous.map((project) => [project.hash_id, project]))
    const reordered = projectIds.map((id) => projectsById.get(id)).filter((project) => project !== undefined)
    if (reordered.length !== previous.length) return

    set({ projects: reordered })
    try {
      await api.reorderProjects(projectIds)
    } catch (error) {
      set({ projects: previous })
      throw error
    }
  },

  saveAppConfig: async (config: Partial<AppConfig>) => {
    await api.saveConfig(config)
    await get().fetchConfig()
  },
}))

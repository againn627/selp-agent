import { create } from 'zustand'
import type { ModelConfig, ProjectConfig, AppConfig, Skill, AppStatus } from '@/types'
import * as api from '@/services/api'
import { useSessionStore } from './sessionStore'
import { useChatStore } from './chatStore'

interface AppDataState {
  models: ModelConfig[]
  activeModelId: string
  projects: ProjectConfig[]
  currentProjectHashId: string
  config: AppConfig | null
  skills: Skill[]
  status: AppStatus | null

  fetchModels: () => Promise<void>
  fetchProjects: () => Promise<void>
  fetchConfig: () => Promise<void>
  fetchSkills: () => Promise<void>
  fetchStatus: () => Promise<void>
  fetchAll: () => Promise<void>
  switchModel: (modelId: string) => Promise<void>
  selectProject: (hashId: string) => void
  setProjectEnabled: (hashId: string, enabled: boolean) => Promise<void>
  reorderProjects: (projectIds: string[]) => Promise<void>
  saveAppConfig: (config: Partial<AppConfig>) => Promise<void>
}

export const useAppStore = create<AppDataState>((set, get) => ({
  models: [],
  activeModelId: '',
  projects: [],
  currentProjectHashId: '',
  config: null,
  skills: [],
  status: null,

  fetchModels: async () => {
    const data = await api.listModels()
    const active = await api.getActiveModel()
    set({ models: data.models, activeModelId: active?.id || '' })
  },

  fetchProjects: async () => {
    const data = await api.listProjects()
    const current = get().currentProjectHashId
    const fallback = data.projects.find((project) => project.enabled)?.hash_id || 'default'
    set({
      projects: data.projects,
      currentProjectHashId: data.projects.some((project) => project.hash_id === current && project.enabled) ? current : fallback,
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
      get().fetchModels(),
      get().fetchProjects(),
      get().fetchConfig(),
      get().fetchSkills(),
      get().fetchStatus(),
    ])
  },

  switchModel: async (modelId: string) => {
    await api.switchModel(modelId)
    set({ activeModelId: modelId })
    await get().fetchStatus()
  },

  selectProject: (hashId: string) => set({ currentProjectHashId: hashId }),

  setProjectEnabled: async (hashId: string, enabled: boolean) => {
    await api.setProjectEnabled(hashId, enabled)
    await get().fetchProjects()
    await useSessionStore.getState().fetchSessions()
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

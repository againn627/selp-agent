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
  switchProject: (hashId: string) => Promise<void>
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
    set({ projects: data.projects, currentProjectHashId: data.current })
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

  switchProject: async (hashId: string) => {
    await api.switchProject(hashId)
    set({ currentProjectHashId: hashId })
    // 切换项目后刷新会话和聊天
    await useSessionStore.getState().fetchSessions()
    const sid = useSessionStore.getState().currentSessionId
    if (sid) await useChatStore.getState().loadMessages(sid)
    await get().fetchStatus()
    await get().fetchConfig()
  },

  saveAppConfig: async (config: Partial<AppConfig>) => {
    await api.saveConfig(config)
    await get().fetchConfig()
  },
}))

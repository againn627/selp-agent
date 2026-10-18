import { create } from 'zustand'
export type SettingsTab = 'providers' | 'projects' | 'memory' | 'skills' | 'general' | 'runtime'

interface ConfirmConfig {
  message: string
  confirmText?: string
  cancelText?: string
  danger?: boolean
  onConfirm: () => void
}

export interface NoticeConfig {
  id: number
  message: string
  tone: 'info' | 'error'
}

interface UIState {
  // 设置面板
  settingsOpen: boolean
  settingsTab: SettingsTab
  openSettings: (tab?: SettingsTab) => void
  closeSettings: () => void
  setSettingsTab: (tab: SettingsTab) => void
  memoryActivityOpen: boolean
  memoryActivityJobId: string | null
  openMemoryActivity: (jobId?: string) => void
  closeMemoryActivity: () => void

  // 提供商弹窗
  providerDialogOpen: boolean
  editingProviderId: string | null
  openProviderDialog: (providerId?: string) => void
  closeProviderDialog: () => void

  // 项目弹窗
  projectDialogOpen: boolean
  editingProjectHashId: string | null
  openProjectDialog: (hashId?: string) => void
  closeProjectDialog: () => void

  // 确认弹窗
  confirmDialog: ConfirmConfig | null
  showConfirm: (config: ConfirmConfig) => void
  closeConfirm: () => void

  // 通用短提示
  notice: NoticeConfig | null
  showNotice: (message: string, tone?: NoticeConfig['tone']) => void
  clearNotice: (id?: number) => void

  // 侧边栏
  sidebarCollapsed: boolean
  toggleSidebar: () => void

  // 模型选择下拉
  modelSelectorOpen: boolean
  toggleModelSelector: () => void
  closeModelSelector: () => void
}

export const useUIStore = create<UIState>((set) => ({
  settingsOpen: false,
  settingsTab: 'providers',
  openSettings: (tab) => set({ settingsOpen: true, settingsTab: tab || 'providers' }),
  closeSettings: () => set({ settingsOpen: false }),
  setSettingsTab: (tab) => set({ settingsTab: tab }),
  memoryActivityOpen: false,
  memoryActivityJobId: null,
  openMemoryActivity: (jobId) => set({ memoryActivityOpen: true, memoryActivityJobId: jobId || null }),
  closeMemoryActivity: () => set({ memoryActivityOpen: false, memoryActivityJobId: null }),

  providerDialogOpen: false,
  editingProviderId: null,
  openProviderDialog: (providerId) => set({ providerDialogOpen: true, editingProviderId: providerId || null }),
  closeProviderDialog: () => set({ providerDialogOpen: false, editingProviderId: null }),

  projectDialogOpen: false,
  editingProjectHashId: null,
  openProjectDialog: (hashId) => set({ projectDialogOpen: true, editingProjectHashId: hashId || null }),
  closeProjectDialog: () => set({ projectDialogOpen: false, editingProjectHashId: null }),

  confirmDialog: null,
  showConfirm: (config) => set({ confirmDialog: config }),
  closeConfirm: () => set({ confirmDialog: null }),

  notice: null,
  showNotice: (message, tone = 'info') => set({ notice: { id: Date.now(), message, tone } }),
  clearNotice: (id) => set((state) => (!id || state.notice?.id === id ? { notice: null } : state)),

  sidebarCollapsed: false,
  toggleSidebar: () => set((s) => ({ sidebarCollapsed: !s.sidebarCollapsed })),

  modelSelectorOpen: false,
  toggleModelSelector: () => set((s) => ({ modelSelectorOpen: !s.modelSelectorOpen })),
  closeModelSelector: () => set({ modelSelectorOpen: false }),
}))

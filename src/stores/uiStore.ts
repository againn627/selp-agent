import { create } from 'zustand'
import type { SearchHit } from '@/services/api'
export type SettingsTab = 'providers' | 'projects' | 'archived' | 'memory' | 'skills' | 'general' | 'runtime' | 'credentials' | 'speech' | 'remote' | 'usage'
export type MemorySection = 'content' | 'activity'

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
  memorySection: MemorySection
  memoryActivityJobId: string | null
  openSettings: (tab?: SettingsTab) => void
  closeSettings: () => void
  setSettingsTab: (tab: SettingsTab) => void
  setMemorySection: (section: MemorySection) => void
  openMemoryActivity: (jobId?: string) => void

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

  // 全局搜索浮层
  searchOpen: boolean
  openSearch: () => void
  closeSearch: () => void
  /** 待跳转的命中：搜索浮层关掉后由 ChatPanel 消费并清空。 */
  searchTarget: { sessionId: string; messageId: number; terms: string[]; hits: SearchHit[] } | null
  setSearchTarget: (target: UIState['searchTarget']) => void
  clearSearchTarget: () => void
}

export const useUIStore = create<UIState>((set) => ({
  settingsOpen: false,
  settingsTab: 'projects',
  memorySection: 'content',
  memoryActivityJobId: null,
  openSettings: (tab) => set({ settingsOpen: true, settingsTab: tab || 'projects', memorySection: 'content', memoryActivityJobId: null }),
  closeSettings: () => set({ settingsOpen: false }),
  setSettingsTab: (tab) => set({ settingsTab: tab, memorySection: 'content', memoryActivityJobId: null }),
  setMemorySection: (section) => set({ memorySection: section }),
  openMemoryActivity: (jobId) => set({ settingsOpen: true, settingsTab: 'memory', memorySection: 'activity', memoryActivityJobId: jobId || null }),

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

  searchOpen: false,
  openSearch: () => set({ searchOpen: true }),
  closeSearch: () => set({ searchOpen: false }),
  searchTarget: null,
  setSearchTarget: (target) => set({ searchTarget: target }),
  clearSearchTarget: () => set({ searchTarget: null }),
}))

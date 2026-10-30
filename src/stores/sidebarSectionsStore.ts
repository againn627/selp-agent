import { create } from 'zustand'
import { persist } from 'zustand/middleware'

/** 侧栏分区（最近 / 项目）的折叠状态和“最近”列表高度，只存这几件事。 */
interface SidebarSectionsState {
  recentCollapsed: boolean
  projectsCollapsed: boolean
  /** “最近”列表高度（px），0 表示用默认高度（刚好显示 5 条）。 */
  recentHeight: number
  setRecentCollapsed: (collapsed: boolean) => void
  setProjectsCollapsed: (collapsed: boolean) => void
  setRecentHeight: (height: number) => void
}

export const useSidebarSectionsStore = create<SidebarSectionsState>()(persist((set) => ({
  recentCollapsed: false,
  projectsCollapsed: false,
  recentHeight: 0,
  setRecentCollapsed: (recentCollapsed) => set({ recentCollapsed }),
  setProjectsCollapsed: (projectsCollapsed) => set({ projectsCollapsed }),
  setRecentHeight: (recentHeight) => set({ recentHeight }),
}), { name: 'selp-sidebar-sections-v1' }))

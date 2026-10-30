import { create } from 'zustand'
import type { BackgroundConfig } from '@/types'

export const DEFAULT_BACKGROUND: BackgroundConfig = { name: '', scrim: 45, blur: 16 }

interface BackgroundState {
  /** 当前生效的配置。 */
  background: BackgroundConfig
  /** selp-bg:// 地址；只有选了图才有值。 */
  url: string
  apply: (background?: BackgroundConfig) => void
}

/**
 * 背景图只影响观感，放在独立的轻量 store 里，
 * 避免调遮罩浓度时把 appStore 整棵子树（会话、项目、技能）都带动重渲染。
 */
export const useBackgroundStore = create<BackgroundState>((set) => ({
  background: DEFAULT_BACKGROUND,
  url: '',
  apply: (background) => {
    const next = background ?? DEFAULT_BACKGROUND
    const url = next.name ? `selp-bg://bg/${encodeURIComponent(next.name)}` : ''
    set({ background: next, url })
  },
}))

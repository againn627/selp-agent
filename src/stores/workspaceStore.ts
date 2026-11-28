import { create } from 'zustand'
import { useSessionStore } from './sessionStore'
import { useAppStore } from './appStore'
import type { BrowserState } from '@/types'
import { workspaceTarget } from '../../shared/fileTargets'
export { workspaceTarget } from '../../shared/fileTargets'

export interface WorkspaceTab {
  id: string
  kind: 'web' | 'file'
  target: string
  title: string
  line?: number
  jumpVersion: number
}

interface WorkspaceState {
  tabs: WorkspaceTab[]
  activeId: string | null
  visible: boolean
  open: (target: string) => void
  syncBrowser: (state: BrowserState) => void
  close: (id: string) => void
  show: () => void
  hide: () => void
  rename: (id: string, title: string) => void
  select: (id: string) => void
}

export const useWorkspaceStore = create<WorkspaceState>((set) => ({
  tabs: [],
  activeId: null,
  visible: false,
  open: (raw) => {
    const parsed = workspaceTarget(raw)
    if (!parsed) return
    if (parsed.kind === 'web') {
      const sessionId = useSessionStore.getState().currentSessionId || ''
      const projectId = useAppStore.getState().currentProjectHashId || 'default'
      if (window.electronAPI) {
        void window.electronAPI.browserCommand('tabs', {action:'create',url:parsed.target}, projectId, sessionId)
          .catch(error=>{console.error(error)})
        return
      }
    }
    set((state) => {
      const existing = state.tabs.find((tab) => tab.kind === parsed.kind && tab.target === parsed.target)
      if (existing) return {
        tabs: state.tabs.map((tab) => tab.id === existing.id ? { ...tab, line: parsed.line, jumpVersion: tab.jumpVersion + 1 } : tab),
        activeId: existing.id,
        visible: true,
      }
      const title = parsed.kind === 'file'
        ? parsed.target.split(/[\\/]/).filter(Boolean).pop() || parsed.target
        : new URL(parsed.target).hostname
      const tab: WorkspaceTab = { id: crypto.randomUUID(), ...parsed, title, jumpVersion: 1 }
      return { tabs: [...state.tabs, tab], activeId: tab.id, visible: true }
    })
  },
  syncBrowser: (browser) => set(state => {
    const webTabs: WorkspaceTab[] = browser.tabs.map(tab=>({id:tab.id,kind:'web',target:tab.url,title:tab.title,jumpVersion:0}))
    const files = state.tabs.filter(tab=>tab.kind==='file')
    const currentSession = useSessionStore.getState().currentSessionId || ''
    const active = browser.tabs.find(tab=>tab.id===browser.activeId)
    const show = !!active && active.sessionId === currentSession
    const newTab = webTabs.some(tab=>!state.tabs.some(existing=>existing.id===tab.id))
    const sessionTabs = browser.tabs.filter(tab=>tab.sessionId===currentSession)
    const existingActive = files.some(tab=>tab.id===state.activeId) || sessionTabs.some(tab=>tab.id===state.activeId)
    // 浏览器按会话并行：当前会话在用就展开面板，但不抢已选中的标签。
    const runningHere = !!currentSession && browser.activeSessions.includes(currentSession)
    const activeId = show && newTab ? browser.activeId : existingActive ? state.activeId : sessionTabs[0]?.id || files[0]?.id || null
    return {tabs:[...files,...webTabs], activeId, visible: state.visible || show && (newTab || runningHere)}
  }),
  close: (id) => set((state) => {
    const index = state.tabs.findIndex((tab) => tab.id === id)
    if (index < 0) return state
    if (state.tabs[index].kind === 'web' && window.electronAPI) {
      const tab = state.tabs[index]
      void window.electronAPI.browserCommand('tabs',{action:'close',tab_id:tab.id},useAppStore.getState().currentProjectHashId||'default',useSessionStore.getState().currentSessionId||'').catch(console.error)
    }
    const tabs = state.tabs.filter((tab) => tab.id !== id)
    const activeId = state.activeId === id ? tabs[Math.min(index, tabs.length - 1)]?.id || null : state.activeId
    return { tabs, activeId, visible: tabs.length > 0 && state.visible }
  }),
  show: () => set({ visible: true }),
  hide: () => set({ visible: false }),
  rename: (id, title) => set((state) => ({ tabs: state.tabs.map((tab) => tab.id === id ? { ...tab, title } : tab) })),
  select: (id) => set({ activeId: id, visible: true }),
}))

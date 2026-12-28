import { create } from 'zustand'
import { useBrowserStore } from './browserStore'
import { useUIStore } from './uiStore'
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
  reloadVersion?: number
  sourceMode?: boolean
}

interface WorkspaceState {
  tabs: WorkspaceTab[]
  activeId: string | null
  visible: boolean
  open: (target: string, sourceMode?: boolean) => void
  refreshFile: (id: string) => void
  syncBrowser: (state: BrowserState) => void
  close: (id: string) => void
  closeMany: (ids: string[]) => Promise<void>
  show: () => void
  hide: () => void
  rename: (id: string, title: string) => void
  select: (id: string) => void
}

export const useWorkspaceStore = create<WorkspaceState>((set, get) => ({
  tabs: [],
  activeId: null,
  visible: false,
  open: (raw, sourceMode) => {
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
        tabs: state.tabs.map((tab) => tab.id === existing.id ? { ...tab, line: parsed.line, sourceMode, jumpVersion: tab.jumpVersion + 1 } : tab),
        activeId: existing.id,
        visible: true,
      }
      const title = parsed.kind === 'file'
        ? parsed.target.split(/[\\/]/).filter(Boolean).pop() || parsed.target
        : new URL(parsed.target).hostname
      const tab: WorkspaceTab = { id: crypto.randomUUID(), ...parsed, title, sourceMode, jumpVersion: 1 }
      return { tabs: [...state.tabs, tab], activeId: tab.id, visible: true }
    })
  },
  refreshFile: (id) => set(state => {
    const target = state.tabs.find(tab => tab.id === id && tab.kind === 'file')
    if (!target) return state
    return {
      activeId: id,
      tabs: state.tabs.map(tab => tab === target ? { ...tab, reloadVersion: (tab.reloadVersion ?? 0) + 1 } : tab),
    }
  }),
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
  close: (id) => { void get().closeMany([id]).catch(error => useUIStore.getState().showNotice(String(error), 'error')) },
  closeMany: async (ids) => {
    const projectId = useAppStore.getState().currentProjectHashId || 'default'
    const sessionId = useSessionStore.getState().currentSessionId || ''
    const owned = new Set(useBrowserStore.getState().tabs
      .filter(tab => tab.projectId === projectId && tab.sessionId === sessionId).map(tab => tab.id))
    const before = get()
    const visibleTabs = before.tabs.filter(tab => tab.kind === 'file' || owned.has(tab.id))
    const requested = new Set(ids)
    const targets = visibleTabs.filter(tab => requested.has(tab.id))
    if (!targets.length) return
    const closed = new Set<string>()
    const failed: string[] = []
    for (const tab of targets) {
      try {
        if (tab.kind === 'web' && window.electronAPI) {
          await window.electronAPI.browserCommand('tabs', { action: 'close', tab_id: tab.id }, projectId, sessionId)
        }
        closed.add(tab.id)
      } catch { failed.push(tab.title) }
    }
    set(state => {
      const tabs = state.tabs.filter(tab => !closed.has(tab.id))
      const currentProject = useAppStore.getState().currentProjectHashId || 'default'
      const currentSession = useSessionStore.getState().currentSessionId || ''
      const currentOwned = new Set(useBrowserStore.getState().tabs
        .filter(tab => tab.projectId === currentProject && tab.sessionId === currentSession).map(tab => tab.id))
      const remaining = tabs.filter(tab => tab.kind === 'file' || currentOwned.has(tab.id))
      const previousIndex = Math.max(0, visibleTabs.findIndex(tab => tab.id === before.activeId))
      const activeId = remaining.some(tab => tab.id === state.activeId) ? state.activeId
        : remaining[Math.min(previousIndex, remaining.length - 1)]?.id || null
      return { tabs, activeId, visible: state.visible && remaining.length > 0 }
    })
    if (failed.length) throw new Error(`无法关闭页签：${failed.join('、')}`)
  },
  show: () => set({ visible: true }),
  hide: () => set({ visible: false }),
  rename: (id, title) => set((state) => ({ tabs: state.tabs.map((tab) => tab.id === id ? { ...tab, title } : tab) })),
  select: (id) => set({ activeId: id, visible: true }),
}))

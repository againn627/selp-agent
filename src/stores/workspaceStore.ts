import { create } from 'zustand'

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
  close: (id: string) => void
  show: () => void
  hide: () => void
  rename: (id: string, title: string) => void
  select: (id: string) => void
}

function referenceLine(fragment: string): number | undefined {
  const match = /^#L([1-9]\d*)$/i.exec(fragment)
  if (!match) return undefined
  const line = Number(match[1])
  return Number.isSafeInteger(line) ? line : undefined
}

export function workspaceTarget(raw: string): { kind: WorkspaceTab['kind']; target: string; line?: number } | null {
  let value = raw.trim()
  if (/^[a-z]:(?:[\\/]|%5c|%2f)/i.test(value)) {
    try { value = decodeURIComponent(value) } catch { /* Keep the original path. */ }
  }
  if (/^[a-z]:[\\/]/i.test(value)) {
    const fragment = /#L[1-9]\d*$/i.exec(value)?.[0] || ''
    return { kind: 'file', target: value.slice(0, value.length - fragment.length).replace(/\//g, '\\'), line: referenceLine(fragment) }
  }
  try {
    const url = new URL(value)
    if (url.protocol === 'http:' || url.protocol === 'https:') return { kind: 'web', target: url.href }
    if (url.protocol === 'file:') {
      const pathname = decodeURIComponent(url.pathname)
      if (/^\/[a-z]:\//i.test(pathname)) return { kind: 'file', target: pathname.slice(1).replace(/\//g, '\\'), line: referenceLine(url.hash) }
    }
  } catch { /* Ignore unsupported relative links. */ }
  return null
}

export const useWorkspaceStore = create<WorkspaceState>((set) => ({
  tabs: [],
  activeId: null,
  visible: false,
  open: (raw) => {
    const parsed = workspaceTarget(raw)
    if (!parsed) return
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
  close: (id) => set((state) => {
    const index = state.tabs.findIndex((tab) => tab.id === id)
    if (index < 0) return state
    const tabs = state.tabs.filter((tab) => tab.id !== id)
    const activeId = state.activeId === id ? tabs[Math.min(index, tabs.length - 1)]?.id || null : state.activeId
    return { tabs, activeId, visible: tabs.length > 0 && state.visible }
  }),
  show: () => set({ visible: true }),
  hide: () => set({ visible: false }),
  rename: (id, title) => set((state) => ({ tabs: state.tabs.map((tab) => tab.id === id ? { ...tab, title } : tab) })),
  select: (id) => set({ activeId: id, visible: true }),
}))

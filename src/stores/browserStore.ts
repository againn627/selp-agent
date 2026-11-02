import { create } from 'zustand'
import type { BrowserState } from '@/types'

export const useBrowserStore = create<BrowserState>(() => ({ tabs: [], activeId: '', paused: false, pausedSession: '', activeSessions: [], status: '' }))

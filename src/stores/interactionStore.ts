import { create } from 'zustand'
import * as api from '@/services/api'
import { isSessionWatched, useSessionStore } from './sessionStore'

/** 每个会话里“等用户填写”的请求条数。 */
interface InteractionState {
  pending: Record<string, number>
  /** 总数，任务栏角标直接用它。 */
  total: number
  refresh: () => Promise<void>
}

// 已经提示过的请求 id：只在第一次出现时弹系统通知，轮询不会反复弹。
const notified = new Set<string>()
let seeded = false

function notifyNew(request: api.PendingInteraction): void {
  if (notified.has(request.id)) return
  notified.add(request.id)
  if (isSessionWatched(request.session_id)) return
  const session = useSessionStore.getState().sessions.find((item) => item.id === request.session_id)
  window.electronAPI?.notifyInputRequired(request.session_id, request.title, session?.title || '')
}

export const useInteractionStore = create<InteractionState>((set, get) => ({
  pending: {},
  total: 0,
  refresh: async () => {
    const { requests } = await api.listPendingInteractions()
    const pending: Record<string, number> = {}
    for (const request of requests) pending[request.session_id] = (pending[request.session_id] || 0) + 1
    const current = get()
    if (current.total !== requests.length
      || Object.keys(current.pending).length !== Object.keys(pending).length
      || Object.entries(pending).some(([id, count]) => current.pending[id] !== count)) {
      set({ pending, total: requests.length })
    }
    // 首次只登记、不提示：别把启动前就在等的请求当成新消息弹一遍。
    const first = !seeded
    for (const request of requests) {
      if (first) notified.add(request.id)
      else notifyNew(request)
    }
    const alive = new Set(requests.map((request) => request.id))
    for (const id of notified) if (!alive.has(id)) notified.delete(id)
    seeded = true
  },
}))

/**
 * 轮询等待填写的请求：侧栏标记、任务栏角标和系统通知都靠它。
 * 返回停止函数。
 */
export function watchPendingInteractions(): () => void {
  const { refresh } = useInteractionStore.getState()
  const run = () => { void refresh().catch(() => undefined) }
  run()
  const interval = window.setInterval(run, 3000)
  // 一轮对话里 interaction_updated 会连着发好几次，合并成一次请求。
  let timer = 0
  const onUpdate = () => {
    if (timer) return
    timer = window.setTimeout(() => { timer = 0; run() }, 300)
  }
  window.addEventListener('selp-interactions', onUpdate)
  return () => {
    window.clearInterval(interval)
    if (timer) window.clearTimeout(timer)
    window.removeEventListener('selp-interactions', onUpdate)
  }
}

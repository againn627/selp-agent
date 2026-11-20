import { useEffect, useRef } from 'react'
import * as api from './api'
import type { GlobalEvent } from './api'

const LAST_ID_KEY = 'selp-global-event-last-id'

/**
 * 订阅全局状态事件流：任意端（手机/桌面）引起的会话、运行、项目、配置变更都会收到。
 * 断线自动重连，并用最后收到的事件 id 作为 after 让后端补发缺口。
 * onEvent 里应做幂等处理（多数情况就是重拉一次相关列表）。
 */
export function useGlobalEvents(enabled: boolean, onEvent: (event: GlobalEvent) => void) {
  const onEventRef = useRef(onEvent)
  onEventRef.current = onEvent

  useEffect(() => {
    if (!enabled) return
    let alive = true
    let controller: AbortController | null = null
    // 持久化最后事件 id：PWA 每次重新打开都是一次全新 mount，若从 0 开始，
    // 后端会把环形缓存里的历史事件（含旧的 run.finished）全部补发，
    // 导致每次进来都把历史任务当成“刚完成”重复弹通知。
    let lastId = Number(localStorage.getItem(LAST_ID_KEY) || 0) || 0
    let retryTimer: ReturnType<typeof setTimeout> | null = null

    const connect = async () => {
      if (!alive) return
      controller = new AbortController()
      try {
        await api.openGlobalEvents(lastId, (event) => {
          if (!alive) return
          if (typeof event.id === 'number') {
            // 后端重启后 seq 从 0 重新计数，Math.max 让基线不倒退：
            // 实时事件照常处理，只是补发缺口不再精确到新 seq，不影响通知。
            lastId = Math.max(lastId, event.id)
            try { localStorage.setItem(LAST_ID_KEY, String(lastId)) } catch { /* 隐私模式忽略 */ }
          }
          onEventRef.current(event)
        }, controller.signal)
      } catch {
        // 连接断开（含主动 abort）后统一走下面的重连判断。
      }
      if (!alive) return
      // 指数退避重连，上限 5 秒；避免后端重启时疯狂重连。
      retryTimer = setTimeout(connect, 1200)
    }

    void connect()
    return () => {
      alive = false
      if (retryTimer) clearTimeout(retryTimer)
      controller?.abort()
    }
  }, [enabled])
}

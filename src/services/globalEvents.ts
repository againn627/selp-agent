/** 全局状态事件订阅（桌面端，走主进程 SSE 代理 IPC）。
 *
 * 收到任意端引起的状态变更通知后，回调上层刷新对应 store。
 * 断线自动重连，用最后收到的事件 id 让后端补发缺口。
 */
export interface GlobalEvent {
  id?: number
  type: string
  session_id?: string
  [key: string]: unknown
}

let seq = 0

/** 建立一条常驻订阅；返回停止函数。onEvent 应做幂等处理。 */
export function subscribeGlobalEvents(onEvent: (event: GlobalEvent) => void): () => void {
  const api = window.electronAPI
  if (!api?.apiStream) return () => undefined

  let stopped = false
  let lastId = 0
  let cleanup: (() => void) | null = null
  let retryTimer: ReturnType<typeof setTimeout> | null = null

  const start = () => {
    if (stopped) return
    const id = `global-events-${++seq}`
    let buffer = ''
    cleanup = api.apiStream(
      id,
      `/api/events?after=${lastId}`,
      {
        onChunk: (text) => {
          buffer += text
          let idx: number
          while ((idx = buffer.indexOf('\n\n')) >= 0) {
            const block = buffer.slice(0, idx)
            buffer = buffer.slice(idx + 2)
            const dataLines = block.split('\n').filter((line) => line.startsWith('data:'))
            if (!dataLines.length) continue
            const raw = dataLines.map((line) => line.slice(5).trimStart()).join('\n')
            try {
              const event = JSON.parse(raw) as GlobalEvent
              if (typeof event.id === 'number') lastId = Math.max(lastId, event.id)
              onEvent(event)
            } catch { /* 忽略非 JSON 帧 */ }
          }
        },
        onEnd: () => scheduleReconnect(),
        onError: () => scheduleReconnect(),
      },
    )
  }

  const scheduleReconnect = () => {
    if (stopped) return
    cleanup?.()
    cleanup = null
    retryTimer = setTimeout(start, 1200)
  }

  start()
  return () => {
    stopped = true
    if (retryTimer) clearTimeout(retryTimer)
    cleanup?.()
    cleanup = null
  }
}

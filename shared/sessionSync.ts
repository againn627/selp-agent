/** Shared desktop/mobile replica. One stream, stable identities, contiguous cursors. */
export interface SyncMessage {
  id: number
  role: string
  kind: string
  content: string
  run_id?: string | null
  attempt_no?: number
  client_request_id?: string | null
  loading?: boolean
  created_at?: number
  sub_session_id?: string | null
  sub_agent_messages?: SyncMessage[]
  [key: string]: any
}
export interface SyncCompaction {
  id: string
  session_id: string
  sub_session_id?: string | null
  run_id?: string | null
  parent_tool_call_id?: string | null
  anchor_message_id: number
  source_from_message_id: number
  source_until_message_id: number
  status: 'running' | 'completed' | 'failed' | 'stopped'
  started_at: number
  finished_at?: number | null
  summary_path?: string
  step_count?: number
  tool_failures?: number
  context_version_hash?: string | null
  error?: string | null
}

export interface SyncRun {
  id: string
  status: string
  attempt_no: number
  started_at: number
  finished_at?: number | null
  error?: string | null
}
export interface SyncEvent {
  type: string
  session_id: string
  seq: number
  [key: string]: any
}
export interface ReplicaView {
  messages: SyncMessage[]
  compactions: SyncCompaction[]
  runs: SyncRun[]
  turns: { id: number; content: string; created_at: number }[]
  signals: Record<string, any>[]
  connection: 'connecting' | 'connected' | 'reconnecting' | 'closed'
  error: string
  hasMore: boolean
  seq: number
}
export type SyncFetch = (path: string, init: RequestInit) => Promise<Response>

export class CommandError extends Error {
  constructor(public status: number, message: string) { super(message) }
}

export class SessionReplica {
  private messages = new Map<number, SyncMessage>()
  private children = new Map<string, Map<number, SyncMessage>>()
  private compactions = new Map<string, SyncCompaction>()
  private runs = new Map<string, SyncRun>()
  private turns = new Map<number, { id: number; content: string; created_at: number }>()
  private signals = new Map<string, Record<string, any>>()
  private listeners = new Set<(view: ReplicaView, event?: SyncEvent) => void>()
  private controller?: AbortController
  private epoch = 0
  private cursor: number | null = null
  private connection: ReplicaView['connection'] = 'closed'
  private error = ''
  private hasMore = false
  private nextPendingId = -1
  private pending = new Map<string, SyncMessage>()
  private sending = false
  private historyEpoch = 0

  get historyVersion() { return this.historyEpoch }

  constructor(readonly sessionId: string, private request: SyncFetch) {}

  get view(): ReplicaView {
    const messages = [...this.messages.values()].sort((a, b) => a.id - b.id).map(m => {
      const child = m.sub_session_id && this.children.get(m.sub_session_id)
      return child ? { ...m, sub_agent_messages: [...child.values()].filter(item => item.kind !== 'user'
        && item.id > (m.sub_agent_after_id ?? 0)
        && (m.sub_agent_until_id == null || item.id <= m.sub_agent_until_id)).sort((a, b) => a.id - b.id) } : m
    })
    return { compactions: [...this.compactions.values()], messages: [...messages, ...[...this.pending.values()].filter(m => !this.messages.has(m.id))], runs: [...this.runs.values()], turns: [...this.turns.values()].sort((a, b) => a.id - b.id),
      signals: [...this.signals.values()], connection: this.connection, error: this.error,
      hasMore: this.hasMore, seq: this.cursor ?? 0 }
  }

  subscribe(listener: (view: ReplicaView, event?: SyncEvent) => void): () => void {
    this.listeners.add(listener)
    listener(this.view)
    this.start()
    return () => {
      this.listeners.delete(listener)
      if (!this.listeners.size) this.stop()
    }
  }

  private notify(event?: SyncEvent) {
    const view = this.view
    for (const listener of this.listeners) listener(view, event)
  }

  /** Public pure-protocol entry point, also used by deterministic fault tests. */
  apply(event: SyncEvent): void {
    if (event.session_id !== this.sessionId) return
    if (event.type === 'snapshot') {
      if (this.cursor !== null && event.seq < this.cursor) return
      this.compactions = new Map((event.compactions || []).map((c: SyncCompaction) => [c.id, c]))
      const fresh = event.messages as SyncMessage[]
      const first = fresh[0]?.id ?? 0
      const runs = new Map((event.runs as SyncRun[]).map(run => [run.id, run]))
      ++this.historyEpoch
      // Only valid older pages survive. A rewind can remove a whole run below
      // this snapshot's range while a replacement run is already streaming.
      for (const [id, message] of this.messages) {
        if (!event.has_more || !first || id >= first || !message.run_id || !runs.has(message.run_id)) this.messages.delete(id)
      }
      const preserved = this.messages.size > 0
      const keepChildren = new Set([...this.messages.values()].map(m => m.sub_session_id).filter(Boolean))
      for (const subId of this.children.keys()) if (!keepChildren.has(subId)) this.children.delete(subId)
      for (const message of fresh) this.upsert(message)
      this.runs = runs
      this.turns = new Map((event.turns || fresh.filter(m => m.kind === 'user')).map((turn: any) => [turn.id, turn]))
      this.signals.clear()
      for (const signal of event.signals || []) this.signal(signal)
      this.hasMore = preserved ? this.hasMore : event.has_more
      this.cursor = event.seq
    } else {
      if (this.cursor === null || event.seq <= this.cursor) return
      if (event.seq !== this.cursor + 1) throw new Error('会话事件缺失，正在重新同步')
      if (event.type === 'message.upsert') {
        this.upsert(event.message, event.sub_session_id)
      } else if (event.type === 'message.delta') {
        const target = event.sub_session_id ? this.children.get(event.sub_session_id) : this.messages
        const message = target?.get(event.message_id)
        if (!message) throw new Error('消息起点缺失，正在重新同步')
        target!.set(message.id, { ...message, content: message.content + event.text })
      } else if (event.type === 'message.delete') {
        this.messages.delete(event.message_id)
      } else if (event.type === 'history.rewound') {
        ++this.historyEpoch
        const removed = new Set<string>(event.removed_run_ids)
        for (const [id, c] of this.compactions) if ((!c.sub_session_id && c.anchor_message_id >= event.from_message_id) || (c.run_id && removed.has(c.run_id))) this.compactions.delete(id)
        for (const [id, message] of this.messages) {
          if (id >= event.from_message_id || (message.run_id && removed.has(message.run_id))) {
            this.messages.delete(id)
          }
        }
        for (const [subId, child] of this.children) {
          const remaining = [...this.messages.values()].filter(m => m.kind === 'tool_call' && m.sub_session_id === subId)
          if (!remaining.length) this.children.delete(subId)
          else {
            const end = Math.max(...remaining.map(m => m.sub_agent_until_id ?? Infinity))
            for (const id of child.keys()) if (id > end) child.delete(id)
          }
        }
        for (const id of this.turns.keys()) if (id >= event.from_message_id) this.turns.delete(id)
        for (const id of removed) this.runs.delete(id)
        for (const [id, message] of this.pending) if (message.run_id && removed.has(message.run_id)) this.pending.delete(id)
      } else if (event.type === 'compaction.upsert') {
        this.compactions.set(event.compaction.id, event.compaction)
      } else if (event.type === 'run.upsert') {
        const run = event.run as SyncRun
        const old = this.runs.get(run.id)
        if (!old || old.attempt_no <= run.attempt_no) this.runs.set(run.id, run)
        if (run.status !== 'running') {
          this.signals.delete('paused')
          this.signals.delete('stopping')
          this.signals.delete('compact')
          for (const key of this.signals.keys()) if (key.startsWith('supplement:')) this.signals.delete(key)
        }
      } else if (event.type === 'signal') {
        this.signal(event.signal)
      } else {
        throw new Error('会话需要重新同步')
      }
      this.cursor = event.seq
    }
    this.notify(event)
  }

  private upsert(message: SyncMessage, subId?: string) {
    const { sub_agent_messages: child, ...item } = message
    let target = this.messages
    if (subId) {
      if (!this.children.has(subId)) this.children.set(subId, new Map())
      target = this.children.get(subId)!
    }
    target.set(item.id, item as SyncMessage)
    if (!subId && item.kind === 'user') this.turns.set(item.id, { id: item.id, content: item.content.slice(0, 200), created_at: item.created_at || 0 })
    if (message.client_request_id) {
      this.pending.delete(message.client_request_id)
      if (message.kind === 'supplement') this.signals.delete(`supplement:${message.client_request_id}`)
    }
    if (message.sub_session_id && child) {
      if (!this.children.has(message.sub_session_id)) this.children.set(message.sub_session_id, new Map())
      const target = this.children.get(message.sub_session_id)!
      for (const m of child) target.set(m.id, m)
    }
  }

  private signal(signal: Record<string, any>) {
    const kind = signal.type
    if (kind === 'supplement_received') this.signals.set(`supplement:${signal.id}`, signal)
    else if (['supplement_applied', 'supplement_rejected', 'supplement_withdrawn'].includes(kind)) this.signals.delete(`supplement:${signal.id}`)
    else if (kind === 'paused') this.signals.set('paused', signal)
    else if (kind === 'stopping') this.signals.set('stopping', signal)
    else if (kind === 'compact_start') this.signals.set('compact', signal)
    else if (kind === 'compact_end') this.signals.delete('compact')
  }

  start() {
    if (this.controller) return
    const controller = new AbortController()
    this.controller = controller
    const epoch = ++this.epoch
    void this.readLoop(controller, epoch)
  }

  stop() {
    ++this.epoch
    this.controller?.abort()
    this.controller = undefined
    this.connection = 'closed'
  }

  private async readLoop(controller: AbortController, epoch: number) {
    let retries = 0
    while (!controller.signal.aborted && this.epoch === epoch) {
      this.connection = retries ? 'reconnecting' : 'connecting'
      this.notify()
      const connection = new AbortController()
      const abort = () => connection.abort()
      controller.signal.addEventListener('abort', abort, { once: true })
      let heartbeat = setTimeout(abort, 30000)
      try {
        const query = this.cursor === null ? '' : `?after=${this.cursor}`
        const response = await this.request(`/api/sessions/${encodeURIComponent(this.sessionId)}/sync${query}`, { signal: connection.signal })
        if (!response.ok) throw new CommandError(response.status, `会话连接失败 (${response.status})`)
        const reader = response.body?.getReader()
        if (!reader) throw new Error('会话流不可用')
        const decoder = new TextDecoder()
        let buffer = ''
        this.connection = 'connected'
        this.error = ''
        retries = 0
        this.notify()
        try {
          while (this.epoch === epoch && !controller.signal.aborted) {
            const { done, value } = await reader.read()
            if (done) throw new Error('会话连接已断开')
            clearTimeout(heartbeat)
            heartbeat = setTimeout(abort, 30000)
            buffer += decoder.decode(value, { stream: true })
            buffer = buffer.replace(/\r\n/g, '\n')
            let boundary: number
            while ((boundary = buffer.indexOf('\n\n')) >= 0) {
              const block = buffer.slice(0, boundary)
              buffer = buffer.slice(boundary + 2)
              const data = block.split('\n').filter(line => line.startsWith('data:')).map(line => line.slice(5).trimStart()).join('\n')
              if (!data || this.epoch !== epoch || controller.signal.aborted) continue
              const event = JSON.parse(data) as SyncEvent
              try { this.apply(event) } catch (error) { this.cursor = null; throw error }
            }
          }
        } finally { await reader.cancel().catch(() => undefined) }
      } catch (error) {
        if (controller.signal.aborted || this.epoch !== epoch) return
        this.error = error instanceof Error ? error.message : String(error)
        this.connection = 'reconnecting'
        this.notify()
        if (error instanceof CommandError && error.status === 404) { this.controller = undefined; return }
        retries++
        await delay(Math.min(250 * retries, 3000), controller.signal)
      } finally {
        clearTimeout(heartbeat)
        controller.signal.removeEventListener('abort', abort)
      }
    }
  }

  /** History pages only add missing older identities; they never replace current state. */
  addOlder(messages: SyncMessage[], hasMore: boolean, historyVersion: number) {
    if (historyVersion !== this.historyEpoch) return false
    for (const message of messages) if (!this.messages.has(message.id)) this.upsert(message)
    this.hasMore = hasMore
    this.notify()
    return true
  }

  private async submit(operation: string, body: Record<string, any>) {
    const controller = new AbortController()
    const timeout = setTimeout(() => controller.abort(), 15000)
    try {
      const response = await this.request(`/api/sessions/${encodeURIComponent(this.sessionId)}/${operation}`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body), signal: controller.signal,
      })
      if (!response.ok) {
        const failure = await response.json().catch(() => null)
        if (response.status >= 500 || response.status === 429) throw new Error(failure?.detail || `服务暂时不可用 (${response.status})`)
        throw new CommandError(response.status, failure?.detail || `提交失败 (${response.status})`)
      }
      return await response.json()
    } finally { clearTimeout(timeout) }
  }

  async control(operation: 'cancel' | 'pause' | 'resume' | 'supplement', body: Record<string, any> = {}, target?: { run_id: string; attempt_no: number }) {
    const run = [...this.runs.values()].find(run => run.status === 'running')
    const expected = target || (run && { run_id: run.id, attempt_no: run.attempt_no })
    if (!expected) throw new CommandError(409, '当前没有运行中的任务')
    const command = { request_id: crypto.randomUUID(), ...body, ...expected }
    let retries = 0
    while (true) {
      try { return await this.submit(operation, command) }
      catch (error) {
        if (error instanceof CommandError) throw error
        await delay(Math.min(250 * ++retries, 3000))
      }
    }
  }

  async command(operation: 'messages' | 'retry', body: Record<string, any>) {
    if (this.sending) throw new Error('消息正在提交')
    this.sending = true
    const requestId = crypto.randomUUID()
    if (operation === 'messages') {
      this.pending.set(requestId, { id: this.nextPendingId--, role: 'user', kind: 'user', content: body.text,
        attachments: body.attachments || [], quotes: body.quotes, client_request_id: requestId, created_at: Date.now() / 1000 })
      this.notify()
    }
    try {
      // Ambiguous network failures retry the exact same command, never create a second run.
      let retries = 0
      while (true) {
        try {
          const ack = await this.submit(operation, { ...body, request_id: requestId })
          // Acknowledge immediately without waiting for the stream to catch up.
          const pending = this.pending.get(requestId)
          if (pending && !this.messages.has(ack.message_id)) this.pending.set(requestId, { ...pending, id: ack.message_id, run_id: ack.run_id, attempt_no: ack.attempt_no })
          else this.pending.delete(requestId)
          this.notify()
          return ack
        } catch (error) {
          if (error instanceof CommandError) throw error
          this.error = '发送确认中，正在重连…'
          this.notify()
          await delay(Math.min(250 * ++retries, 3000))
        }
      }
    } catch (error) {
      this.pending.delete(requestId)
      this.notify()
      throw error
    } finally { this.sending = false }
  }
}

function delay(ms: number, signal?: AbortSignal) {
  return new Promise<void>(resolve => {
    if (signal?.aborted) return resolve()
    const done = () => { clearTimeout(timer); signal?.removeEventListener('abort', done); resolve() }
    const timer = setTimeout(done, ms)
    signal?.addEventListener('abort', done, { once: true })
  })
}

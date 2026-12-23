import { useComposerDraftStore } from './composerDraftStore'
import { create } from 'zustand'
import type { ChatBubble, Message, ContentPart, MessageQuote, RunInfo } from '@/types'
export type { RunInfo } from '@/types'
import * as api from '@/services/api'
import { isSessionWatched, useSessionStore } from '@/stores/sessionStore'
import { useUIStore } from '@/stores/uiStore'
import { deriveStatus } from '@/utils/toolStatus'
import { SessionReplica, type ReplicaView, type SyncCompaction } from '../../shared/sessionSync'
import { DEFAULT_COMPACT_THRESHOLD } from '../../shared/compaction'

export type SupplementDropReason = 'completed' | 'cancelled' | 'error' | 'network'
export interface PendingSupplement {
  id: number
  remoteId?: string
  text: string
  attachments?: ContentPart[]
  quotes?: MessageQuote[]
  confirmed: boolean
}
interface SessionChat {
  bubbles: ChatBubble[]
  /** 会话下所有 run 的权威终态；轮次状态据此渲染，不再靠末尾消息形态猜。 */
  runs: RunInfo[]
  changesVersion: number
  turnSummaries: api.TurnSummary[]
  contextTokens: number | null
  contextLimit: number
  contextEstimated: boolean
  cacheHitRate: number | null
  /** 会话用量汇总（底部 hover + 每轮图标共用数据来源）。 */
  usageSummary: api.UsageSummary | null
  /** 本会话按 run_id 索引的每轮用量（含实时 SSE）。 */
  usageByRun: Record<string, api.UsageRecord>
  loading: boolean
  loadingOlderMessages: boolean
  olderMessagesError: string | null
  hasMoreMessages: boolean
  oldestMessageId: number | null
  statusText: string
  pendingSupplements: PendingSupplement[]
  rejectedSupplement: { id: number; text: string; attachments?: ContentPart[]; quotes?: MessageQuote[]; reason: SupplementDropReason } | null
  /** 已暂停发起新工具：正在跑的那批工具会执行完，下一轮等用户。 */
  paused: boolean
}

let bubbleId = 0
const nextId = () => ++bubbleId
const chats = new Map<string, SessionChat>()
const replicas = new Map<string, SessionReplica>()
const attached = new Map<string, () => void>()
const submitting = new Set<string>()
const pausedTargets = new Map<string, { run_id: string; attempt_no: number }>()
function emptyChat(): SessionChat {
  return {
    bubbles: [], runs: [], changesVersion: 0, turnSummaries: [], contextTokens: null, contextLimit: DEFAULT_COMPACT_THRESHOLD, contextEstimated: true, cacheHitRate: null, usageSummary: null, usageByRun: {}, loading: false, loadingOlderMessages: false,
    olderMessagesError: null, hasMoreMessages: false, oldestMessageId: null, statusText: '就绪',
    pendingSupplements: [], rejectedSupplement: null, paused: false,
  }
}

function chatFor(sessionId: string): SessionChat {
  const existing = chats.get(sessionId)
  if (existing) return existing
  const chat = emptyChat()
  chats.set(sessionId, chat)
  return chat
}

function replicaFor(sessionId: string) {
  let replica = replicas.get(sessionId)
  if (!replica) {
    replica = new SessionReplica(sessionId, (path, init) => fetch(`${api.getBackendUrl()}${path}`, {
      ...init, headers: { ...api.backendHeaders(), ...init.headers },
    }))
    replicas.set(sessionId, replica)
  }
  return replica
}

export function messagesToBubbles(messages: Message[], compactions: SyncCompaction[] = []): ChatBubble[] {
  const bubbles: ChatBubble[] = []
  const records = [...messages, ...compactions.filter(c => !c.sub_session_id).map(c => ({
    id: c.anchor_message_id + .5, role: 'assistant', kind: 'compaction', content: '', created_at: c.started_at,
    run_id: c.run_id, compaction: c,
  } as Message & { compaction: SyncCompaction }))].sort((a, b) => a.id - b.id)
  for (const message of records) {
    if (message.kind === 'compaction') {
      const c = (message as Message & { compaction: SyncCompaction }).compaction
      bubbles.push({ id: nextId(), role: 'compaction', content: '上下文整理',
        compaction_id: c.id, compaction: c, session_id: c.session_id, run_id: c.run_id,
        status: c.status === 'completed' ? 'success' : c.status === 'failed' ? 'error' : c.status,
        loading: c.status === 'running', created_at: c.started_at })
      continue
    }
    const kind = message.kind || message.role
    if (kind === 'supplement') {
      // 补充消息仍显示在右侧，但不作为新一轮的起点。
      bubbles.push({
        id: nextId(),
        role: 'user',
        supplement: true,
        content: message.content,
        loading: message.loading,
        client_request_id: message.client_request_id,
        run_id: message.run_id,
        attachments: message.attachments,
        quotes: message.quotes,
        message_id: message.id,
        created_at: message.created_at,
      })
      continue
    }
    if (kind === 'user' || kind === 'thinking' || kind === 'assistant' || kind === 'error') {
      bubbles.push({
        id: nextId(),
        role: kind === 'error' ? 'assistant' : kind as 'user' | 'thinking' | 'assistant',
        content: message.content,
        loading: message.loading,
        client_request_id: message.client_request_id,
        run_id: message.run_id,
        attachments: message.attachments,
        quotes: message.quotes,
        message_id: message.id,
        created_at: message.created_at,
        error: kind === 'error' ? true : undefined,
      })
      continue
    }
    if (kind !== 'tool_call' && kind !== 'tool_result') continue
    const existing = kind === 'tool_result' && message.tool_call_id
      ? [...bubbles].reverse().find((bubble) => bubble.role === 'tool' && bubble.tool_call_id === message.tool_call_id && bubble.run_id === message.run_id)
      : undefined
    const tool = existing || {
      id: nextId(), role: 'tool' as const, content: '', message_id: message.id,
      loading: message.loading,
      run_id: message.run_id,
      tool_name: message.tool_name,
      tool_args: typeof message.tool_args === 'string' ? message.tool_args : JSON.stringify(message.tool_args || {}),
      tool_call_id: message.tool_call_id,
      created_at: message.created_at,
    }
    if (!existing) bubbles.push(tool)
    // 子 Agent 的工具结果由后端合到 tool_call 那一条上（同一轮里两条消息归一条），
    // 所以结果既可能来自 tool_result 消息，也可能直接挂在 tool_call 消息上。
    const resultText = kind === 'tool_result' ? (message.tool_result || message.content) : message.tool_result
    if (resultText !== undefined) {
      tool.loading = false
      tool.tool_result = resultText
      tool.code = message.code ?? tool.code
      tool.attachments = message.attachments ?? tool.attachments
      // 列表页的工具结果被后端截断：只记下完整字符数，界面用它提示“已截断”。
      const total = message.content_chars ?? message.tool_result_chars
      if (total && total > resultText.length) tool.tool_result_chars = total
    }
    if (kind === 'tool_result') {
      if (message.tool_name === 'call_agent' && message.code) {
        const status = deriveStatus(message.code)
        const subAgent = bubbles.find((bubble) => bubble.role === 'sub_agent' && bubble.tool_call_id === message.tool_call_id)
        if (subAgent && status !== 'ok') {
          subAgent.status = status === 'cancelled' ? 'stopped' : 'error'
          subAgent.final_text = tool.tool_result
        }
      }
    }
    if (kind === 'tool_call' && message.sub_session_id) {
      const agentTask = typeof message.tool_args === 'object' && message.tool_args !== null
        ? message.tool_args.task : undefined
      bubbles.push({
        id: nextId(), role: 'sub_agent', content: message.sub_agent_type || 'explore', status: message.sub_agent_status || 'error',
        sub_session_id: message.sub_session_id, tool_call_id: message.tool_call_id, run_id: message.run_id,
        loading: message.sub_agent_status === 'running',
        agent_task: typeof agentTask === 'string' ? agentTask : undefined,
        agent_name: message.sub_agent_name,
        children: messagesToBubbles(message.sub_agent_messages || [], compactions.filter(c => c.sub_session_id === message.sub_session_id && c.parent_tool_call_id === message.tool_call_id).map(c => ({ ...c, sub_session_id: null }))),
      })
    }
  }
  return bubbles
}

/** 给气泡算一个跨 DB 快照重建仍稳定的身份，用于复用 React key。 */
/** One logical round keeps the same run identity across retries. */
export function runStatusForMessage(runs: RunInfo[] | undefined, runId: string | null | undefined): RunInfo | null {
  if (!runId || !runs) return null
  return runs.find((run) => run.id === runId) ?? null
}

function bubbleIdentity(bubble: ChatBubble): string | null {
  if (bubble.compaction_id) return `compaction:${bubble.compaction_id}`
  if (bubble.client_request_id) return `request:${bubble.client_request_id}`
  if (bubble.sub_session_id) return `sub:${bubble.sub_session_id}:${bubble.tool_call_id}`
  if (bubble.message_id != null) return `msg:${bubble.message_id}:${bubble.role}`
  return null
}

/** Reuse stable message keys and unchanged history objects during streaming. */
function reuseBubbleIds(fresh: ChatBubble[], current: ChatBubble[]): ChatBubble[] {
  const buckets = new Map<string, ChatBubble[]>()
  for (const bubble of current) {
    const key = bubbleIdentity(bubble)
    if (!key) continue
    const list = buckets.get(key)
    if (list) list.push(bubble)
    else buckets.set(key, [bubble])
  }
  const used = new Map<string, number>()
  return fresh.map((bubble) => {
    const key = bubbleIdentity(bubble)
    if (!key) return bubble
    const index = used.get(key) ?? 0
    used.set(key, index + 1)
    const old = buckets.get(key)?.[index]
    const reused: ChatBubble = old ? { ...bubble, id: old.id } : bubble
    if (reused.children && old?.children) {
      reused.children = reuseBubbleIds(reused.children, old.children)
      if (reused.children.length === old.children.length && reused.children.every((child, index) => child === old.children![index])) reused.children = old.children
    }
    if (old && Object.keys(reused).every(key => key === 'id' || (reused as any)[key] === (old as any)[key])) return old
    return reused
  })
}

interface ChatState {
  bubbles: ChatBubble[]
  runs: RunInfo[]
  changesVersion: number
  turnSummaries: api.TurnSummary[]
  contextTokens: number | null
  contextLimit: number
  contextEstimated: boolean
  cacheHitRate: number | null
  usageSummary: api.UsageSummary | null
  usageByRun: Record<string, api.UsageRecord>
  loading: boolean
  loadingOlderMessages: boolean
  olderMessagesError: string | null
  hasMoreMessages: boolean
  oldestMessageId: number | null
  messageSessionId: string
  statusText: string
  pendingSupplements: PendingSupplement[]
  rejectedSupplement: { id: number; text: string; attachments?: ContentPart[]; quotes?: MessageQuote[]; reason: SupplementDropReason } | null
  /** 已暂停发起新工具：正在跑的整批工具会执行完，下一轮等用户。 */
  paused: boolean
  editingMessage: { sessionId: string; messageId: number; content: string; attachments?: ContentPart[]; quotes?: MessageQuote[] } | null
  loadMessages: (sessionId: string) => Promise<void>
  /** 他端发起任务时订阅会话级内容线 SSE 实时跟进（对齐手机端 reconnect）。 */
  followExternalRun: (sessionId: string) => void
  /** 确保当前会话的连续事件订阅仍在；回退由同一条有序事件流处理。 */
  reloadInvalidated: (sessionId: string) => Promise<void>
  refreshContextTokens: (sessionId: string) => Promise<void>
  refreshUsage: (sessionId: string) => Promise<void>
  loadOlderMessages: (sessionId: string) => Promise<boolean>
  loadUntilMessage: (sessionId: string, messageId: number) => Promise<void>
  sendMessage: (sessionId: string, text: string, attachments?: ContentPart[], quotes?: MessageQuote[]) => Promise<void>
  sendSupplement: (sessionId: string, text: string, attachments?: ContentPart[], quotes?: MessageQuote[]) => Promise<boolean>
  pauseSupplements: (sessionId: string) => Promise<boolean>
  resumeSupplements: (sessionId: string) => Promise<void>
  withdrawSupplement: (sessionId: string, pendingId: number) => Promise<boolean>
  consumeRejectedSupplement: (sessionId: string, id: number) => void
  stopMessage: (sessionId: string) => Promise<void>
  retryMessage: (sessionId: string) => Promise<void>
  startEditing: (sessionId: string, messageId: number, content: string) => void
  cancelEditing: () => void
  rewindMessage: (sessionId: string, messageId: number) => Promise<void>
  clearBubbles: () => void
  setStatusText: (text: string) => void
}

function view(chat: SessionChat, sessionId: string) {
  return {
    bubbles: [...chat.bubbles],
    runs: [...chat.runs],
    changesVersion: chat.changesVersion,
    turnSummaries: [...chat.turnSummaries],
    contextTokens: chat.contextTokens,
    contextLimit: chat.contextLimit,
    contextEstimated: chat.contextEstimated,
    cacheHitRate: chat.cacheHitRate,
    usageSummary: chat.usageSummary,
    usageByRun: chat.usageByRun,
    loading: chat.loading,
    loadingOlderMessages: chat.loadingOlderMessages,
    olderMessagesError: chat.olderMessagesError,
    hasMoreMessages: chat.hasMoreMessages,
    oldestMessageId: chat.oldestMessageId,
    messageSessionId: sessionId,
    statusText: chat.statusText,
    pendingSupplements: [...chat.pendingSupplements],
    rejectedSupplement: chat.rejectedSupplement,
    paused: chat.paused,
  }
}

export const useChatStore = create<ChatState>((set, get) => {
  const sync = (sessionId: string) => {
    if (useSessionStore.getState().currentSessionId === sessionId) set(view(chatFor(sessionId), sessionId))
  }
  const project = (sessionId: string, state: ReplicaView) => {
    const chat = chatFor(sessionId)
    chat.bubbles = reuseBubbleIds(messagesToBubbles(state.messages as Message[], state.compactions.filter(c => c.sub_session_id || state.messages.some(m => c.run_id ? m.run_id === c.run_id : m.id <= c.anchor_message_id && m.id >= c.source_from_message_id))), chat.bubbles)
    chat.runs = state.runs
    chat.turnSummaries = state.turns
    chat.loading = state.runs.some(run => run.status === 'running') || submitting.has(sessionId)
    chat.hasMoreMessages = state.hasMore
    chat.oldestMessageId = state.messages.find(m => m.id > 0)?.id ?? null
    // 压缩中优先显示专门提示：ChatPanel 靠这个文案显示 spinner、InputBar 据此禁用输入。
    // 双端同步重构时这套状态统一计算漏掉了 compact 分支，导致压缩期间只剩笼统的“处理中…”。
    chat.statusText = state.error || (state.connection === 'reconnecting' ? '正在恢复连接…' : state.signals.some(signal => signal.type === 'stopping') ? '正在停止…' : state.signals.some(signal => signal.type === 'compact_start') ? '上下文压缩中' : chat.loading ? '处理中…' : '就绪')
    chat.paused = state.signals.some(signal => signal.type === 'paused' && signal.value)
    const queued = state.signals.filter(signal => signal.type === 'supplement_received')
    const local = chat.pendingSupplements.filter(item => !item.confirmed && !queued.some(signal => signal.id === item.remoteId))
    chat.pendingSupplements = [...local, ...queued.map(signal => ({
      id: chat.pendingSupplements.find(item => item.remoteId === signal.id)?.id ?? nextId(),
      remoteId: signal.id, text: signal.text, attachments: signal.attachments, quotes: signal.quotes, confirmed: true,
    }))]
    sync(sessionId)
  }
  const attach = (sessionId: string) => {
    // Running sessions keep their subscription when the user switches away.
    // sync() alone decides which session may update the visible conversation.
    const sessions = useSessionStore.getState()
    if (sessions.currentSessionId !== sessionId && !sessions.sessions.some(s => s.id === sessionId && s.running)) return
    if (attached.has(sessionId)) { replicaFor(sessionId).start(); return }
    const off = replicaFor(sessionId).subscribe((state, event) => {
      const previousRuns = chatFor(sessionId).runs
      project(sessionId, state)
      if (event?.type === 'message.upsert' && event.message.kind === 'user') {
        useSessionStore.getState().markSessionTalked(sessionId)
      }
      if (event?.type === 'signal' && event.signal.type === 'supplement_rejected') {
        chatFor(sessionId).rejectedSupplement = { id: nextId(), text: event.signal.text || '', attachments: event.signal.attachments, quotes: event.signal.quotes, reason: event.signal.reason || 'completed' }
        sync(sessionId)
      }
      if (event?.type === 'signal' && event.signal.type === 'interaction_updated') window.dispatchEvent(new Event('selp-interactions'))
      if (event?.type === 'signal' && event.signal.type === 'usage') {
        // 每次模型调用都会推实测 prompt token：就地刷新底部上下文用量，
        // 不必等整轮结束或切换会话才去拉一次接口。
        const prompt = Number(event.signal.prompt_tokens)
        if (Number.isFinite(prompt) && prompt > 0) {
          const chat = chatFor(sessionId)
          const cached = event.signal.cached_tokens
          chat.contextTokens = prompt
          chat.contextEstimated = false
          chat.cacheHitRate = typeof cached === 'number' && Number.isFinite(cached)
            ? Math.min(1, Math.max(0, cached / prompt)) : null
          sync(sessionId)
        }
      }
      if (event?.type === 'run.upsert' || event?.type === 'snapshot') {
        const ended = state.runs.filter(run => {
          if (run.status === 'running') return false
          const previous = previousRuns.find(item => item.id === run.id && item.attempt_no === run.attempt_no)
          return previous?.status === 'running' || (event.type === 'run.upsert' && event.run.id === run.id
            && (!previous || previous.status !== run.status))
        })
        const lastEnded = ended[ended.length - 1]
        useSessionStore.getState().setSessionRunning(sessionId, state.runs.some(run => run.status === 'running'),
          lastEnded ? lastEnded.status === 'error' ? 'error' : lastEnded.status === 'cancelled' ? 'stopped' : 'completed' : undefined)
        if (ended.length) {
          chatFor(sessionId).changesVersion++
          sync(sessionId)
          void get().refreshContextTokens(sessionId)
          void useSessionStore.getState().fetchSessions()
          for (const run of ended) {
            const title = useSessionStore.getState().sessions.find(s => s.id === sessionId)?.title || '会话任务'
            if (run.status === 'completed') window.electronAPI?.notifyTaskCompleted(sessionId, title, isSessionWatched(sessionId))
            else if (run.status === 'error') window.electronAPI?.notifyTaskFailed(sessionId, title, isSessionWatched(sessionId))
          }
        }
      }
    })
    attached.set(sessionId, off)
  }
  const command = async (sessionId: string, operation: 'messages' | 'retry', body: Record<string, unknown>) => {
    if (submitting.has(sessionId)) return
    attach(sessionId)
    submitting.add(sessionId)
    project(sessionId, replicaFor(sessionId).view)
    try {
      await replicaFor(sessionId).command(operation, body)
      useComposerDraftStore.getState().clear(sessionId)
    } catch (error) {
      useUIStore.getState().showNotice(error instanceof Error ? error.message : '发送失败', 'error')
      throw error
    } finally {
      submitting.delete(sessionId)
      project(sessionId, replicaFor(sessionId).view)
    }
  }
  return {
    ...view(emptyChat(), ''), editingMessage: null,
    followExternalRun: attach,
    loadMessages: async (sessionId) => {
      attach(sessionId)
      project(sessionId, replicaFor(sessionId).view)
      void get().refreshContextTokens(sessionId)
    },
    reloadInvalidated: async (sessionId) => { attach(sessionId) },
    refreshContextTokens: async (sessionId) => {
      try {
        const { tokens, context_limit, estimated, cache_hit_rate } = await api.getContextTokens(sessionId)
        const chat = chatFor(sessionId)
        chat.contextTokens = Number.isFinite(tokens) ? tokens : null
        chat.contextLimit = Number.isFinite(context_limit) && context_limit > 0 ? context_limit : DEFAULT_COMPACT_THRESHOLD
        chat.contextEstimated = estimated !== false
        chat.cacheHitRate = typeof cache_hit_rate === 'number' && Number.isFinite(cache_hit_rate) ? cache_hit_rate : null
        sync(sessionId)
      } catch {
        // Context estimation is supplementary; a missing model or a transient error
        // should not interrupt the conversation UI.
      }
      // 用量统计与 context 同源刷新；失败不影响会话加载。
      void get().refreshUsage(sessionId)
    },

    refreshUsage: async (sessionId) => {
      const chat = chatFor(sessionId)
      const runIds = Array.from(new Set(
        chat.bubbles.map(b => b.run_id).filter((id): id is string => typeof id === 'string' && !!id),
      ))
      const tasks: Promise<unknown>[] = [
        api.getUsageSummary(sessionId).then(s => { chat.usageSummary = s }).catch(() => undefined),
      ]
      if (runIds.length) {
        tasks.push(
          api.getUsageByRuns(runIds).then(({ records }) => {
            // 合并而不是覆盖：保留实时 SSE 先写入的记录。
            chat.usageByRun = { ...chat.usageByRun, ...records }
          }).catch(() => undefined),
        )
      }
      await Promise.all(tasks)
      sync(sessionId)
    },

    loadOlderMessages: async (sessionId) => {
      const chat = chatFor(sessionId)
      if (chat.loadingOlderMessages || !chat.hasMoreMessages || !chat.oldestMessageId) return false
      chat.loadingOlderMessages = true
      chat.olderMessagesError = null
      sync(sessionId)
      try {
        const replica = replicaFor(sessionId)
        const historyVersion = replica.historyVersion
        const { messages, has_more } = await api.loadMessages(sessionId, chat.oldestMessageId)
        return replica.addOlder(messages as any, has_more, historyVersion) && messages.length > 0
      } catch (error) {
        chat.olderMessagesError = error instanceof Error ? error.message : '历史加载失败'
        return false
      } finally { chat.loadingOlderMessages = false; sync(sessionId) }
    },
    loadUntilMessage: async (sessionId, messageId) => {
      while (!chatFor(sessionId).bubbles.some(b => b.message_id === messageId) && chatFor(sessionId).hasMoreMessages) {
        if (!await get().loadOlderMessages(sessionId)) break
      }
    },
    sendMessage: async (sessionId, text, attachments = [], quotes = []) => {
      await command(sessionId, 'messages', { text, attachments, quotes })
      const title = useSessionStore.getState().sessions.find(s => s.id === sessionId)?.title || ''
      if (['默认会话', '新会话', ''].includes(title.trim())) void api.generateSessionTitle(sessionId, text).then(({ title }) => {
        if (title) useSessionStore.getState().updateSessionTitle(sessionId, title)
      }).catch(() => undefined)
    },
    retryMessage: async (sessionId) => {
      const chat = chatFor(sessionId)
      const user = [...chat.bubbles].reverse().find(b => b.role === 'user' && !b.supplement)
      const run = chat.runs.find(r => r.id === user?.run_id)
      if (!run || !['error', 'cancelled'].includes(run.status)) return
      await command(sessionId, 'retry', { run_id: run.id, attempt_no: run.attempt_no })
    },
    stopMessage: async (sessionId) => { await replicaFor(sessionId).control('cancel') },
    sendSupplement: async (sessionId, text, attachments = [], quotes = []) => {
      const chat = chatFor(sessionId)
      if (!chat.loading) return false
      const id = nextId()
      // 先本地占位，收到 supplement_received / rejected 再收口，
      // 网络失败时就地退回，不会出现“点了没反应”。
      const remoteId = crypto.randomUUID()
      const pending: PendingSupplement = { id, remoteId, text, attachments, quotes, confirmed: false }
      chat.pendingSupplements = [...chat.pendingSupplements, pending]
      // 提交补充就等于“看完了、给方向了”：服务端会自行放开暂停，本地同步清掉。
      chat.paused = false
      sync(sessionId)
      try {
        const result = await replicaFor(sessionId).control('supplement', { text, attachments, quotes, request_id: remoteId })
        chat.pendingSupplements = chat.pendingSupplements.map((item) => (
          item.id === id ? { ...item, remoteId: result.id, confirmed: true } : item
        ))
        sync(sessionId)
        return true
      } catch (error) {
        chat.pendingSupplements = chat.pendingSupplements.filter((item) => item.id !== id)
        chat.rejectedSupplement = { id, text, attachments, quotes, reason: 'network' }
        sync(sessionId)
        useUIStore.getState().showNotice(
          error instanceof Error ? error.message : '补充发送失败',
          'error',
        )
        return false
      }
    },

    pauseSupplements: async (sessionId) => {
      const chat = chatFor(sessionId)
      if (!chat.loading) return false
      // 先本地置位：暂停只是服务端一个标志，失败就回退，不阻断用户输入。
      chat.paused = true
      sync(sessionId)
      try {
        const run = replicaFor(sessionId).view.runs.find(run => run.status === 'running')
        if (!run) return false
        const target = { run_id: run.id, attempt_no: run.attempt_no }
        await replicaFor(sessionId).control('pause', {}, target)
        pausedTargets.set(sessionId, target)
        return true
      } catch {
        chat.paused = false
        sync(sessionId)
        return false
      }
    },

    resumeSupplements: async (sessionId) => {
      const chat = chatFor(sessionId)
      const wasPaused = chat.paused
      chat.paused = false
      sync(sessionId)
      if (!wasPaused) return
      // 提交补充或任务结束时服务端已经自己放开，这里 409 是无害的幂等情况。
      const target = pausedTargets.get(sessionId)
      pausedTargets.delete(sessionId)
      try { await replicaFor(sessionId).control('resume', {}, target) } catch { /* 任务已结束 */ }
    },

    withdrawSupplement: async (sessionId, pendingId) => {
      const chat = chatFor(sessionId)
      const item = chat.pendingSupplements.find((entry) => entry.id === pendingId)
      if (!item) return false
      chat.pendingSupplements = chat.pendingSupplements.filter((entry) => entry.id !== pendingId)
      sync(sessionId)
      // 还在发送中：本地已经摘掉，服务端回包后会被丢弃。
      if (!item.remoteId) return true
      // 撤回失败（已生效/已失效）不回填：聊天流里已会产生对应气泡或提示，
      // 这里再弹出草稿会和真实结果对不上。
      try {
        await api.withdrawSupplement(sessionId, item.remoteId)
        return true
      } catch {
        return false
      }
    },

    consumeRejectedSupplement: (sessionId, id) => {
      const chat = chatFor(sessionId)
      if (chat.rejectedSupplement?.id === id) {
        chat.rejectedSupplement = null
        sync(sessionId)
      }
    },

    startEditing: (sessionId, messageId, content) => {
      if (chatFor(sessionId).loading) return
      const bubble = chatFor(sessionId).bubbles.find(b => b.message_id === messageId)
      set({ editingMessage: { sessionId, messageId, content, attachments: bubble?.attachments, quotes: bubble?.quotes } })
    },

    cancelEditing: () => set({ editingMessage: null }),

    rewindMessage: async (sessionId, messageId) => {
      await api.rewindMessage(sessionId, messageId)
      set({ editingMessage: null })
    },
    clearBubbles: () => {
      const current = useSessionStore.getState().currentSessionId
      if (current) {
        attach(current)
        project(current, replicaFor(current).view)
        return
      }
      set({ ...view(emptyChat(), ''), editingMessage: null })
    },
    setStatusText: (text) => {
      const sid = useSessionStore.getState().currentSessionId
      if (sid) { chatFor(sid).statusText = text; sync(sid) }
    },
  }
})

// Keep one stream per visible/running session. Reconcile after store callbacks
// finish, so subscribing to a cached snapshot cannot reenter attachment setup.
let reconcileQueued = false
const reconcileSubscriptions = () => {
  if (reconcileQueued) return
  reconcileQueued = true
  queueMicrotask(() => {
    reconcileQueued = false
    const state = useSessionStore.getState()
    const wanted = new Set(state.sessions.filter(session => session.running).map(session => session.id))
    if (state.currentSessionId) wanted.add(state.currentSessionId)
    for (const id of wanted) useChatStore.getState().followExternalRun(id)
    for (const [id, off] of attached) {
      if (!wanted.has(id) && !submitting.has(id)) { off(); attached.delete(id) }
    }
  })
}
const offSessionSelection = useSessionStore.subscribe((state, previous) => {
  if (state.sessions !== previous.sessions || state.currentSessionId !== previous.currentSessionId) reconcileSubscriptions()
  if (state.currentSessionId === previous.currentSessionId) return
  if (state.currentSessionId) void useChatStore.getState().loadMessages(state.currentSessionId)
  else useChatStore.getState().clearBubbles()
})

import.meta.hot?.dispose(() => {
  offSessionSelection()
  for (const off of attached.values()) off()
  attached.clear()
})

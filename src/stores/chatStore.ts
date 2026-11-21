import { useComposerDraftStore } from './composerDraftStore'
import { create } from 'zustand'
import type { ChatBubble, Message, SSEEvent, ContentPart } from '@/types'
import * as api from '@/services/api'
import { isSessionWatched, useSessionStore } from '@/stores/sessionStore'
import { useUIStore } from '@/stores/uiStore'
import { mergeHistory, reconcileHistory } from '@/utils/historyMerge'
import { deriveStatus } from '@/utils/toolStatus'

interface SubAgentLive {
  bubbleId: number
  thinkingId: number | null
  assistantId: number | null
  toolIds: Map<string, number>
}

/** 补充被丢弃的原因：任务已完成 / 被停止 / 出错 / 网络失败。 */
export type SupplementDropReason = 'completed' | 'cancelled' | 'error' | 'network'

/** 已提交但尚未被模型采用的补充；run 结束时未采用的会退回输入框。 */
export interface PendingSupplement {
  id: number
  /** 服务端队列 id，用于生效前撤回。 */
  remoteId?: string
  text: string
  attachments?: ContentPart[]
  confirmed: boolean
}

interface SessionChat {
  bubbles: ChatBubble[]
  changesVersion: number
  turnSummaries: api.TurnSummary[]
  contextTokens: number | null
  contextLimit: number
  contextEstimated: boolean
  cacheHitRate: number | null
  loading: boolean
  loadingOlderMessages: boolean
  olderMessagesError: string | null
  hasMoreMessages: boolean
  oldestMessageId: number | null
  statusText: string
  thinkingId: number | null
  assistantId: number | null
  toolIds: Map<string, number>
  subAgents: Map<string, SubAgentLive>
  pendingSupplements: PendingSupplement[]
  rejectedSupplement: { id: number; text: string; attachments?: ContentPart[]; reason: SupplementDropReason } | null
  /** 已暂停发起新工具：正在跑的那批工具会执行完，下一轮等用户。 */
  paused: boolean
}

let bubbleId = 0
const chats = new Map<string, SessionChat>()
const recoveryTimers = new Map<string, ReturnType<typeof setInterval>>()
const controllers = new Map<string, AbortController>()
const nextId = () => ++bubbleId

function emptyChat(): SessionChat {
  return {
    bubbles: [], changesVersion: 0, turnSummaries: [], contextTokens: null, contextLimit: 150000, contextEstimated: true, cacheHitRate: null, loading: false, loadingOlderMessages: false,
    olderMessagesError: null, hasMoreMessages: false, oldestMessageId: null, statusText: '就绪',
    thinkingId: null, assistantId: null, toolIds: new Map(),
    subAgents: new Map(), pendingSupplements: [], rejectedSupplement: null, paused: false,
  }
}

function chatFor(sessionId: string): SessionChat {
  const existing = chats.get(sessionId)
  if (existing) return existing
  const chat = emptyChat()
  chats.set(sessionId, chat)
  return chat
}

function stopBubble(bubble: ChatBubble): ChatBubble {
  return {
    ...bubble,
    loading: false,
    status: bubble.role === 'sub_agent' && bubble.loading ? 'stopped' : bubble.status,
    children: bubble.children?.map(stopBubble),
  }
}

function applyToolEvent(bubbles: ChatBubble[], toolIds: Map<string, number>, event: SSEEvent): ChatBubble[] {
  const existingId = event.tool_call_id ? toolIds.get(event.tool_call_id) : undefined
  const existing = bubbles.find((bubble) => bubble.id === existingId)
  const tool: ChatBubble = existing || {
    id: nextId(), role: 'tool', content: '', loading: true, tool_call_id: event.tool_call_id,
  }
  if (event.tool_call_id) toolIds.set(event.tool_call_id, tool.id)
  const updated = {
    ...tool,
    tool_name: event.name ?? tool.tool_name,
    tool_args: event.args_json ?? tool.tool_args,
    tool_result: event.result ?? tool.tool_result,
    code: event.code ?? tool.code,
    attachments: event.attachments ?? tool.attachments,
    loading: event.type === 'tool_result' ? false : tool.loading,
  }
  return existing ? bubbles.map((bubble) => bubble.id === tool.id ? updated : bubble) : [...bubbles, updated]
}

function messagesToBubbles(messages: Message[]): ChatBubble[] {
  const bubbles: ChatBubble[] = []
  for (const message of messages) {
    const kind = message.kind || message.role
    if (kind === 'supplement') {
      // 补充消息仍显示在右侧，但不作为新一轮的起点。
      bubbles.push({
        id: nextId(),
        role: 'user',
        supplement: true,
        content: message.content,
        attachments: message.attachments,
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
        attachments: message.attachments,
        event_ids: message.event_ids,
        message_id: message.id,
        created_at: message.created_at,
        error: kind === 'error' ? true : undefined,
      })
      continue
    }
    if (kind !== 'tool_call' && kind !== 'tool_result') continue
    const existing = message.tool_call_id
      ? [...bubbles].reverse().find((bubble) => bubble.role === 'tool' && bubble.tool_call_id === message.tool_call_id)
      : undefined
    const tool = existing || {
      id: nextId(), role: 'tool' as const, content: '', message_id: message.id,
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
        sub_session_id: message.sub_session_id, tool_call_id: message.tool_call_id,
        agent_task: typeof agentTask === 'string' ? agentTask : undefined,
        children: messagesToBubbles(message.sub_agent_messages || []),
      })
    }
  }
  return bubbles
}

/** 给气泡算一个跨 DB 快照重建仍稳定的身份，用于复用 React key。 */
function bubbleIdentity(bubble: ChatBubble): string | null {
  if (bubble.sub_session_id) return `sub:${bubble.sub_session_id}`
  if (bubble.tool_call_id) return `tool:${bubble.tool_call_id}`
  if (bubble.message_id != null) return `msg:${bubble.message_id}:${bubble.role}`
  return null
}

/**
 * 恢复轮询每 1.5s 用 DB 快照重建气泡；messagesToBubbles 每条都 nextId()，
 * 若直接替换，turn.id（取用户气泡 id）跟着全变，已稳定的历史轮次会整屏
 * 重新挂载、持续闪烁。这里按稳定身份把旧 id 还给新气泡，内容照常更新，
 * 只有真正新增的消息才拿到新 id，从根上消除外部任务在本端的闪烁。
 */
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
    }
    return reused
  })
}

interface ChatState {
  bubbles: ChatBubble[]
  changesVersion: number
  turnSummaries: api.TurnSummary[]
  contextTokens: number | null
  contextLimit: number
  contextEstimated: boolean
  cacheHitRate: number | null
  loading: boolean
  loadingOlderMessages: boolean
  olderMessagesError: string | null
  hasMoreMessages: boolean
  oldestMessageId: number | null
  messageSessionId: string
  statusText: string
  pendingSupplements: PendingSupplement[]
  rejectedSupplement: { id: number; text: string; attachments?: ContentPart[]; reason: SupplementDropReason } | null
  /** 已暂停发起新工具：正在跑的整批工具会执行完，下一轮等用户。 */
  paused: boolean
  editingMessage: { sessionId: string; messageId: number; content: string; attachments?: ContentPart[] } | null
  loadMessages: (sessionId: string) => Promise<void>
  refreshContextTokens: (sessionId: string) => Promise<void>
  loadOlderMessages: (sessionId: string) => Promise<boolean>
  loadUntilMessage: (sessionId: string, messageId: number) => Promise<void>
  sendMessage: (sessionId: string, text: string, attachments?: ContentPart[]) => Promise<void>
  sendSupplement: (sessionId: string, text: string, attachments?: ContentPart[]) => Promise<boolean>
  pauseSupplements: (sessionId: string) => Promise<boolean>
  resumeSupplements: (sessionId: string) => Promise<void>
  withdrawSupplement: (sessionId: string, pendingId: number) => Promise<boolean>
  consumeRejectedSupplement: (sessionId: string, id: number) => void
  stopMessage: (sessionId: string) => Promise<void>
  retryMessage: (sessionId: string) => Promise<void>
  startEditing: (sessionId: string, messageId: number, content: string) => void
  cancelEditing: () => void
  rewindMessage: (sessionId: string, messageId: number) => Promise<void>
  handleSSEEvent: (sessionId: string, event: SSEEvent) => void
  clearBubbles: () => void
  setStatusText: (text: string) => void
}

function view(chat: SessionChat, sessionId: string) {
  return {
    bubbles: [...chat.bubbles],
    changesVersion: chat.changesVersion,
    turnSummaries: [...chat.turnSummaries],
    contextTokens: chat.contextTokens,
    contextLimit: chat.contextLimit,
    contextEstimated: chat.contextEstimated,
    cacheHitRate: chat.cacheHitRate,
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

  /**
   * 后端是任务状态的唯一权威：SSE 流可能因网络半开/客户端重连而中断，但后端 daemon
   * 线程会一直跑到底并把消息落库。此时前端不能自作主张宣布结束，而应轮询后端
   * running 状态，用 DB 快照持续收敛气泡，直到后端报不 running 才真正收尾。
   * 这样既不会误判“长任务静默=断流”，也不会卡在永久转圈。
   */
  const startRecoveryPoll = (sessionId: string, chat: SessionChat, statusText = '任务运行中（同步中）…') => {
    if (recoveryTimers.has(sessionId)) return
    chat.loading = true
    chat.statusText = statusText
    sync(sessionId)
    let fetching = false
    const timer = setInterval(async () => {
      if (fetching) return
      fetching = true
      try {
        const [history, sessions] = await Promise.all([api.loadMessages(sessionId), api.listSessions()])
        // 只刷新最新一页，已经翻出来的更早历史必须保留，否则轮询会把用户上滑加载的记录冲掉。
        chat.bubbles = reconcileHistory(reuseBubbleIds(messagesToBubbles(history.messages), chat.bubbles), chat.bubbles)
        const running = sessions.sessions.some(s => s.id === sessionId && s.running)
        if (running) {
          chat.loading = true
          chat.statusText = statusText
          sync(sessionId)
        } else {
          // 后端已收尾：用最终快照收敛，结束轮询。
          clearInterval(timer)
          recoveryTimers.delete(sessionId)
          chat.loading = false
          chat.statusText = '就绪'
          useSessionStore.getState().setSessionRunning(sessionId, false, 'completed')
          sync(sessionId)
          void get().refreshContextTokens(sessionId)
        }
      } catch {
        // 网络抖动：下次 tick 重试，不结束轮询、不误判任务状态。
      } finally {
        fetching = false
      }
    }, 1500)
    recoveryTimers.set(sessionId, timer)
  }

  /**
   * 发起一次 Agent 请求并消费它的 SSE 流。发新消息和重试失败轮次走同一条链路，
   * 区别只在请求地址与请求体。
   */
  const runChat = async ({ sessionId, path, body, onStarted }: {
    sessionId: string
    path: string
    body: unknown
    onStarted?: () => void
  }) => {
    const chat = chatFor(sessionId)
    if (chat.loading) return
    chat.loading = true
    chat.statusText = '思考中...'
    chat.thinkingId = null
    chat.assistantId = null
    chat.toolIds.clear()
    chat.subAgents.clear()
    chat.pendingSupplements = []
    chat.paused = false
    useSessionStore.getState().setSessionRunning(sessionId, true)
    // 开跑就把它顶到“最近”最前面：不等任务结束、也不等列表刷新。
    useSessionStore.getState().markSessionTalked(sessionId)
    sync(sessionId)

    const controller = new AbortController()
    controllers.set(sessionId, controller)
    let terminal = false
    try {
      const response = await fetch(`${api.getBackendUrl()}${path}`, {
        method: 'POST', headers: { ...api.backendHeaders(), 'Content-Type': 'application/json' },
        body: JSON.stringify(body), signal: controller.signal,
      })
      if (!response.ok) {
        const detail = await response.text().catch(() => response.statusText)
        get().handleSSEEvent(sessionId, { type: 'error', error: `请求失败: ${response.status} ${detail}` })
        return
      }
      onStarted?.()
      const reader = response.body?.getReader()
      if (!reader) { startRecoveryPoll(sessionId, chat); return }
      const decoder = new TextDecoder()
      let buffer = ''
      while (true) {
        const { done, value } = await reader.read()
        if (done) break
        buffer += decoder.decode(value, { stream: true })
        const lines = buffer.split('\n')
        buffer = lines.pop() || ''
        for (const line of lines) {
          const trimmed = line.trim()
          if (!trimmed.startsWith('data: ')) continue
          try {
            const event = JSON.parse(trimmed.slice(6)) as SSEEvent
            if (event.type === 'finished' || event.type === 'error' || event.type === 'cancelled') terminal = true
            get().handleSSEEvent(sessionId, event)
          } catch (error) {
            window.electronAPI?.logError(`SSE event parse failed: session=${sessionId} error=${String(error)}`)
          }
        }
      }
      if (!terminal && !controller.signal.aborted) {
        // 流关闭却没收到终态：可能后端仍在跑（daemon），不能宣布结束。
        // 转入按后端 running 状态的恢复轮询，由后端决定何时结束。
        startRecoveryPoll(sessionId, chat)
      }
    } catch (error: any) {
      if (error?.name === 'AbortError') {
        // 用户主动停止：stopMessage 已设置终态，这里不再干预。
      } else if (!terminal) {
        // 网络错误/流中断且未收到终态：后端任务可能仍在跑，
        // 转入恢复轮询而不是报错收场。已收到终态则交给既有处理。
        startRecoveryPoll(sessionId, chat)
      }
    } finally {
      const wasCurrent = controllers.get(sessionId) === controller
      if (wasCurrent) controllers.delete(sessionId)
      // 若已进入恢复轮询，loading 与状态由轮询接管；否则刷新一次会话状态。
      if (!recoveryTimers.has(sessionId)) {
        try {
          await useSessionStore.getState().fetchSessions()
        } catch {
          // 本地终态事件已更新该会话状态。
        }
      }
    }
  }

  const updateSubChildren = (chat: SessionChat, bubbleId: number, updater: (children: ChatBubble[]) => ChatBubble[]) => {
    chat.bubbles = chat.bubbles.map((bubble) => bubble.id === bubbleId
      ? { ...bubble, children: updater(bubble.children || []) }
      : bubble)
  }

  return {
    ...view(emptyChat(), ''),
    editingMessage: null,

    loadMessages: async (sessionId) => {
      const cached = chatFor(sessionId)
      // 本端正在推流：本地 SSE 正逐帧渲染 thinking/assistant，这些气泡尚未落库，
      // 用 DB 快照覆盖会把它们冲掉。但必须先确认流还活着——SSE 可能半开（后端 daemon
      // 早已结束、reader.read() 却永久 pending），controller 残留会让这里永远早退，
      // 之后手机端发来的新消息虽然落库、也触发了 message.created，对话区却始终刷不出来。
      // 以后端真实 running 状态为唯一权威：直接查后端，不读被本地 override 污染的值，
      // 因此长任务静默（后端仍 running）不会被误判成断流。
      if (controllers.has(sessionId)) {
        let backendRunning = true
        try {
          const { sessions } = await api.listSessions()
          backendRunning = sessions.some(s => s.id === sessionId && s.running)
        } catch { /* 查不到时保守认为还在跑，绝不误打断正在逐帧渲染的气泡 */ }
        if (backendRunning) {
          set(view(cached, sessionId))
          return
        }
        // 后端已结束但本端 controller 还在：SSE 半开残留。abort 让 runChat 的 read 结束
        // （AbortError 分支不干预状态），同时清掉卡死的 loading / running，让界面退出“处理中”。
        controllers.get(sessionId)?.abort()
        controllers.delete(sessionId)
        cached.loading = false
        cached.statusText = '就绪'
        useSessionStore.getState().setSessionRunning(sessionId, false)
      }
      // 没有残留 controller 时一律用 DB 快照刷新：消息已落库、会话列表时间也更新了，
      // 若还只投影旧缓存，就会表现为对话区始终不显示那条新消息。
      const [{ messages, has_more }, { turns }] = await Promise.all([
        api.loadMessages(sessionId),
        api.loadTurns(sessionId),
      ])
      cached.bubbles = reuseBubbleIds(messagesToBubbles(messages), cached.bubbles)
      cached.turnSummaries = turns
      cached.hasMoreMessages = has_more
      cached.oldestMessageId = messages[0]?.id ?? null
      cached.loadingOlderMessages = false
      cached.olderMessagesError = null
      set(view(cached, sessionId))
      void get().refreshContextTokens(sessionId)
      // 后端仍在运行但本端没有 SSE 流（外部端发起、或本端流中断后重进会话）：
      // 用恢复轮询按后端 running 状态收敛，绝不自作主张宣布结束。
      if (useSessionStore.getState().sessions.some(s => s.id === sessionId && s.running)
          && !controllers.has(sessionId)) {
        startRecoveryPoll(sessionId, cached, '恢复运行中的任务…')
      }
    },

    refreshContextTokens: async (sessionId) => {
      try {
        const { tokens, context_limit, estimated, cache_hit_rate } = await api.getContextTokens(sessionId)
        const chat = chatFor(sessionId)
        chat.contextTokens = Number.isFinite(tokens) ? tokens : null
        chat.contextLimit = Number.isFinite(context_limit) && context_limit > 0 ? context_limit : 150000
        chat.contextEstimated = estimated !== false
        chat.cacheHitRate = typeof cache_hit_rate === 'number' && Number.isFinite(cache_hit_rate) ? cache_hit_rate : null
        sync(sessionId)
      } catch {
        // Context estimation is supplementary; a missing model or a transient error
        // should not interrupt the conversation UI.
      }
    },

    loadOlderMessages: async (sessionId) => {
      const chat = chatFor(sessionId)
      // 任务运行中也要允许翻历史：loading 只限制发送，不限制读取更早消息。
      if (chat.loadingOlderMessages || !chat.hasMoreMessages || chat.oldestMessageId === null) return false
      chat.loadingOlderMessages = true
      chat.olderMessagesError = null
      sync(sessionId)
      try {
        const { messages, has_more } = await api.loadMessages(sessionId, chat.oldestMessageId)
        chat.bubbles = mergeHistory(messagesToBubbles(messages), chat.bubbles)
        chat.hasMoreMessages = has_more
        chat.oldestMessageId = messages[0]?.id ?? chat.oldestMessageId
        return messages.length > 0
      } catch (error) {
        chat.olderMessagesError = error instanceof Error && error.message ? error.message : '更早消息加载失败'
        return false
      } finally {
        chat.loadingOlderMessages = false
        sync(sessionId)
      }
    },

    loadUntilMessage: async (sessionId, messageId) => {
      const chat = chatFor(sessionId)
      while (!chat.bubbles.some((bubble) => bubble.message_id === messageId) && chat.hasMoreMessages) {
        const loaded = await get().loadOlderMessages(sessionId)
        if (!loaded) break
      }
    },

    sendMessage: async (sessionId, text, attachments = []) => {
      const title = useSessionStore.getState().sessions.find((session) => session.id === sessionId)?.title || ''
      const shouldGenerateTitle = ['默认会话', '新会话', ''].includes(title.trim())
      await runChat({ sessionId, path: `/api/sessions/${sessionId}/messages`, body: { text, attachments }, onStarted: () => {
        if (!shouldGenerateTitle) return
        void api.generateSessionTitle(sessionId, text).then(({ title: generated }) => {
          const sessionStore = useSessionStore.getState()
          const currentTitle = sessionStore.sessions.find((session) => session.id === sessionId)?.title.trim()
          if (generated && (currentTitle === '' || currentTitle === '默认会话' || currentTitle === '新会话')) {
            sessionStore.updateSessionTitle(sessionId, generated)
          }
        }).catch(() => undefined)
      } })
    },

    retryMessage: async (sessionId) => {
      const chat = chatFor(sessionId)
      if (chat.loading) return
      // 与 ChatPanel 同一口径：末尾是一条有内容、非错误、已结束的助手正文才算正常结束。
      // 停在工具调用/工具结果、失败、停止或半截文本的轮次都接着本轮上下文续跑。
      const last = chat.bubbles[chat.bubbles.length - 1]
      const endsWithAnswer = Boolean(
        last && last.role === 'assistant' && !last.error && !last.loading && last.content?.trim(),
      )
      if (!last || endsWithAnswer) {
        useUIStore.getState().showNotice('只有未正常结束的轮次可以重试', 'error')
        return
      }
      // 后端重试前会撤掉末尾的失败记录（重试再失败会重新落一条），
      // 这里先摘掉本地失败气泡，否则重试成功后这一轮仍显示“执行失败”。
      while (chat.bubbles.length && chat.bubbles[chat.bubbles.length - 1].error) {
        chat.bubbles = chat.bubbles.slice(0, -1)
      }
      sync(sessionId)
      await runChat({ sessionId, path: `/api/sessions/${sessionId}/retry`, body: {} })
    },

    stopMessage: async (sessionId) => {
      let cancelStatus = 'stopping'
      // 停止优先于补充：SSE 会被本地中断，收不到后端的 supplement_rejected，
      // 所以未应用的补充在这里直接退回输入框，不丢用户输入。
      const chat = chatFor(sessionId)
      const dropped = chat.pendingSupplements
      chat.pendingSupplements = []
      if (dropped.length) {
        chat.rejectedSupplement = {
          id: nextId(),
          text: dropped.map((item) => item.text).join('\n'),
          attachments: dropped.flatMap((item) => item.attachments || []),
          reason: 'cancelled',
        }
      }
      try { cancelStatus = (await api.cancelMessage(sessionId)).status } catch { /* best effort */ }
      controllers.get(sessionId)?.abort()
      controllers.delete(sessionId)
      const finishStop = () => {
        chat.loading = false
        chat.paused = false
        chat.statusText = '已停止'
        chat.changesVersion += 1
        chat.bubbles = chat.bubbles.map(stopBubble)
        chat.subAgents.clear()
        useSessionStore.getState().setSessionRunning(sessionId, false, 'stopped')
        sync(sessionId)
      }
      if (cancelStatus === 'nothing') {
        finishStop()
        return
      }
      chat.statusText = '停止中...'
      sync(sessionId)
      for (let attempt = 0; attempt < 120; attempt += 1) {
        await new Promise((resolve) => window.setTimeout(resolve, 500))
        try {
          const { sessions } = await api.listSessions()
          if (!sessions.some((session) => session.id === sessionId && session.running)) {
            finishStop()
            return
          }
        } catch { /* keep waiting for backend cleanup */ }
      }
    },

    sendSupplement: async (sessionId, text, attachments = []) => {
      const chat = chatFor(sessionId)
      if (!chat.loading) return false
      const id = nextId()
      // 先本地占位，收到 supplement_received / rejected 再收口，
      // 网络失败时就地退回，不会出现“点了没反应”。
      const pending: PendingSupplement = { id, text, attachments, confirmed: false }
      chat.pendingSupplements = [...chat.pendingSupplements, pending]
      // 提交补充就等于“看完了、给方向了”：服务端会自行放开暂停，本地同步清掉。
      chat.paused = false
      sync(sessionId)
      try {
        const result = await api.sendSupplement(sessionId, text, attachments)
        chat.pendingSupplements = chat.pendingSupplements.map((item) => (
          item.id === id ? { ...item, remoteId: result.id, confirmed: true } : item
        ))
        sync(sessionId)
        return true
      } catch (error) {
        chat.pendingSupplements = chat.pendingSupplements.filter((item) => item.id !== id)
        chat.rejectedSupplement = { id, text, attachments, reason: 'network' }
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
        await api.pauseSession(sessionId)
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
      try { await api.resumeSession(sessionId) } catch { /* 任务已结束 */ }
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
      set({ editingMessage: { sessionId, messageId, content, attachments: chatFor(sessionId).bubbles.find(b => b.message_id === messageId)?.attachments } })
    },

    cancelEditing: () => set({ editingMessage: null }),

    rewindMessage: async (sessionId, messageId) => {
      await api.rewindMessage(sessionId, messageId)
      set({ editingMessage: null })
      await get().loadMessages(sessionId)
    },

    handleSSEEvent: (sessionId, event) => {
      const chat = chatFor(sessionId)

      if (event.type === 'sub_agent_start' && event.sub_session_id) {
        const bubbleId = nextId()
        chat.subAgents.set(event.sub_session_id, { bubbleId, thinkingId: null, assistantId: null, toolIds: new Map() })
        const bubble: ChatBubble = {
          id: bubbleId, role: 'sub_agent', content: event.agent_type || 'explore',
          sub_session_id: event.sub_session_id, tool_call_id: event.parent_tool_call_id,
          agent_task: event.task, loading: true, children: [],
        }
        const parentIndex = event.parent_tool_call_id
          ? chat.bubbles.findIndex((item) => item.role === 'tool' && item.tool_call_id === event.parent_tool_call_id)
          : -1
        if (parentIndex < 0) chat.bubbles.push(bubble)
        else chat.bubbles.splice(parentIndex + 1, 0, bubble)
        sync(sessionId)
        return
      }

      if (event.source === 'sub_agent') {
        const subSessionId = event.sub_session_id
        if (!subSessionId) return
        const agent = chat.subAgents.get(subSessionId)
        if (!agent) return
        if (event.type === 'sub_agent_end') {
          chat.bubbles = chat.bubbles.map((bubble) => bubble.id === agent.bubbleId
            ? { ...bubble, loading: false, status: event.status, final_text: event.final_text }
            : bubble)
          chat.subAgents.delete(subSessionId)
        } else if (event.type === 'thinking_start' || event.type === 'text_start') {
          const id = nextId()
          if (event.type === 'thinking_start') agent.thinkingId = id
          else agent.assistantId = id
          updateSubChildren(chat, agent.bubbleId, (children) => [...children, { id, role: event.type === 'thinking_start' ? 'thinking' : 'assistant', content: '', loading: true }])
        } else if (event.type === 'thinking_delta' || event.type === 'text_delta') {
          const id = event.type === 'thinking_delta' ? agent.thinkingId : agent.assistantId
          updateSubChildren(chat, agent.bubbleId, (children) => children.map((bubble) => bubble.id === id ? { ...bubble, content: bubble.content + (event.text || '') } : bubble))
        } else if (event.type === 'thinking_end' || event.type === 'text_end') {
          const id = event.type === 'thinking_end' ? agent.thinkingId : agent.assistantId
          updateSubChildren(chat, agent.bubbleId, (children) => children.map((bubble) => bubble.id === id ? { ...bubble, loading: false } : bubble))
          if (event.type === 'thinking_end') agent.thinkingId = null
          else agent.assistantId = null
        } else if (event.type === 'tool_call' || event.type === 'tool_result') {
          updateSubChildren(chat, agent.bubbleId, (children) => applyToolEvent(children, agent.toolIds, event))
        } else if (event.type === 'tool_call_start') {
          const id = nextId()
          if (event.tool_call_id) agent.toolIds.set(event.tool_call_id, id)
          updateSubChildren(chat, agent.bubbleId, (children) => [...children, { id, role: 'tool', content: '', loading: true, tool_name: event.name, tool_call_id: event.tool_call_id }])
        }
        sync(sessionId)
        return
      }

      switch (event.type) {
        case 'usage': {
          const tokens = event.prompt_tokens
          if (typeof tokens === 'number' && Number.isFinite(tokens) && tokens > 0) {
            chat.contextTokens = tokens
            chat.contextEstimated = false
            chat.cacheHitRate = typeof event.cached_tokens === 'number' && Number.isFinite(event.cached_tokens)
              ? Math.min(1, Math.max(0, event.cached_tokens / tokens)) : null
          }
          break
        }
        case 'changes_updated':
          chat.changesVersion += 1
          break
        case 'user_message':
          useComposerDraftStore.getState().clear(sessionId)
          // 一开始对话就把它顶到“最近”最前面（列表的 last_message_at 要等请求结束才刷新）。
          useSessionStore.getState().markSessionTalked(sessionId)
          chat.bubbles.push({ id: nextId(), role: 'user', content: event.text || '', attachments: event.attachments, message_id: event.message_id, created_at: Date.now() / 1000 })
          if (event.message_id) {
            chat.turnSummaries = [...chat.turnSummaries, {
              id: event.message_id,
              content: event.text || '',
              created_at: Date.now() / 1000,
            }]
          }
          break
        case 'tool_call':
        case 'tool_result': {
          chat.bubbles = applyToolEvent(chat.bubbles, chat.toolIds, event)
          break
        }
        case 'interaction_updated':
          window.dispatchEvent(new Event('selp-interactions'))
          break
        case 'thinking_start':
          chat.thinkingId = nextId()
          chat.bubbles.push({ id: chat.thinkingId, role: 'thinking', content: '', loading: true })
          break
        case 'thinking_delta':
          chat.bubbles = chat.bubbles.map((bubble) => bubble.id === chat.thinkingId ? { ...bubble, content: bubble.content + (event.text || '') } : bubble)
          break
        case 'thinking_end':
          chat.bubbles = chat.bubbles.map((bubble) => bubble.id === chat.thinkingId ? { ...bubble, loading: false } : bubble)
          chat.thinkingId = null
          break
        case 'text_start':
          chat.assistantId = nextId()
          chat.bubbles.push({ id: chat.assistantId, role: 'assistant', content: '', loading: true, created_at: Date.now() / 1000 })
          break
        case 'text_delta':
          chat.bubbles = chat.bubbles.map((bubble) => bubble.id === chat.assistantId ? { ...bubble, content: bubble.content + (event.text || '') } : bubble)
          break
        case 'text_end':
          chat.bubbles = chat.bubbles.map((bubble) => bubble.id === chat.assistantId ? { ...bubble, loading: false } : bubble)
          chat.assistantId = null
          break
        case 'memory_used':
          chat.bubbles = chat.bubbles.map((bubble) => bubble.id === chat.assistantId
            ? { ...bubble, event_ids: event.event_ids } : bubble)
          break
        case 'tool_call_start': {
          const id = nextId()
          if (event.tool_call_id) chat.toolIds.set(event.tool_call_id, id)
          chat.bubbles.push({ id, role: 'tool', content: '', loading: true, tool_name: event.name, tool_call_id: event.tool_call_id })
          break
        }
        case 'compact_start': chat.statusText = '上下文压缩中'; break
        case 'compact_end': chat.statusText = '思考中...'; break
        case 'supplement_received': {
          // 入队确认：服务端队列 id 用于生效前撤回。
          // 优先按 id 对齐（HTTP 响应可能已先回填），否则认最早的未确认项。
          const matched = event.id ? chat.pendingSupplements.findIndex((item) => item.remoteId === event.id) : -1
          const index = matched >= 0 ? matched : chat.pendingSupplements.findIndex((item) => !item.confirmed)
          if (index >= 0) {
            chat.pendingSupplements = chat.pendingSupplements.map((item, i) => (
              i === index ? { ...item, confirmed: true, remoteId: event.id ?? item.remoteId } : item
            ))
          }
          break
        }
        case 'supplement_withdrawn': {
          chat.pendingSupplements = chat.pendingSupplements.filter((item) => item.remoteId !== event.id)
          break
        }
        case 'supplement_applied': {
          // 生效：按队列 id（老数据退回按文字）去掉待生效项，并在当前轮尾部补上气泡。
          const index = chat.pendingSupplements.findIndex((item) => (
            event.id ? item.remoteId === event.id : item.text === (event.text || '')
          ))
          if (index >= 0) {
            chat.pendingSupplements = [
              ...chat.pendingSupplements.slice(0, index),
              ...chat.pendingSupplements.slice(index + 1),
            ]
          }
          chat.bubbles.push({
            id: nextId(), role: 'user', supplement: true,
            content: event.text || '', attachments: event.attachments,
            message_id: event.message_id, created_at: Date.now() / 1000,
          })
          useSessionStore.getState().markSessionTalked(sessionId)
          break
        }
        case 'supplement_rejected': {
          const index = chat.pendingSupplements.findIndex((item) => (
            event.id ? item.remoteId === event.id : item.text === (event.text || '')
          ))
          const rejected = index < 0 ? chat.pendingSupplements[0] : chat.pendingSupplements[index]
          chat.pendingSupplements = index < 0
            ? chat.pendingSupplements.slice(1)
            : [...chat.pendingSupplements.slice(0, index), ...chat.pendingSupplements.slice(index + 1)]
          // 没生效：把文字退回补充面板，不凭空丢掉用户的输入。
          chat.rejectedSupplement = {
            id: rejected?.id ?? nextId(),
            text: event.text || rejected?.text || '',
            attachments: event.attachments ?? rejected?.attachments,
            reason: (event.reason as SupplementDropReason) || 'cancelled',
          }
          break
        }
        case 'finished': {
          const wasRunning = chat.loading
          chat.loading = false
          chat.paused = false
          chat.statusText = '就绪'
          // 未生效的补充不在这里清：后端会在 finished 之后逐条发 supplement_rejected，
          // 由那个分支把文字退回补充面板；提前清空会让退回拿不到原文。
          if (chat.bubbles.length && chat.bubbles[chat.bubbles.length - 1].role !== 'user') {
            const last = chat.bubbles.length - 1
            chat.bubbles[last] = { ...chat.bubbles[last], created_at: Date.now() / 1000 }
          }
          useSessionStore.getState().setSessionRunning(sessionId, false, wasRunning ? 'completed' : undefined)
          void get().refreshContextTokens(sessionId)
          if (wasRunning) {
            const sessionState = useSessionStore.getState()
            const currentTaskVisible = isSessionWatched(sessionId)
            const title = sessionState.sessions.find((session) => session.id === sessionId)?.title || '会话任务已完成'
            window.electronAPI?.notifyTaskCompleted(sessionId, title, currentTaskVisible)
          }
          break
        }
        case 'cancelled':
          chat.loading = false
          chat.paused = false
          chat.statusText = '已停止'
          // 停止时未生效的补充退回面板（本地停止路径已在 stopMessage 里处理）。
          if (chat.pendingSupplements.length) {
            chat.rejectedSupplement = {
              id: nextId(),
              text: chat.pendingSupplements.map((item) => item.text).join('\n'),
              attachments: chat.pendingSupplements.flatMap((item) => item.attachments || []),
              reason: 'cancelled',
            }
          }
          chat.pendingSupplements = []
          chat.bubbles = chat.bubbles.map(stopBubble)
          chat.subAgents.clear()
          useSessionStore.getState().setSessionRunning(sessionId, false, 'stopped')
          void get().refreshContextTokens(sessionId)
          break
        case 'error': {
          const wasRunning = chat.loading
          chat.loading = false
          chat.paused = false
          chat.statusText = '错误'
          // 出错时未生效的补充退回面板，不丢用户输入。
          if (chat.pendingSupplements.length) {
            chat.rejectedSupplement = {
              id: nextId(),
              text: chat.pendingSupplements.map((item) => item.text).join('\n'),
              attachments: chat.pendingSupplements.flatMap((item) => item.attachments || []),
              reason: 'error',
            }
          }
          chat.pendingSupplements = []
          chat.bubbles = chat.bubbles.map(stopBubble)
          chat.subAgents.clear()
          if (event.error) chat.bubbles.push({ id: nextId(), role: 'assistant', error: true, content: event.error, created_at: Date.now() / 1000 })
          useSessionStore.getState().setSessionRunning(sessionId, false, 'error')
          void get().refreshContextTokens(sessionId)
          if (wasRunning) {
            const sessionState = useSessionStore.getState()
            const currentTaskVisible = isSessionWatched(sessionId)
            const title = sessionState.sessions.find((session) => session.id === sessionId)?.title || '会话任务执行失败'
            window.electronAPI?.notifyTaskFailed(sessionId, title, currentTaskVisible)
          }
          break
        }
      }
      sync(sessionId)
    },

    clearBubbles: () => {
      const sessionId = useSessionStore.getState().currentSessionId
      if (!sessionId) {
        set({ ...view(emptyChat(), ''), editingMessage: null })
        return
      }
      const chat = emptyChat()
      chats.set(sessionId, chat)
      set({ ...view(chat, sessionId), editingMessage: null })
    },

    setStatusText: (text) => {
      const sessionId = useSessionStore.getState().currentSessionId
      if (sessionId) chatFor(sessionId).statusText = text
      set({ statusText: text })
    },
  }
})

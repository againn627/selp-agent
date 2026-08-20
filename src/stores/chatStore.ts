import { create } from 'zustand'
import type { ChatBubble, SSEEvent, Message } from '@/types'
import * as api from '@/services/api'
import { useSessionStore } from '@/stores/sessionStore'

// 模块级追踪变量（非响应式，不放入 store state）
let abortController: AbortController | null = null
let bubbleIdCounter = 0
let currentThinkingId: number | null = null
let currentAssistantId: number | null = null
const toolBubbleMap = new Map<string, number>()
let subAgentContainerId: number | null = null

function nextId(): number { return ++bubbleIdCounter }

function stopBubble(bubble: ChatBubble): ChatBubble {
  return {
    ...bubble,
    loading: false,
    status: bubble.role === 'sub_agent' && bubble.loading ? 'stopped' : bubble.status,
    children: bubble.children?.map(stopBubble),
  }
}

function messagesToBubbles(messages: Message[]): ChatBubble[] {
  const bubbles: ChatBubble[] = []
  const appendSubAgent = (message: Message, toolBubble: ChatBubble) => {
    if (!message.sub_agent_messages) return
    const children = messagesToBubbles(message.sub_agent_messages)
    const alreadyAdded = bubbles.some(
      (bubble) => bubble.role === 'sub_agent' && bubble.tool_call_id === message.tool_call_id,
    )
    if (!alreadyAdded) {
      bubbles.push({
        id: nextId(),
        role: 'sub_agent',
        content: 'explore',
        loading: false,
        status: 'success',
        agent_type: 'explore',
        tool_call_id: message.tool_call_id,
        children,
      })
    }
    toolBubble.children = undefined
  }

  for (const msg of messages) {
    const kind = msg.kind || msg.role
    if (kind === 'user') {
      bubbles.push({ id: nextId(), role: 'user', content: msg.content, message_id: msg.id, created_at: msg.created_at })
    } else if (kind === 'thinking') {
      bubbles.push({ id: nextId(), role: 'thinking', content: msg.content, message_id: msg.id, created_at: msg.created_at })
    } else if (kind === 'assistant') {
      bubbles.push({ id: nextId(), role: 'assistant', content: msg.content, message_id: msg.id, created_at: msg.created_at })
    } else if (kind === 'tool_call' || kind === 'tool_result') {
      const toolArgs = typeof msg.tool_args === 'string'
        ? msg.tool_args
        : JSON.stringify(msg.tool_args || {})
      if (kind === 'tool_call') {
        const toolBubble: ChatBubble = {
          id: nextId(), role: 'tool', content: '', message_id: msg.id,
          tool_name: msg.tool_name, tool_args: toolArgs, tool_result: msg.tool_result,
          tool_call_id: msg.tool_call_id,
          created_at: msg.created_at,
        }
        bubbles.push(toolBubble)
        appendSubAgent(msg, toolBubble)
      } else {
        const target = bubbles
          .slice()
          .reverse()
          .find((bubble) => bubble.role === 'tool' && bubble.tool_call_id && bubble.tool_call_id === msg.tool_call_id)
        if (target) {
          target.tool_result = msg.tool_result || msg.content
          if (!target.tool_name) target.tool_name = msg.tool_name
          appendSubAgent(msg, target)
        } else {
          const toolBubble: ChatBubble = {
            id: nextId(), role: 'tool', content: '', message_id: msg.id,
            tool_name: msg.tool_name, tool_args: toolArgs, tool_result: msg.tool_result || msg.content,
            tool_call_id: msg.tool_call_id,
            created_at: msg.created_at,
          }
          bubbles.push(toolBubble)
          appendSubAgent(msg, toolBubble)
        }
      }
    }
  }
  return bubbles
}

function mergeHistoricalBubbles(older: ChatBubble[], current: ChatBubble[]): ChatBubble[] {
  const merged: ChatBubble[] = []
  const toolsByCallId = new Map<string, ChatBubble>()

  for (const source of [...older, ...current]) {
    const bubble = { ...source }
    if (bubble.role === 'tool' && bubble.tool_call_id) {
      const existing = toolsByCallId.get(bubble.tool_call_id)
      if (existing) {
        existing.tool_name ||= bubble.tool_name
        existing.tool_args ||= bubble.tool_args
        existing.tool_result ||= bubble.tool_result
        continue
      }
      toolsByCallId.set(bubble.tool_call_id, bubble)
    }
    merged.push(bubble)
  }
  return merged
}

// 子 Agent 内部事件追踪
let subThinkingId: number | null = null
let subAssistantId: number | null = null
const subToolMap = new Map<string, number>()

interface ChatState {
  bubbles: ChatBubble[]
  loading: boolean
  loadingOlderMessages: boolean
  hasMoreMessages: boolean
  oldestMessageId: number | null
  messageSessionId: string
  statusText: string

  loadMessages: (sessionId: string) => Promise<void>
  loadOlderMessages: (sessionId: string) => Promise<boolean>
  sendMessage: (sessionId: string, text: string) => Promise<void>
  stopMessage: (sessionId: string) => Promise<void>
  handleSSEEvent: (event: SSEEvent) => void
  clearBubbles: () => void
  setStatusText: (text: string) => void
}

export const useChatStore = create<ChatState>((set, get) => ({
  bubbles: [],
  loading: false,
  loadingOlderMessages: false,
  hasMoreMessages: false,
  oldestMessageId: null,
  messageSessionId: '',
  statusText: '就绪',

  loadMessages: async (sessionId: string) => {
    const { messages, has_more } = await api.loadMessages(sessionId)
    set({
      bubbles: messagesToBubbles(messages),
      loadingOlderMessages: false,
      hasMoreMessages: has_more,
      oldestMessageId: messages[0]?.id ?? null,
      messageSessionId: sessionId,
    })
  },

  loadOlderMessages: async (sessionId: string) => {
    const state = get()
    if (
      state.loading
      || state.loadingOlderMessages
      || !state.hasMoreMessages
      || state.oldestMessageId === null
      || state.messageSessionId !== sessionId
    ) return false

    const beforeId = state.oldestMessageId
    set({ loadingOlderMessages: true })
    try {
      const { messages, has_more } = await api.loadMessages(sessionId, beforeId)
      if (get().messageSessionId !== sessionId) return false
      set((current) => ({
        bubbles: mergeHistoricalBubbles(messagesToBubbles(messages), current.bubbles),
        hasMoreMessages: has_more,
        oldestMessageId: messages[0]?.id ?? current.oldestMessageId,
      }))
      return messages.length > 0
    } finally {
      if (get().messageSessionId === sessionId) set({ loadingOlderMessages: false })
    }
  },

  sendMessage: async (sessionId: string, text: string) => {
    if (abortController) abortController.abort()
    currentThinkingId = null
    currentAssistantId = null
    toolBubbleMap.clear()
    subAgentContainerId = null

    set({ loading: true, statusText: '思考中...' })
    const currentTitle = useSessionStore.getState().sessions.find((session) => session.id === sessionId)?.title || ''
    const shouldGenerateTitle = ['默认会话', '新会话', ''].includes(currentTitle.trim())

    const controller = new AbortController()
    abortController = controller

    try {
      const res = await fetch(`${api.getBackendUrl()}/api/sessions/${sessionId}/messages`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text }),
        signal: controller.signal,
      })
      if (!res.ok) {
        const errText = await res.text().catch(() => res.statusText)
        get().handleSSEEvent({ type: 'error', error: `请求失败: ${res.status} ${errText}` })
        return
      }

      // 标题请求独立于 SSE 流。消息接口返回成功时后端已经完成首条消息入库，
      // 此时发起标题接口不会依赖某个流事件是否被前端解析到。
      if (shouldGenerateTitle) {
        void api.generateSessionTitle(sessionId, text)
          .then(({ title }) => {
            if (title) useSessionStore.getState().updateSessionTitle(sessionId, title)
          })
          .catch(() => { /* title generation must not affect chat */ })
      }

      const reader = res.body?.getReader()
      if (!reader) { get().handleSSEEvent({ type: 'error', error: '无法读取响应流' }); return }

      const decoder = new TextDecoder()
      let buffer = ''
      let terminalEventReceived = false
      while (true) {
        const { done, value } = await reader.read()
        if (done) break
        buffer += decoder.decode(value, { stream: true })
        const lines = buffer.split('\n')
        buffer = lines.pop() || ''
        for (const line of lines) {
          const trimmed = line.trim()
          if (!trimmed || !trimmed.startsWith('data: ')) continue
          try {
            const event = JSON.parse(trimmed.slice(6)) as SSEEvent
            if (event.type === 'finished' || event.type === 'error') terminalEventReceived = true
            get().handleSSEEvent(event)
          } catch (err) {
            window.electronAPI?.logError(
              `SSE event parse failed: session=${sessionId} error=${String(err)} line=${trimmed.slice(0, 1000)}`,
            )
          }
        }
      }
      if (!terminalEventReceived && !controller.signal.aborted) {
        window.electronAPI?.logError(
          `Chat stream ended without terminal event: session=${sessionId}`,
        )
        get().handleSSEEvent({ type: 'error', error: '服务器连接已断开，未收到完整响应' })
      }
    } catch (err: any) {
      if (err.name === 'AbortError') return
      window.electronAPI?.logError(
        `Chat stream failed: session=${sessionId} name=${err?.name || 'Error'} message=${err?.message || String(err)} stack=${err?.stack || ''}`,
      )
      get().handleSSEEvent({ type: 'error', error: err?.message || String(err) })
    } finally {
      abortController = null
    }
  },

  stopMessage: async (sessionId: string) => {
    if (abortController) { abortController.abort(); abortController = null }
    currentThinkingId = null
    currentAssistantId = null
    subThinkingId = null
    subAssistantId = null
    subAgentContainerId = null
    toolBubbleMap.clear()
    subToolMap.clear()
    set({
      loading: false,
      statusText: '已停止',
      bubbles: get().bubbles.map(stopBubble),
    })
    try { await api.cancelMessage(sessionId) } catch { /* ignore */ }
  },

  handleSSEEvent: (event: SSEEvent) => {
    if (event.type === 'sub_agent_start') {
      const bubbles = get().bubbles
      const id = nextId()
      subAgentContainerId = id
      set({ bubbles: [...bubbles, {
        id,
        role: 'sub_agent',
        content: event.agent_type || 'explore',
        loading: true,
        agent_type: event.agent_type,
        children: [],
      }] })
      return
    }

    // ── 子 Agent 事件路由 ──
    if (event.source === 'sub_agent') {
      // finished/error 由 sub_agent_end 处理，忽略
      if (event.type === 'finished' || event.type === 'error') return

      if (event.type === 'sub_agent_end') {
        if (subAgentContainerId !== null) {
          const cid = subAgentContainerId
          set({
            bubbles: get().bubbles.map(b => b.id === cid
              ? { ...b, loading: false, status: event.status, final_text: event.final_text }
              : b),
          })
          subAgentContainerId = null
          subThinkingId = null
          subAssistantId = null
          subToolMap.clear()
        }
        return
      }

      if (subAgentContainerId === null) return
      const cid = subAgentContainerId

      const updateContainer = (updater: (children: ChatBubble[]) => ChatBubble[]) => {
        set({
          bubbles: get().bubbles.map(b => b.id === cid
            ? { ...b, children: updater(b.children || []) }
            : b),
        })
      }

      switch (event.type) {
        case 'thinking_start':
          subThinkingId = nextId()
          updateContainer(c => [...c, { id: subThinkingId!, role: 'thinking', content: '', loading: true }])
          break
        case 'thinking_delta':
          if (subThinkingId !== null) {
            updateContainer(c => c.map(b => b.id === subThinkingId ? { ...b, content: b.content + (event.text || '') } : b))
          }
          break
        case 'thinking_end':
          if (subThinkingId !== null) {
            updateContainer(c => c.map(b => b.id === subThinkingId ? { ...b, loading: false } : b))
            subThinkingId = null
          }
          break
        case 'text_start':
          subAssistantId = nextId()
          updateContainer(c => [...c, { id: subAssistantId!, role: 'assistant', content: '', loading: true }])
          break
        case 'text_delta':
          if (subAssistantId !== null) {
            updateContainer(c => c.map(b => b.id === subAssistantId ? { ...b, content: b.content + (event.text || '') } : b))
          }
          break
        case 'text_end':
          if (subAssistantId !== null) {
            updateContainer(c => c.map(b => b.id === subAssistantId ? { ...b, loading: false } : b))
            subAssistantId = null
          }
          break
        case 'tool_call_start':
          const tid = nextId()
          if (event.tool_call_id) subToolMap.set(event.tool_call_id, tid)
          updateContainer(c => [...c, { id: tid, role: 'tool', content: '', loading: true, tool_name: event.name, tool_call_id: event.tool_call_id }])
          break
        case 'tool_call':
          const tcId = event.tool_call_id
          const tbid = tcId ? subToolMap.get(tcId) : null
          if (tbid !== null && tbid !== undefined) {
            updateContainer(c => c.map(b => b.id === tbid ? { ...b, tool_name: event.name, tool_args: event.args_json } : b))
          }
          break
        case 'tool_result':
          const rTcId = event.tool_call_id
          const rBid = rTcId ? subToolMap.get(rTcId) : null
          if (rBid !== null && rBid !== undefined) {
            updateContainer(c => c.map(b => b.id === rBid ? { ...b, tool_result: event.result, loading: false, tool_name: event.name || b.tool_name } : b))
          }
          break
      }
      return
    }

    const bubbles = get().bubbles
    switch (event.type) {
      case 'user_message': {
        set({ bubbles: [...bubbles, { id: nextId(), role: 'user', content: event.text || '', message_id: event.message_id, created_at: Date.now() / 1000 }] })
        break
      }
      case 'thinking_start': {
        const id = nextId()
        currentThinkingId = id
        set({ bubbles: [...bubbles, { id, role: 'thinking', content: '', loading: true }] })
        break
      }
      case 'thinking_delta': {
        if (currentThinkingId !== null) {
          set({ bubbles: bubbles.map(b => b.id === currentThinkingId ? { ...b, content: b.content + (event.text || '') } : b) })
        }
        break
      }
      case 'thinking_end': {
        if (currentThinkingId !== null) {
          set({ bubbles: bubbles.map(b => b.id === currentThinkingId ? { ...b, loading: false } : b) })
          currentThinkingId = null
        }
        break
      }
      case 'text_start': {
        const id = nextId()
        currentAssistantId = id
        set({ bubbles: [...bubbles, { id, role: 'assistant', content: '', loading: true, created_at: Date.now() / 1000 }] })
        break
      }
      case 'text_delta': {
        if (currentAssistantId !== null) {
          set({ bubbles: bubbles.map(b => b.id === currentAssistantId ? { ...b, content: b.content + (event.text || '') } : b) })
        }
        break
      }
      case 'text_end': {
        if (currentAssistantId !== null) {
          set({ bubbles: bubbles.map(b => b.id === currentAssistantId ? { ...b, loading: false } : b) })
          currentAssistantId = null
        }
        break
      }
      case 'tool_call_start': {
        const id = nextId()
        if (event.tool_call_id) toolBubbleMap.set(event.tool_call_id, id)
        set({ bubbles: [...bubbles, { id, role: 'tool', content: '', loading: true, tool_name: event.name, tool_call_id: event.tool_call_id }] })
        break
      }
      case 'tool_call': {
        const tcId = event.tool_call_id
        const bid = tcId ? toolBubbleMap.get(tcId) : null
        if (bid !== null && bid !== undefined) {
          set({ bubbles: bubbles.map(b => b.id === bid ? { ...b, tool_name: event.name, tool_args: event.args_json } : b) })
        }
        break
      }
      case 'tool_result': {
        const tcId = event.tool_call_id
        const bid = tcId ? toolBubbleMap.get(tcId) : null
        if (bid !== null && bid !== undefined) {
          set({ bubbles: bubbles.map(b => b.id === bid ? { ...b, tool_result: event.result, loading: false, tool_name: event.name || b.tool_name } : b) })
        }
        break
      }
      case 'compact_start': {
        set({ statusText: '上下文压缩中' })
        break
      }
      case 'compact_end': {
        set({ statusText: '思考中...' })
        break
      }
      case 'turn_warning': {
        const turn = event.turn || 50
        set({
          bubbles: [...get().bubbles, {
            id: nextId(),
            role: 'assistant',
            content: `⚠️ 已进行 ${turn} 轮对话，当前上下文较长。建议开启新会话以获得更好的效果。`,
            loading: false,
          }],
        })
        break
      }
      case 'finished': {
        set({ loading: false, statusText: '就绪' })
        currentThinkingId = null
        currentAssistantId = null
        break
      }
      case 'error': {
        set({ loading: false, statusText: '错误' })
        if (event.error) {
          set({ bubbles: [...get().bubbles, { id: nextId(), role: 'assistant', content: `⚠️ ${event.error}`, loading: false }] })
        }
        break
      }
    }
  },

  clearBubbles: () => {
    currentThinkingId = null
    currentAssistantId = null
    toolBubbleMap.clear()
    subAgentContainerId = null
    set({
      bubbles: [],
      loadingOlderMessages: false,
      hasMoreMessages: false,
      oldestMessageId: null,
      messageSessionId: '',
      statusText: '就绪',
    })
  },

  setStatusText: (text: string) => set({ statusText: text }),
}))

import { useCallback, useEffect, useRef, useState } from 'react'
import * as api from './api'
import type { AgentEvent, HistoryMessage, Session, TimelineItem, RunInfo } from './types'
import { normalizeToolName, argsPreview, toolDisplay, toolSummary, isToolFailed } from './tools'
import { loadTimelineCache, saveTimelineCache } from './sessionCache'

type Phase = 'idle' | 'loading' | 'streaming' | 'reconnecting' | 'done'

const DEFAULT_TITLES = ['默认会话', '新会话', '']

/** 取用户消息所属 run 的权威终态；无 run 关联的历史数据返回 null。 */
function runStatusOfLocal(runs: RunInfo[], runId: string | null | undefined): RunInfo | null {
  if (!runId) return null
  return runs.find((r) => r.id === runId) ?? null
}

/** 结果正文超过这个长度就折叠，手机上不要一次渲染几万字。 */
const RESULT_PREVIEW_LIMIT = 4000

function truncateForUi(text: string): string {
  const t = text ?? ''
  if (t.length <= RESULT_PREVIEW_LIMIT) return t
  return `${t.slice(0, RESULT_PREVIEW_LIMIT)}\n…（已截断，共 ${t.length} 字符）`
}

/** SSE 事件里若有秒级 created_at 就用它，否则用当前时间（仅用于显示 HH:mm）。 */
function eventCreatedAt(event: AgentEvent): number {
  const t = event.created_at
  return typeof t === 'number' ? t : Date.now() / 1000
}

/** 从工具参数 JSON 字符串里取一个字段，取不到返回空串。 */
function readToolArg(raw: string, field: string): string {
  try {
    const parsed = JSON.parse(raw) as Record<string, unknown>
    return typeof parsed[field] === 'string' ? String(parsed[field]) : ''
  } catch {
    return ''
  }
}

/** 子 agent 名称：与桌面端一致，explore 显示“探索 Agent”。 */
function agentTypeLabel(type?: string): string {
  return !type || type === 'explore' ? '探索 Agent' : `${type} Agent`
}

/** 历史消息转时间线条目；tool_result 按 tool_call_id 合并到对应的 tool 上。 */
function historyToItems(messages: HistoryMessage[]): TimelineItem[] {
  const items: TimelineItem[] = []
  const callIndex = new Map<string, number>()

  for (const m of messages) {
    const key = `h-${m.id}`
    if (m.role === 'user') {
      // 补充消息（kind=supplement）也属用户输入，但在执行中追加，标签区分一下。
      const supplement = m.kind === 'supplement'
      items.push({
        key, kind: 'user', label: supplement ? '补充' : '你',
        text: m.content, messageId: m.id, supplement, createdAt: m.created_at, runId: m.run_id,
        attachments: m.attachments as TimelineItem['attachments'],
      })
      continue
    }
    if (m.kind === 'thinking') {
      items.push({ key, kind: 'thinking', label: '思考', text: m.content, messageId: m.id })
      continue
    }
    if (m.kind === 'tool_call') {
      const rawArgs = typeof m.tool_args === 'string'
        ? m.tool_args
        : m.tool_args && Object.keys(m.tool_args).length ? JSON.stringify(m.tool_args) : ''
      const normalized = normalizeToolName(m.tool_name ?? '', rawArgs)
      // 子 agent（call_agent）带子消息时渲染成独立卡片，和桌面端 SubAgentCard 一致；
      // 不再单独出一条“探索项目”工具行，避免同一调用显示两次。
      if (normalized.name === 'call_agent' && m.sub_agent_messages?.length) {
        const agentTask = readToolArg(rawArgs, 'task')
        items.push({
          key: `agent-${m.tool_call_id || m.id}`,
          kind: 'agent',
          label: agentTypeLabel(m.sub_agent_type),
          text: agentTask,
          agentType: m.sub_agent_type || 'explore',
          agentTask,
          agentStatus: m.sub_agent_status || 'success',
          agentChildren: historyToItems(m.sub_agent_messages),
          messageId: m.id,
          createdAt: m.created_at,
        })
        if (m.tool_call_id) callIndex.set(m.tool_call_id, items.length - 1)
        continue
      }
      const idx = items.length
      items.push({
        key: `call-${m.tool_call_id || m.id}`,
        kind: 'tool',
        label: toolDisplay(normalized.name).label,
        text: argsPreview(normalized.name, normalized.args),
        toolName: normalized.name,
        args: normalized.args,
        messageId: m.id,
      })
      if (m.tool_call_id) callIndex.set(m.tool_call_id, idx)
      continue
    }
    if (m.kind === 'tool_result') {
      const idx = m.tool_call_id ? callIndex.get(m.tool_call_id) : undefined
      if (idx !== undefined) {
        const current = items[idx]
        items[idx] = {
          ...current,
          result: truncateForUi(m.content),
          code: m.code,
          // content_chars 是后端给的完整字符数，用于“已截断”提示。
          resultChars: m.content_chars ?? m.tool_result_chars ?? current.resultChars,
        }
      } else {
        const normalized = normalizeToolName(m.tool_name ?? '')
        items.push({
          key,
          kind: 'tool',
          label: toolDisplay(normalized.name).label,
          text: '',
          toolName: normalized.name,
          result: truncateForUi(m.content),
          code: m.code,
          resultChars: m.content_chars,
          messageId: m.id,
        })
      }
      continue
    }
    if (m.kind === 'error') {
      items.push({ key, kind: 'error', label: '错误', text: m.content, messageId: m.id })
      continue
    }
    if (m.content) {
      items.push({ key, kind: 'assistant', label: '回答', text: m.content, messageId: m.id, createdAt: m.created_at })
    }
  }
  return items
}

interface Options {
  /** 已存在的会话 id；草稿会话为 null。 */
  sessionId: string | null
  /** 服务端报告该会话有任务在跑（列表里的 running）：打开时就自动接上实时过程。 */
  running?: boolean
  /** 草稿会话：发第一条消息时才真正定项目（必要时连项目一起创建）。 */
  resolveProjectId?: () => Promise<string>
  initialTitle?: string
  onTitleGenerated?: (sessionId: string, title: string) => void
  onSessionCreated?: (session: Session) => void
}

export function useTask({
  sessionId, running = false, resolveProjectId, initialTitle = '', onTitleGenerated, onSessionCreated,
}: Options) {
  const [phase, setPhase] = useState<Phase>('idle')
  /** 回调里的 phase 取值：全局事件可能在 React 提交前到达，用 ref 读最新值。 */
  const phaseRef = useRef<Phase>('idle')
  phaseRef.current = phase
  const [items, setItems] = useState<TimelineItem[]>([])
  /** 会话下所有 run 的权威终态；轮次状态据此渲染，不再靠末尾消息形态猜。 */
  const [runs, setRuns] = useState<RunInfo[]>([])
  /** 同步读最新 run 终态：retry 判定用，避免闭包拿到旧值。 */
  const runsRef = useRef<RunInfo[]>(runs)
  runsRef.current = runs
  /** 同步读最新时间线：retry 判定末尾项用，避免闭包拿到旧 items。 */
  const itemsRef = useRef<TimelineItem[]>(items)
  itemsRef.current = items
  const [error, setError] = useState('')
  const [reconnectAttempt, setReconnectAttempt] = useState(0)
  /** 上下文统计与压缩状态：与桌面端 ComposerStats / 压缩提示同口径。 */
  const [context, setContext] = useState<{ tokens: number | null; limit: number; estimated: boolean; cacheHitRate: number | null; turns: number }>({
    tokens: null, limit: 150000, estimated: true, cacheHitRate: null, turns: 0,
  })
  const [compacting, setCompacting] = useState(false)
  /** 草稿会话创建后的真实 id；非草稿时一开始就等于 sessionId。 */
  const [resolvedId, setResolvedId] = useState<string | null>(sessionId)

  const abortRef = useRef<AbortController | null>(null)
  /** 本机是否正在推流（send/reconnect 期间为 true）。全局事件触发的快照刷新
   *  据此早退，避免用 DB 快照冲掉正在逐帧渲染、尚未落库的临时气泡；与桌面端
   *  chatStore.loadMessages 的 controller 早退同一目的。用 ref 而非 phase，
   *  因为全局事件可能在 React 提交 phase 之前就到达。 */
  const streamingRef = useRef(false)
  const seenMsgIds = useRef<Set<number>>(new Set())
  const seenCallIds = useRef<Set<string>>(new Set())
  const aliveRef = useRef(true)
  const sessionRef = useRef<string | null>(sessionId)
  sessionRef.current = resolvedId
  /** 本机刚创建的会话 id：路由切到它时不要再重置状态、重拉历史，否则会打断刚起的流。 */
  const selfCreatedRef = useRef<string | null>(null)
  /** 草稿→真实会话的切换是一次性跳过：老 effect 的清理不能中断刚起的流。 */
  const skipAbortOnceRef = useRef(false)
  /** 本机这条流看到的 run_id：全局事件里同一 run 的回声不用再触发“接管”。 */
  const localRunIdRef = useRef<string | null>(null)
  /** 防止同一时刻并发接管外部 run（两个全局事件几乎同时到达）。 */
  const syncingRef = useRef(false)
  /** 每个会话只自动接管一次：避免列表 running 未及时更新时反复重连。 */
  const autoAttachedRef = useRef<string | null>(null)
  /** 本次发送需要生成标题的文本；收到 user_message（已落库）后再真正调用。 */
  const genTitleRef = useRef<string | null>(null)
  /** 本机是否调用过暂停（补充用）：任务结束/离开时兜底恢复，避免卡在工具边界。 */
  const pausedByMeRef = useRef<string | null>(null)
  const draftProjectRef = useRef(resolveProjectId)
  draftProjectRef.current = resolveProjectId
  const titleRef = useRef(initialTitle)
  titleRef.current = initialTitle
  const onTitleRef = useRef(onTitleGenerated)
  onTitleRef.current = onTitleGenerated
  const onCreatedRef = useRef(onSessionCreated)
  onCreatedRef.current = onSessionCreated

  useEffect(() => { aliveRef.current = true; return () => { aliveRef.current = false } }, [])

  // 任务走到终态时把最终时间线落盘：重进会话先显示这份内容，弱网不用等后端。
  // loadHistory 里也会缓存历史；这里补一次，覆盖到流式过程中刚产生的最新内容。
  useEffect(() => {
    if (phase !== 'done' || !resolvedId) return
    setItems((current) => {
      if (current.length) saveTimelineCache(resolvedId, current)
      return current
    })
  }, [phase, resolvedId])

  /** 合并一条 SSE 事件到时间线：参数和结果分开存，工具卡才能真正展示两者。 */
  const mergeEvent = useCallback((event: AgentEvent) => {
    if (!aliveRef.current) return
    // 会话隔离：旧会话的流若还有一帧已读出的事件晚到（abort 之前读出、回调排队执行），
    // 不能写进新会话的时间线。后端 SSE 每帧都带 session_id；会话级流理论上不会串，
    // 但切换会话时同一 hook 被复用，必须按当前会话再兜一道，避免新会话收到别的会话消息。
    const sid = sessionRef.current
    if (!sid) return
    if (typeof event.session_id === 'string' && event.session_id && event.session_id !== sid) return

    if (typeof event.run_id === 'string' && event.run_id) localRunIdRef.current = event.run_id

    const terminal = event.type === 'finished' || event.type === 'error'
      || event.type === 'cancelled' || event.type === 'run_ended'
    if (terminal) {
      setPhase('done')
      streamingRef.current = false
      // 立刻拉一次权威终态，避免表格状态停留在旧值。
      if (sid) void api.getRuns(sid).then(({ runs: fresh }) => {
        if (aliveRef.current && sessionRef.current === sid) setRuns(fresh)
      }).catch(() => undefined)
    } else {
      // 接管外部任务后收到活的事件，说明流已经在跑：把“重连中”换成“处理中”。
      setPhase((prev) => (prev === 'reconnecting' ? 'streaming' : prev))
    }
    // 收到事件证明连接已恢复：清掉失败重试时写下的“重连中/连接中断”临时提示，
    // 否则任务明明在继续输出，底部却一直挂着旧的“重连中（第 N 次）”。真实错误不动。
    setError((prev) => (/^(重连中|连接中断)/.test(prev) ? '' : prev))

    const mid = typeof event.message_id === 'number' ? event.message_id : null
    if (mid != null) {
      if (seenMsgIds.current.has(mid)) return
      seenMsgIds.current.add(mid)
    }

    const callId = typeof event.tool_call_id === 'string' ? event.tool_call_id : null

    // 子 agent 内部的 thinking/text/tool 事件：不单列，收进对应 agent 卡片的 children。
    // 折叠展示即可，实时细节在桌面端看；这里只保留一份轻量结果避免手机端刷屏。
    if (event.source === 'sub_agent' && event.type !== 'sub_agent_start' && event.type !== 'sub_agent_end') {
      const subId = event.sub_session_id
      if (!subId) return
      const key = `agent-${subId}`
      setItems((prev) => prev.map((it) => {
        if (it.key !== key) return it
        const children = it.agentChildren || []
        if (event.type === 'tool_call_start' || event.type === 'tool_call') {
          const normalized = normalizeToolName(event.name ?? '', event.args_json)
          const childKey = `sub-call-${callId || Date.now()}`
          if (children.some((c) => c.key === childKey)) return it
          return { ...it, agentChildren: [...children, {
            key: childKey, kind: 'tool', label: toolDisplay(normalized.name).label,
            text: argsPreview(normalized.name, normalized.args), toolName: normalized.name,
            args: normalized.args, loading: true,
          }] }
        }
        if (event.type === 'tool_result' && callId) {
          return { ...it, agentChildren: children.map((c) => c.key === `sub-call-${callId}`
            ? { ...c, result: truncateForUi(String(event.result ?? '')), code: event.code, loading: false }
            : c) }
        }
        if (event.type === 'text_delta') {
          const last = children[children.length - 1]
          if (last?.kind === 'assistant' && last.loading) {
            return { ...it, agentChildren: [...children.slice(0, -1), { ...last, text: last.text + String(event.text ?? '') }] }
          }
          return { ...it, agentChildren: [...children, { key: `sub-text-${Date.now()}`, kind: 'assistant', label: '回答', text: String(event.text ?? ''), loading: true }] }
        }
        if (event.type === 'text_end') {
          const last = children[children.length - 1]
          if (last?.kind === 'assistant' && last.loading) {
            return { ...it, agentChildren: [...children.slice(0, -1), { ...last, loading: false }] }
          }
          return it
        }
        return it
      }))
      return
    }

    setItems((prev) => {
      switch (event.type) {
        case 'sub_agent_start': {
          const subId = event.sub_session_id || `agent-${Date.now()}`
          const key = `agent-${subId}`
          if (prev.some((it) => it.key === key)) return prev
          const agentTask = String(event.task ?? '')
          // 子 agent 由 call_agent 工具触发，把那条“探索项目”工具行换成卡片，避免重复。
          const parentKey = event.parent_tool_call_id ? `call-${event.parent_tool_call_id}` : null
          const withoutTool = parentKey ? prev.filter((it) => it.key !== parentKey) : prev
          return [...withoutTool, {
            key, kind: 'agent', label: agentTypeLabel(event.agent_type),
            text: agentTask, agentType: event.agent_type || 'explore',
            agentTask, agentStatus: 'active', agentChildren: [], loading: true,
            createdAt: eventCreatedAt(event),
          }]
        }
        case 'sub_agent_end': {
          const subId = event.sub_session_id
          if (!subId) return prev
          const key = `agent-${subId}`
          const status = event.status || 'success'
          const finalText = String(event.final_text ?? '')
          if (!prev.some((it) => it.key === key)) {
            return [...prev, { key, kind: 'agent', label: agentTypeLabel(event.agent_type),
              text: '', agentType: event.agent_type || 'explore',
              agentStatus: status, agentFinalText: finalText, agentChildren: [] }]
          }
          return prev.map((it) => it.key === key
            ? { ...it, loading: false, agentStatus: status, agentFinalText: finalText }
            : it)
        }
        case 'user_message':
          return [...prev, {
            key: `u-${mid ?? Date.now()}`, kind: 'user', label: '你',
            text: String(event.text ?? ''), messageId: mid ?? undefined,
            runId: event.run_id,
            createdAt: eventCreatedAt(event), attachments: event.attachments as TimelineItem['attachments'],
          }]
        case 'supplement_received':
        case 'supplement_applied': {
          // 补充消息是“追加到正在跑的任务”，落库前先显示，重复推送按 id 去重。
          const id = typeof event.id === 'string' ? event.id : String(event.message_id ?? '')
          const key = `sup-${id || Date.now()}`
          if (prev.some((it) => it.key === key)) return prev
          return [...prev, {
            key, kind: 'user', label: '补充', text: String(event.text ?? ''),
            messageId: typeof event.message_id === 'number' ? event.message_id : undefined,
            supplement: true, attachments: event.attachments as TimelineItem['attachments'],
          }]
        }
        case 'supplement_withdrawn':
        case 'supplement_rejected': {
          // 撤回/未生效的补充都没落库：移掉临时气泡，不让它留在时间线上误导。
          const id = typeof event.id === 'string' ? event.id : ''
          return prev.filter((it) => it.key !== `sup-${id}`)
        }
        case 'thinking_delta': {
          const text = String(event.text ?? '')
          const last = prev[prev.length - 1]
          if (last?.kind === 'thinking' && last.messageId == null) {
            return [...prev.slice(0, -1), { ...last, text: last.text + text }]
          }
          return [...prev, { key: `thinking-${Date.now()}`, kind: 'thinking', label: '思考', text, loading: true }]
        }
        case 'thinking_end': {
          const last = prev[prev.length - 1]
          if (last?.kind === 'thinking' && last.loading) {
            return [...prev.slice(0, -1), { ...last, loading: false }]
          }
          return prev
        }
        case 'text_delta': {
          const text = String(event.text ?? '')
          const last = prev[prev.length - 1]
          if (last?.kind === 'assistant' && last.messageId == null) {
            return [...prev.slice(0, -1), { ...last, text: last.text + text }]
          }
          return [...prev, { key: `text-${Date.now()}`, kind: 'assistant', label: '回答', text, createdAt: eventCreatedAt(event) }]
        }
        case 'tool_call_start':
        case 'tool_call': {
          if (callId && seenCallIds.current.has(callId)) {
            // 同一个调用先 start 再 call：只补参数，不新建一行。
            if (event.type === 'tool_call') {
              const normalized = normalizeToolName(event.name ?? '', event.args_json)
              return prev.map((it) => it.key === `call-${callId}`
                ? { ...it, toolName: normalized.name, args: normalized.args, label: toolDisplay(normalized.name).label, text: argsPreview(normalized.name, normalized.args) }
                : it)
            }
            return prev
          }
          if (callId) seenCallIds.current.add(callId)
          const normalized = normalizeToolName(event.name ?? '', event.args_json)
          return [...prev, {
            key: `call-${callId ?? Date.now()}`,
            kind: 'tool',
            label: toolDisplay(normalized.name).label,
            text: argsPreview(normalized.name, normalized.args),
            toolName: normalized.name,
            args: normalized.args,
            loading: true,
          }]
        }
        case 'tool_result': {
          const raw = String(event.result ?? '')
          const code = typeof event.code === 'string' ? event.code : undefined
          if (callId) {
            const idx = prev.findIndex((it) => it.key === `call-${callId}`)
            if (idx >= 0) {
              return prev.map((it, i) => i === idx
                ? { ...it, result: truncateForUi(raw), code, loading: false }
                : it)
            }
          }
          const normalized = normalizeToolName(event.name ?? '')
          return [...prev, {
            key: `result-${callId ?? Date.now()}`,
            kind: 'tool',
            label: toolDisplay(normalized.name).label,
            text: '',
            toolName: normalized.name,
            result: truncateForUi(raw),
            code,
          }]
        }
        case 'usage': {
          const tokens = event.prompt_tokens
          if (typeof tokens === 'number' && Number.isFinite(tokens) && tokens > 0) {
            setContext((c) => ({
              ...c,
              tokens,
              estimated: false,
              cacheHitRate: typeof event.cached_tokens === 'number' && Number.isFinite(event.cached_tokens)
                ? Math.min(1, Math.max(0, event.cached_tokens / tokens)) : c.cacheHitRate,
            }))
          }
          return prev
        }
        case 'compact_start': setCompacting(true); return prev
        case 'compact_end': setCompacting(false); return prev
        case 'error':
          return [...prev, { key: `err-${Date.now()}`, kind: 'error', label: '错误', text: String(event.error ?? '') }]
        case 'cancelled':
          return [...prev, { key: `cancelled-${Date.now()}`, kind: 'status', label: '状态', text: '已取消' }]
        default:
          return prev
      }
    })
  }, [])

  /** 刷新上下文统计：轮数来自 /turns，tokens/缓存来自 /context-tokens。 */
  const loadContext = useCallback(async (sid: string) => {
    try {
      const [turnsRes, ctx] = await Promise.all([api.loadTurns(sid), api.getContextTokens(sid)])
      if (!aliveRef.current || sessionRef.current !== sid) return
      setContext({
        tokens: Number.isFinite(ctx.tokens) ? ctx.tokens : null,
        limit: Number.isFinite(ctx.context_limit) && ctx.context_limit > 0 ? ctx.context_limit : 150000,
        estimated: ctx.estimated !== false,
        cacheHitRate: typeof ctx.cache_hit_rate === 'number' && Number.isFinite(ctx.cache_hit_rate) ? ctx.cache_hit_rate : null,
        turns: turnsRes.turns.length,
      })
    } catch { /* 统计失败不影响主流程 */ }
  }, [])

  const loadHistory = useCallback(async (sid: string) => {
    const { messages, runs: loadedRuns } = await api.getMessages(sid)
    // 结果回来时会话可能已经切走/新建：绝不能用旧会话的历史覆盖新会话时间线。
    if (!aliveRef.current || sessionRef.current !== sid) return
    if (loadedRuns) setRuns(loadedRuns)
    const historyItems = historyToItems(messages)
    for (const item of historyItems) if (item.messageId != null) seenMsgIds.current.add(item.messageId)
    setItems(historyItems)
    // 缓存最终时间线：已完成会话重进时先秒显，弱网不再空白等待。
    saveTimelineCache(sid, historyItems)
    void loadContext(sid)
  }, [loadContext])

  /** 只刷新 run 权威终态，不受 streamingRef 早退限制：
   *  本机 SSE 的 run.finished 全局事件可能先于本地流清理到达，若走 refreshTimeline
   *  会被 streamingRef 挡掉，导致终态一直不刷新。run 终态与推流气泡互不冲突，可独立拉。 */
  const refreshRuns = useCallback((sid?: string) => {
    const target = sid || sessionRef.current
    if (!target || !aliveRef.current) return
    void api.getRuns(target).then(({ runs: fresh }) => {
      if (aliveRef.current && sessionRef.current === target) setRuns(fresh)
    }).catch(() => undefined)
  }, [])

  /** 供全局事件调用：他端落库消息/补充、任务起止时刷新当前会话时间线。
   *  本机推流期间早退：气泡由 SSE 逐帧渲染、此刻多未落库，DB 快照会冲掉它们；
   *  与桌面端 chatStore.loadMessages 的 controller 早退同一目的。reconnect 内部
   *  主动拉历史不受此限制（它调用的是 loadHistory，不是这里）。 */
  const refreshTimeline = useCallback(() => {
    const sid = sessionRef.current
    if (!sid || streamingRef.current) return
    void loadHistory(sid).catch(() => undefined)
  }, [loadHistory])

  /** 重连：先建订阅 → 再拉历史 → 按 id 去重。绝不重新 POST 发任务。 */
  const reconnect = useCallback(async (sid: string) => {
    if (!aliveRef.current || sessionRef.current !== sid) return
    streamingRef.current = true
    setPhase('reconnecting')
    let attempt = 0
    while (aliveRef.current && sessionRef.current === sid) {
      attempt += 1
      setReconnectAttempt(attempt)
      try {
        const subController = new AbortController()
        abortRef.current = subController
        const streamPromise = api.openStream(
          `/api/sessions/${encodeURIComponent(sid)}/stream`,
          undefined,
          mergeEvent,
          subController.signal,
        )
        await loadHistory(sid).catch(() => undefined)
        await streamPromise
        // 重连成功：清掉失败重试时写下的“重连中（第 N 次）”提示，避免连上后红条还在。
        setError('')
        setReconnectAttempt(0)
        streamingRef.current = false
        if (aliveRef.current) setPhase('done')
        return
      } catch (e) {
        if (!aliveRef.current || sessionRef.current !== sid) return
        const err = e instanceof Error ? e : new Error(String(e))
        if (err instanceof api.ApiError && err.status === 401) {
          setError('登录已过期，请重新输入访问码')
          setPhase('idle')
          streamingRef.current = false
          return
        }
        setError(`重连中（第 ${attempt} 次）：${err.message}`)
        await new Promise((r) => setTimeout(r, Math.min(1000 * attempt, 5000)))
      }
    }
  }, [loadHistory, mergeEvent])

  // 切换会话：中断当前流、重置状态、拉历史。
  useEffect(() => {
    // 草稿→真实会话的切换是本机刚创建的，状态与流都还在这个实例上，不能重置。
    if (sessionId && selfCreatedRef.current === sessionId) {
      selfCreatedRef.current = null
      return
    }
    abortRef.current?.abort()
    abortRef.current = null
    streamingRef.current = false
    setRuns([])
    seenMsgIds.current.clear()
    seenCallIds.current.clear()
    localRunIdRef.current = null
    autoAttachedRef.current = null
    setError('')
    setReconnectAttempt(0)
    setCompacting(false)
    setResolvedId(sessionId)
    if (sessionId) {
      // 先读缓存：命中就立刻显示上次内容，避免弱网下空白等待；随后静默拉最新覆盖。
      const cached = loadTimelineCache(sessionId)
      if (cached && cached.items.length) {
        setItems(cached.items)
        for (const item of cached.items) if (item.messageId != null) seenMsgIds.current.add(item.messageId)
        setPhase('idle')
      } else {
        setItems([])
        setPhase('loading')
      }
      void loadHistory(sessionId).then(() => {
        if (aliveRef.current && sessionRef.current === sessionId) setPhase('idle')
      }).catch((e) => {
        // 有缓存时刷新失败不打扰用户（缓存内容照常显示，可能不是最新）；无缓存才报错。
        if (aliveRef.current && !(cached && cached.items.length)) {
          setError(e instanceof Error ? e.message : String(e))
          setPhase('idle')
        }
      })
    } else {
      setItems([])
      setPhase('idle')
    }
    return () => {
      // 草稿→真实会话：上一次 effect 的清理不能把刚建的流打断。
      if (skipAbortOnceRef.current) { skipAbortOnceRef.current = false; return }
      abortRef.current?.abort()
    }
  }, [sessionId, loadHistory])

  /** 草稿会话：发第一条消息前才真正创建会话（与桌面端一致）。 */
  const ensureSession = useCallback(async (): Promise<string> => {
    if (sessionRef.current) return sessionRef.current
    const resolve = draftProjectRef.current
    if (!resolve) throw new Error('没有可用的项目')
    // 项目也是草稿：到这一刻才落库（新建项目要等第一条消息）。
    const projectId = await resolve()
    const created = await api.createSession(projectId, '新会话')
    sessionRef.current = created.id
    selfCreatedRef.current = created.id
    skipAbortOnceRef.current = true
    setResolvedId(created.id)
    onCreatedRef.current?.({
      id: created.id, project_id: created.project_id, title: created.title, created_at: Date.now() / 1000,
    })
    return created.id
  }, [])

  /** 打开会话时发现服务端在跑（例如任务是在桌面端发起的）：直接接上实时过程。
   *  判据以 run 权威终态为准（文档：run 终态唯一权威）：列表 running 可能滞后，
   *  重进会话后尤其如此；loadHistory 拉到的 runs 才是权威。缺了它就会出现
   *  「时间线显示处理中、补充输入区却消失」的状态分叉。 */
  useEffect(() => {
    const sid = resolvedId
    if (!sid) return
    const serverRunning = running || runs.some(r => r.status === 'running')
    if (!serverRunning) return
    if (autoAttachedRef.current === sid) return
    // 等历史拉完再接管，避免两个请求同时改时间线。
    if (phase !== 'idle' && phase !== 'done') return
    // 本机已经跑过这个会话的 run（刚发完任务）：不再按外部运行接管。
    if (localRunIdRef.current) { autoAttachedRef.current = sid; return }
    autoAttachedRef.current = sid
    void reconnect(sid)
  }, [resolvedId, running, runs, phase, reconnect])

  /** 发任务：POST messages 的 SSE；断线自动进入重连（不重发任务）。返回是否成功发出。 */
  const send = useCallback(async (text: string, attachments?: { type: string; path: string; name: string }[]): Promise<boolean> => {
    if (phaseRef.current === 'streaming' || phaseRef.current === 'reconnecting') return false
    setError('')
    let sid: string
    try {
      sid = await ensureSession()
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
      return false
    }
    // 不清空 items：后端只推本轮新事件、不重推历史，清空会让之前的对话消失。
    // message_id 去重已在 mergeEvent 里做，历史项带 id，新事件不会和它们重复。
    streamingRef.current = true
    setPhase('streaming')

    // 标题要等首条消息落库后才能生成（后端要求用户消息恰好 1 条），
    // 所以记下待生成标记，收到 user_message 事件时再调用。
    genTitleRef.current = DEFAULT_TITLES.includes(titleRef.current.trim()) ? text : null

    const controller = new AbortController()
    abortRef.current = controller
    const onSendEvent = (event: AgentEvent) => {
      if (event.type === 'user_message' && genTitleRef.current) {
        const firstText = genTitleRef.current
        genTitleRef.current = null
        void api.generateSessionTitle(sid, firstText).then(({ title: generated }) => {
          if (generated && onTitleRef.current) onTitleRef.current(sid, generated)
        }).catch(() => undefined)
      }
      mergeEvent(event)
    }
    try {
      await api.openStream(
        `/api/sessions/${encodeURIComponent(sid)}/messages`,
        { text, attachments: attachments || [] },
        onSendEvent,
        controller.signal,
      )
      streamingRef.current = false
      if (aliveRef.current && !controller.signal.aborted) setPhase('done')
      // 一轮结束后刷新统计与 run 终态：终态决定这一轮显示“已完成/已停止/失败”。
      if (aliveRef.current) { void loadContext(sid); refreshRuns(sid) }
      return true
    } catch (e) {
      if (controller.signal.aborted || !aliveRef.current) return true
      const err = e instanceof Error ? e : new Error(String(e))
      if (err instanceof api.ApiError && err.status === 401) {
        setError('登录已过期，请重新输入访问码')
        setPhase('idle')
        streamingRef.current = false
        return true
      }
      // 409：他端正在这个会话跑任务，本次没有发出去。明确告知并保留草稿，
      // 不要伪装成"连接中断"去自动接管，否则用户以为发出去了、草稿还被清空。
      if (err instanceof api.ApiError && err.status === 409) {
        setError('该会话正在运行（可能是在电脑端发起的），本次未发送，内容已保留')
        setPhase('idle')
        streamingRef.current = false
        return false
      }
      setError(`连接中断：${err.message}，正在恢复…`)
      void reconnect(sid)
      return true
    }
  }, [mergeEvent, reconnect, ensureSession, loadContext, refreshRuns])

  /** 外部端（桌面）在当前会话启动/结束了任务：建订阅 + 拉历史，实时跟进该 run。 */
  const syncExternalRun = useCallback(async (runId?: string) => {
    const sid = sessionRef.current
    if (!sid) return
    // 只有当前不在本机推流时才接管，避免打断正在进行的本地发送。
    if (phaseRef.current === 'streaming' || phaseRef.current === 'reconnecting' || syncingRef.current) return
    // 本机刚跑过的那个 run 会以全局事件回调来，不需要再按外部 run 接管。
    if (runId && localRunIdRef.current === runId) return
    syncingRef.current = true
    try {
      await reconnect(sid)
    } finally {
      syncingRef.current = false
    }
  }, [reconnect])

  const cancel = useCallback(async () => {    const sid = sessionRef.current
    if (!sid) return
    try { await api.cancel(sid) } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
  }, [])

  /** 重试未正常结束的最后一轮：沿用本轮上下文继续请求，不新增用户消息。
   *  与桌面端 retryMessage 同一口径、同一接口；断线同样进入 reconnect。 */
  const retry = useCallback(async (): Promise<boolean> => {
    const sid = sessionRef.current
    if (!sid || phaseRef.current === 'streaming' || phaseRef.current === 'reconnecting') return false
    setError('')
    // 权威终态优先：completed/running 不给重试；历史数据无 run 时回退末尾消息形态。
    const last = itemsRef.current[itemsRef.current.length - 1]
    const endsWithAnswer = Boolean(last && last.kind === 'assistant' && !last.loading && last.text?.trim())
    const lastUser = [...itemsRef.current].reverse().find((it) => it.kind === 'user' && !it.supplement)
    const runStatus = runStatusOfLocal(runsRef.current, lastUser?.runId)
    const blockedByRun = runStatus
      ? (runStatus.status === 'completed' || runStatus.status === 'running')
      : endsWithAnswer
    if (blockedByRun) return false
    // 后端重试前会撤掉末尾的失败记录；本地先摘掉错误/取消这类提示气泡，
    // 否则重试成功后这一轮仍挂着旧提示。
    setItems((prev) => {
      const cleaned = [...prev]
      while (cleaned.length && (cleaned[cleaned.length - 1].kind === 'error'
        || (cleaned[cleaned.length - 1].kind === 'status' && cleaned[cleaned.length - 1].text === '已取消'))) {
        cleaned.pop()
      }
      return cleaned
    })

    streamingRef.current = true
    setPhase('streaming')
    const controller = new AbortController()
    abortRef.current = controller
    try {
      await api.openStream(api.retryEndpoint(sid), {}, (event) => { mergeEvent(event) }, controller.signal)
      streamingRef.current = false
      if (aliveRef.current && !controller.signal.aborted) setPhase('done')
      if (aliveRef.current) void loadContext(sid)
      return true
    } catch (e) {
      if (controller.signal.aborted || !aliveRef.current) return true
      const err = e instanceof Error ? e : new Error(String(e))
      if (err instanceof api.ApiError && err.status === 401) {
        setError('登录已过期，请重新输入访问码')
        setPhase('idle')
        streamingRef.current = false
        return true
      }
      if (err instanceof api.ApiError && err.status === 409) {
        setError('该会话正在运行（可能是在电脑端发起的），本次未重试')
        setPhase('idle')
        streamingRef.current = false
        return false
      }
      setError(`连接中断：${err.message}，正在恢复…`)
      void reconnect(sid)
      return true
    }
  }, [mergeEvent, reconnect, loadContext])

  const sendSupplement = useCallback(async (text: string, attachments?: { type: string; path: string; name: string }[]) => {
    const sid = sessionRef.current
    if (!sid || (!text.trim() && !(attachments && attachments.length))) return
    try { await api.supplement(sid, text.trim(), attachments) } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
  }, [])

  /** 点「补充」：暂停发起新工具批次，让任务停在当前步骤之后。 */
  const pause = useCallback(async () => {
    const sid = sessionRef.current
    if (!sid) return
    try { await api.pauseSession(sid); pausedByMeRef.current = sid }
    catch { /* 任务可能刚好结束（409），忽略 */ }
  }, [])

  /** 取消补充 / 任务结束：恢复发起新工具。幂等。 */
  const resume = useCallback(async () => {
    const sid = pausedByMeRef.current || sessionRef.current
    if (!sid) return
    pausedByMeRef.current = null
    try { await api.resumeSession(sid) } catch { /* 忽略 */ }
  }, [])

  /** 编辑并重发：先回退该消息及之后的内容，刷新历史，再正常发送新文本。 */
  const editMessage = useCallback(async (messageId: number, newText: string): Promise<boolean> => {
    const sid = sessionRef.current
    if (!sid || !newText.trim()) return false
    try {
      await api.rewindMessage(sid, messageId)
      await loadHistory(sid)
      return await send(newText.trim())
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
      return false
    }
  }, [loadHistory, send])

  /** 从某条消息新建分支会话（与桌面端一致）。 */
  const forkMessage = useCallback(async (messageId: number): Promise<string | null> => {
    const sid = sessionRef.current
    if (!sid) return null
    try {
      const created = await api.forkSession(sid, messageId)
      return created.id
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
      return null
    }
  }, [])

  // 任务自然结束：兜底解除本机加过的暂停，防止补充面板没关导致任务卡住。
  useEffect(() => {
    if ((phase === 'done' || phase === 'idle') && pausedByMeRef.current) void resume()
  }, [phase, resume])

  // 离开页面：兜底恢复暂停。
  useEffect(() => () => {
    const sid = pausedByMeRef.current
    if (sid) void api.resumeSession(sid).catch(() => undefined)
  }, [])

  return {
    phase, items, runs, error, reconnectAttempt, resolvedId, context, compacting,
    /** 后端权威 run 是否仍在跑：输入区的处理中判据要与时间线统一走 run 终态，
     *  不能只看本地 phase。重进会话 phase 回到 idle 但 run 仍 running 时，
     *  否则会出现「时间线处理中、补充输入区却消失」的分叉。 */
    runRunning: runs.some(r => r.status === 'running'),
    send, cancel, retry, sendSupplement, syncExternalRun, refreshTimeline, refreshRuns, pause, resume, editMessage, forkMessage,
  }
}

/** 汇总一轮执行过程：与桌面端 summarizeProcessSteps 同一口径。 */
export function summarize(items: TimelineItem[]): { summary: string; total: number; failures: number } {
  const actions = new Map<string, number>()
  let total = 0
  let failures = 0
  for (const item of items) {
    if (item.kind !== 'tool') continue
    const label = toolSummary(item.toolName)
    actions.set(label, (actions.get(label) ?? 0) + 1)
    total += 1
    if (isToolFailed(item.code)) failures += 1
  }
  if (!total) return { summary: '已完成分析', total, failures }
  const labels = [...actions.keys()]
  const mainActions = labels.filter((label) => label !== '查询工具' && label !== '等待')
  const visible = mainActions.length ? mainActions : labels
  return {
    summary: `${visible.slice(0, 5).join('、')}${visible.length > 5 ? '等' : ''} · ${total} 次操作`,
    total,
    failures,
  }
}

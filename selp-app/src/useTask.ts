import { agentDisplayName, agentActionLabel } from '../../shared/agentDisplay'
import type { ActiveModel } from './types'
import { useCallback, useEffect, useRef, useState } from 'react'
import * as api from './api'
import type { HistoryMessage, Session, TimelineItem, RunInfo } from './types'
import { normalizeToolName, argsPreview, toolDisplay, toolSummary, isToolFailed } from './tools'
import { SessionReplica, type ReplicaView, type SyncCompaction } from '../../shared/sessionSync'
import { DEFAULT_COMPACT_THRESHOLD } from '../../shared/compaction'

type Phase = 'idle' | 'loading' | 'streaming' | 'reconnecting' | 'done'
const DEFAULT_TITLES = ['默认会话', '新会话', '']
const RESULT_PREVIEW_LIMIT = 4000
function truncateForUi(text: string): string {
  return text.length <= RESULT_PREVIEW_LIMIT ? text : `${text.slice(0, RESULT_PREVIEW_LIMIT)}\n…（已截断，共 ${text.length} 字符）`
}
const replicas = new Map<string, SessionReplica>()
function replicaFor(sid: string) {
  let replica = replicas.get(sid)
  if (!replica) { replica = new SessionReplica(sid, api.sessionFetch); replicas.set(sid, replica) }
  return replica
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

/** 历史消息转时间线条目；tool_result 按 tool_call_id 合并到对应的 tool 上。 */
export function historyToItems(messages: HistoryMessage[], compactions: SyncCompaction[] = []): TimelineItem[] {
  const items: TimelineItem[] = []
  const callIndex = new Map<string, number>()

  const records = [...messages, ...compactions.filter(c => !c.sub_session_id).map(c => ({
    id: c.anchor_message_id + .5, role: 'assistant', kind: 'compaction', content: '', compaction: c,
  } as HistoryMessage & { compaction: SyncCompaction }))].sort((a, b) => a.id - b.id)
  for (const m of records) {
    if (m.kind === 'compaction') {
      const c = (m as HistoryMessage & { compaction: SyncCompaction }).compaction
      items.push({ key: `compaction-${c.id}`, kind: 'compaction', label: '上下文整理', text: '',
        runId: c.run_id, createdAt: c.started_at, compaction: c, loading: c.status === 'running',
        agentStatus: c.status === 'completed' ? 'success' : c.status === 'failed' ? 'error' : c.status,
        agentTask: `消息 #${c.source_from_message_id}～#${c.source_until_message_id}` })
      continue
    }
    const key = m.client_request_id ? `request-${m.client_request_id}` : `h-${m.id}`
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
      items.push({ key, kind: 'thinking', label: '思考', text: m.content, messageId: m.id, runId: m.run_id, loading: m.loading })
      continue
    }
    if (m.kind === 'tool_call') {
      const rawArgs = typeof m.tool_args === 'string'
        ? m.tool_args
        : m.tool_args && Object.keys(m.tool_args).length ? JSON.stringify(m.tool_args) : ''
      const normalized = normalizeToolName(m.tool_name ?? '', rawArgs)
      // 子 agent（call_agent）带子消息时渲染成独立卡片，和桌面端 SubAgentCard 一致；
      // 不再单独出一条子 Agent 工具行，避免同一调用显示两次。
      if (normalized.name === 'call_agent' && m.sub_session_id) {
        const agentTask = readToolArg(rawArgs, 'task')
        items.push({
          key: `agent-${m.sub_session_id}-${m.tool_call_id}`,
          kind: 'agent',
          label: m.sub_agent_name || agentDisplayName(m.sub_agent_type),
          text: agentTask,
          agentType: m.sub_agent_type || 'explore',
          agentTask,
          agentStatus: m.sub_agent_status || 'running',
          loading: m.sub_agent_status === 'running', runId: m.run_id,
          agentChildren: historyToItems(m.sub_agent_messages || [], compactions.filter(c => c.sub_session_id === m.sub_session_id && c.parent_tool_call_id === m.tool_call_id).map(c => ({ ...c, sub_session_id: null }))),
          messageId: m.id,
          createdAt: m.created_at,
        })
        if (m.tool_call_id) callIndex.set(m.tool_call_id, items.length - 1)
        continue
      }
      const idx = items.length
      items.push({
        key: `call-${m.id}`,
        kind: 'tool',
        label: toolDisplay(normalized.name).label,
        text: argsPreview(normalized.name, normalized.args),
        toolName: normalized.name,
        args: normalized.args,
        messageId: m.id, runId: m.run_id, loading: m.loading,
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
      items.push({ key, kind: 'assistant', label: '回答', text: m.content, messageId: m.id, createdAt: m.created_at, runId: m.run_id, loading: m.loading })
    }
  }
  return items
}

interface Options {
  model: ActiveModel | null
  modelSaving: boolean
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

export function useTask(options: Options) {
  const [resolvedId, setResolvedId] = useState<string | null>(options.sessionId)
  const [phase, setPhase] = useState<Phase>('idle')
  const [items, setItems] = useState<TimelineItem[]>([])
  const [runs, setRuns] = useState<RunInfo[]>([])
  const [error, setError] = useState('')
  const [compacting, setCompacting] = useState(false)
  const [context, setContext] = useState({ tokens: null as number | null, limit: DEFAULT_COMPACT_THRESHOLD, estimated: true, cacheHitRate: null as number | null, turns: 0 })
  const sessionRef = useRef<string | null>(options.sessionId)
  const optionsRef = useRef(options)
  optionsRef.current = options
  const mounted = useRef(true)
  const submitting = useRef(false)
  const binding = useRef<{ sid: string; off: () => void } | null>(null)
  const pausedByMe = useRef<{ sid: string; run_id: string; attempt_no: number } | null>(null)

  const loadContext = useCallback(async (sid: string) => {
    try {
      const [turns, ctx] = await Promise.all([api.loadTurns(sid), api.getContextTokens(sid)])
      if (!mounted.current || sessionRef.current !== sid) return
      setContext({ tokens: Number.isFinite(ctx.tokens) ? ctx.tokens : null, limit: ctx.context_limit || DEFAULT_COMPACT_THRESHOLD,
        estimated: ctx.estimated !== false, cacheHitRate: ctx.cache_hit_rate ?? null, turns: turns.turns.length })
    } catch { /* supplementary statistics */ }
  }, [])

  const attach = useCallback((sid: string) => {
    if (binding.current?.sid === sid) { replicaFor(sid).start(); return }
    binding.current?.off()
    const off = replicaFor(sid).subscribe((state: ReplicaView, event) => {
      if (!mounted.current || sessionRef.current !== sid) return
      const timeline = historyToItems(state.messages as HistoryMessage[], state.compactions.filter(c => c.sub_session_id || state.messages.some(m => c.run_id ? m.run_id === c.run_id : m.id <= c.anchor_message_id && m.id >= c.source_from_message_id)))
      for (const signal of state.signals) {
        if (signal.type === 'supplement_received') timeline.push({
          key: `request-${signal.id}`, kind: 'user', label: '补充（待生效）', text: signal.text,
          supplement: true, runId: signal.run_id, attachments: signal.attachments,
        })
      }
      setItems(timeline)
      setRuns(state.runs)
      setCompacting(state.signals.some(signal => signal.type === 'compact_start'))
      setError(state.error)
      const running = state.runs.some(run => run.status === 'running') || submitting.current
      setPhase(running ? state.connection === 'reconnecting' ? 'reconnecting' : 'streaming' : state.messages.length ? 'done' : 'idle')
      if (event?.type === 'run.upsert' && event.run.status !== 'running') void loadContext(sid)
    })
    binding.current = { sid, off }
    void loadContext(sid)
  }, [loadContext])

  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false; binding.current?.off(); binding.current = null }
  }, [])
  useEffect(() => {
    const sid = options.sessionId
    // Parent navigation following draft creation must not reset its new stream.
    if (sessionRef.current === sid) { if (sid) attach(sid); return }
    binding.current?.off()
    binding.current = null
    sessionRef.current = sid
    setResolvedId(sid)
    setItems([]); setRuns([]); setError(''); setPhase(sid ? 'loading' : 'idle')
    if (sid) attach(sid)
  }, [options.sessionId, attach])

  const ensureSession = useCallback(async () => {
    if (sessionRef.current) return sessionRef.current
    const model = optionsRef.current.model
    if (!model) throw new Error('请先选择模型')
    const project = await optionsRef.current.resolveProjectId?.()
    if (!project) throw new Error('请先选择项目')
    const created = await api.createSession(project, '新会话', model)
    sessionRef.current = created.id
    if (mounted.current) setResolvedId(created.id)
    attach(created.id)
    optionsRef.current.onSessionCreated?.(created)
    return created.id
  }, [attach])

  const send = useCallback(async (text: string, attachments?: { type: string; path: string; name: string }[]): Promise<boolean> => {
    if (optionsRef.current.modelSaving || submitting.current || (!text.trim() && !attachments?.length)) return false
    submitting.current = true
    try {
      const sid = await ensureSession()
      if (replicaFor(sid).view.runs.some(run => run.status === 'running')) return false
      setError(''); setPhase('streaming')
      await replicaFor(sid).command('messages', { text, attachments: attachments || [] })
      if (DEFAULT_TITLES.includes(optionsRef.current.initialTitle?.trim() || '')) {
        void api.generateSessionTitle(sid, text).then(({ title }) => {
          if (title) optionsRef.current.onTitleGenerated?.(sid, title)
        }).catch(() => undefined)
      }
      return true
    } catch (e) {
      if (mounted.current) setError(e instanceof Error ? e.message : String(e))
      return false
    } finally {
      submitting.current = false
      if (mounted.current) {
        const sid = sessionRef.current
        const running = sid && replicaFor(sid).view.runs.some(run => run.status === 'running')
        setPhase(running ? 'streaming' : 'idle')
      }
    }
  }, [ensureSession])

  const retry = useCallback(async (): Promise<boolean> => {
    const sid = sessionRef.current
    if (!sid || submitting.current) return false
    const state = replicaFor(sid).view
    const user = [...state.messages].reverse().find(m => m.kind === 'user')
    const run = state.runs.find(r => r.id === user?.run_id)
    if (!run || !['error', 'cancelled'].includes(run.status)) return false
    submitting.current = true
    try {
      setError('')
      await replicaFor(sid).command('retry', { run_id: run.id, attempt_no: run.attempt_no })
      return true
    } catch (e) { if (mounted.current) setError(e instanceof Error ? e.message : String(e)); return false }
    finally { submitting.current = false }
  }, [])

  const refreshTimeline = useCallback(() => { const sid = sessionRef.current; if (sid) attach(sid) }, [attach])
  const refreshRuns = useCallback((_sid?: string) => { refreshTimeline() }, [refreshTimeline])
  const syncExternalRun = useCallback(async (_runId?: string) => { refreshTimeline() }, [refreshTimeline])
  const cancel = useCallback(async () => {
    const sid = sessionRef.current
    if (sid) try { await replicaFor(sid).control('cancel') } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
  }, [])
  const sendSupplement = useCallback(async (text: string, attachments?: { type: string; path: string; name: string }[]) => {
    const sid = sessionRef.current
    if (sid) try { await replicaFor(sid).control('supplement', { text: text.trim(), attachments: attachments || [] }) } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
  }, [])
  const pause = useCallback(async () => {
    const sid = sessionRef.current
    if (sid) try { await replicaFor(sid).control('pause'); const run = replicaFor(sid).view.runs.find(r => r.status === 'running'); if (run) pausedByMe.current = { sid, run_id: run.id, attempt_no: run.attempt_no } } catch { /* task finished */ }
  }, [])
  const resume = useCallback(async () => {
    const target = pausedByMe.current
    const sid = target?.sid || sessionRef.current
    pausedByMe.current = null
    if (sid) try { await replicaFor(sid).control('resume', {}, target || undefined) } catch { /* task finished */ }
  }, [])
  const editMessage = useCallback(async (messageId: number, text: string) => {
    const sid = sessionRef.current
    if (!sid || !text.trim()) return false
    try { await api.rewindMessage(sid, messageId); return await send(text.trim()) }
    catch (e) { setError(e instanceof Error ? e.message : String(e)); return false }
  }, [send])
  const forkMessage = useCallback(async (messageId: number) => {
    const sid = sessionRef.current
    if (!sid) return null
    try { return (await api.forkSession(sid, messageId)).id }
    catch (e) { setError(e instanceof Error ? e.message : String(e)); return null }
  }, [])
  useEffect(() => () => {
    const target = pausedByMe.current
    if (target) void replicaFor(target.sid).control('resume', {}, target).catch(() => undefined)
  }, [])
  return { phase, items, runs, error, reconnectAttempt: phase === 'reconnecting' ? 1 : 0,
    resolvedId, context, compacting, runRunning: runs.some(r => r.status === 'running'),
    send, cancel, retry, sendSupplement, syncExternalRun, refreshTimeline, refreshRuns, pause, resume, editMessage, forkMessage }
}

/** 汇总一轮执行过程：与桌面端 summarizeProcessSteps 同一口径。 */
export function summarize(items: TimelineItem[]): { summary: string; total: number; failures: number } {
  const actions = new Map<string, number>()
  let total = 0
  let failures = 0
  for (const item of items) {
    if (item.kind !== 'tool' && item.kind !== 'agent') continue
    const label = item.kind === 'agent' ? agentActionLabel(item.agentType) : toolSummary(item.toolName)
    actions.set(label, (actions.get(label) ?? 0) + 1)
    total += 1
    if (item.kind === 'agent') failures += summarize(item.agentChildren || []).failures
    else if (isToolFailed(item.code)) failures += 1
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

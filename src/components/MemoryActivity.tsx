import { useEffect, useRef, useState } from 'react'
import * as api from '@/services/api'
import type { MemoryQueryRecord, MemoryQueryStep } from '@/types'
import { MarkdownContent } from './ChatBubble'

const STATUS = { running: '执行中', success: '已完成', error: '失败', stopped: '已停止' }
const STATUS_CLASS = { running: 'running', success: 'completed', error: 'error', stopped: 'cancelled' }

function formatTime(timestamp: number): string {
  return new Date(timestamp * 1000).toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit' })
}

function mergeSteps(current: MemoryQueryStep[], incoming: MemoryQueryStep[]): MemoryQueryStep[] {
  const rows = new Map(current.map(step => [step.id, step]))
  for (const step of incoming) rows.set(step.id, step)
  return [...rows.values()].sort((a, b) => a.id - b.id)
}

function groupSteps(steps: MemoryQueryStep[]) {
  const grouped: { step: MemoryQueryStep; result?: MemoryQueryStep }[] = []
  const pending = new Map<string, (typeof grouped)[number]>()
  for (const step of steps) {
    if (step.kind === 'tool_call') {
      const item = { step }
      grouped.push(item)
      if (step.tool_call_id) pending.set(step.tool_call_id, item)
    } else if (step.kind === 'tool_result') {
      const call = pending.get(step.tool_call_id)
      if (call && call.step.tool_name === step.tool_name) {
        call.result = step
        pending.delete(step.tool_call_id)
      } else grouped.push({ step })
    } else grouped.push({ step })
  }
  return grouped
}

function stepTitle(step: MemoryQueryStep): string {
  if (step.kind === 'tool_call') return `工具 · ${step.tool_name}`
  if (step.kind === 'tool_result') return `工具结果 · ${step.tool_name}`
  if (step.kind === 'user') return '任务输入'
  if (step.kind === 'thinking') return '思考'
  if (step.kind === 'error') return '执行错误'
  return '模型输出'
}

function toolArgs(step: MemoryQueryStep): string {
  try { return JSON.stringify(JSON.parse(step.tool_args_json), null, 2) }
  catch { return step.tool_args_json }
}

function QueryDetails({ record }: { record: MemoryQueryRecord }) {
  const [steps, setSteps] = useState<MemoryQueryStep[]>([])
  const [more, setMore] = useState(false)
  const [busy, setBusy] = useState(true)
  const [error, setError] = useState('')
  const [outcome, setOutcome] = useState('')
  const page = useRef({ last: 0, more: false })
  const inFlight = useRef(false)
  const mounted = useRef(true)
  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])
  useEffect(() => {
    let disposed = false
    const refresh = async () => {
      if (inFlight.current) return
      inFlight.current = true
      const from = page.current.more ? 0 : Math.max(0, page.current.last - 1)
      try {
        const result = await api.getMemoryQuerySteps(record.id, from)
        if (disposed) return
        setSteps(current => mergeSteps(current, result.steps))
        if (from || !page.current.last) {
          page.current = { last: result.steps.at(-1)?.id || page.current.last, more: result.has_more }
          setMore(result.has_more)
        }
        setOutcome(result.outcome); setError('')
      } catch (reason) { if (!disposed) setError(String(reason)) }
      finally { inFlight.current = false; if (!disposed) setBusy(false) }
    }
    void refresh()
    const timer = window.setInterval(() => void refresh(), 3000)
    return () => { disposed = true; window.clearInterval(timer) }
  }, [record.id])
  const loadMore = async () => {
    if (inFlight.current) return
    inFlight.current = true; setBusy(true)
    try {
      const result = await api.getMemoryQuerySteps(record.id, page.current.last)
      if (!mounted.current) return
      setSteps(current => mergeSteps(current, result.steps))
      page.current = { last: result.steps.at(-1)?.id || page.current.last, more: result.has_more }
      setMore(result.has_more); setOutcome(result.outcome); setError('')
    } catch (reason) { if (mounted.current) setError(String(reason)) }
    finally { inFlight.current = false; if (mounted.current) setBusy(false) }
  }
  const grouped = groupSteps(steps)
  return <>
    <div className="memory-activity__detail-header">
      <div><strong>记忆查询</strong><span>{formatTime(record.created_at)} · {STATUS[record.status]}</span></div>
      <span className="memory-activity__step-count">{grouped.length}{more ? '+' : ''} 步</span>
    </div>
    {error && <div className="memory-message memory-message--error" role="alert">{error}</div>}
    {steps.length === 0 && <div className="memory-activity__waiting">{busy ? '正在加载执行步骤...' : record.status === 'running' ? '正在准备执行...' : '这条记录没有执行步骤'}</div>}
    <div className="memory-activity__steps">
      {grouped.map(({ step, result }, index) => <details className={`memory-activity__step memory-activity__step--${step.kind}`} key={step.id}>
        <summary><span className="memory-activity__step-index">{index + 1}</span><span className="memory-activity__step-title">{stepTitle(step)}</span><time>{formatTime(step.created_at)}</time></summary>
        {step.kind === 'tool_call' ? <div className="memory-activity__tool-details">
          <div className="memory-activity__tool-part"><span>调用参数</span><pre>{toolArgs(step)}</pre></div>
          {result ? <div className="memory-activity__tool-part"><span>工具结果 · {result.code} · {formatTime(result.created_at)}</span><pre>{result.content}</pre></div>
            : <div className="memory-activity__tool-pending">{record.status === 'running' ? '等待工具结果...' : '未记录工具结果'}</div>}
        </div> : step.kind === 'assistant'
          ? <div className="memory-activity__step-output"><MarkdownContent content={step.content} /></div>
          : <pre>{step.content}</pre>}
        {(step.truncated || result?.truncated) && <div className="memory-activity__tool-pending">内容过长，仅展示前 12000 字符。</div>}
      </details>)}
      {outcome && record.sub_session_id && <details className="memory-activity__step memory-activity__step--assistant">
        <summary><span className="memory-activity__step-title">查询结果</span></summary>
        <div className="memory-activity__step-output"><MarkdownContent content={outcome} /></div>
      </details>}
    </div>
    {more && <button className="memory-activity__more" disabled={busy} onClick={() => void loadMore()}>{busy ? '加载中...' : '更多步骤'}</button>}
  </>
}

export default function MemoryActivity() {
  const [records, setRecords] = useState<MemoryQueryRecord[]>([])
  const [selectedId, setSelectedId] = useState<number | null>(null)
  const [more, setMore] = useState(false)
  const [loading, setLoading] = useState(true)
  const [loadingMore, setLoadingMore] = useState(false)
  const [error, setError] = useState('')
  const mounted = useRef(true)
  useEffect(() => {
    let disposed = false
    let fetching = false
    let first = true
    mounted.current = true
    const refresh = async () => {
      if (fetching) return
      fetching = true
      try {
        const result = await api.listMemoryQueries()
        if (disposed) return
        setRecords(current => {
          const rows = new Map(current.map(row => [row.id, row]))
          for (const row of result.records) rows.set(row.id, row)
          return [...rows.values()].sort((a, b) => b.id - a.id)
        })
        setSelectedId(current => current ?? result.records[0]?.id ?? null)
        if (first) { setMore(result.has_more); first = false }
        setError('')
      } catch (reason) { if (!disposed) setError(String(reason)) }
      finally { fetching = false; if (!disposed) setLoading(false) }
    }
    void refresh()
    const timer = window.setInterval(() => void refresh(), 3000)
    return () => { disposed = true; mounted.current = false; window.clearInterval(timer) }
  }, [])
  const loadMore = async () => {
    setLoadingMore(true)
    try {
      const result = await api.listMemoryQueries(records.at(-1)?.id || 0)
      if (!mounted.current) return
      setRecords(current => {
        const ids = new Set(current.map(row => row.id))
        return [...current, ...result.records.filter(row => !ids.has(row.id))]
      }); setMore(result.has_more); setError('')
    } catch (reason) { if (mounted.current) setError(String(reason)) }
    finally { if (mounted.current) setLoadingMore(false) }
  }
  const selected = records.find(row => row.id === selectedId)
  return <div className="memory-activity">
    <div className="memory-activity__intro"><div><strong>任务列表</strong><span>运行中的步骤会自动更新</span></div><span className="memory-activity__total">按时间排序</span></div>
    {error && <div className="memory-message memory-message--error" role="alert">{error}</div>}
    {loading ? <div className="memory-activity__waiting">正在加载执行记录...</div> : records.length === 0 ? <div className="memory-activity__waiting">暂无查询执行记录</div> : <div className="memory-activity__layout">
      <div className="memory-activity__list" aria-label="记忆任务列表">
        {records.map(record => <button key={record.id} className={`memory-activity__job ${selectedId === record.id ? 'memory-activity__job--selected' : ''}`} onClick={() => setSelectedId(record.id)} aria-pressed={selectedId === record.id}>
          <span className="memory-activity__job-top"><strong>记忆查询</strong><span className={`memory-activity__status memory-activity__status--${STATUS_CLASS[record.status]}`}>{STATUS[record.status]}</span></span>
          <span className="memory-activity__job-task" title={record.task}>{record.task}</span>
          <span className="memory-activity__job-meta">{formatTime(record.created_at)} · {record.session_title}</span>
        </button>)}
        {more && <button className="memory-activity__more" disabled={loadingMore} onClick={() => void loadMore()}>{loadingMore ? '加载中...' : '加载更早记录'}</button>}
      </div>
      <div className="memory-activity__detail">{selected && <QueryDetails key={`${selected.id}:${selected.sub_session_id || 'direct'}`} record={selected} />}</div>
    </div>}
  </div>
}

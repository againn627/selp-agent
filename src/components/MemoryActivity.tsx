import { useEffect, useState } from 'react'
import * as api from '@/services/api'
import type { MemoryJobRecord, MemoryJobStep } from '@/types'
import { MarkdownContent } from './ChatBubble'

const KIND_LABEL: Record<MemoryJobRecord['kind'], string> = {
  remember: '主动记忆',
  extract_memory: '记忆提取',
  extract_event: '事件提取',
  maintenance_memory: '记忆整理',
  maintenance_events: '事件整理',
  recall: '记忆查询',
}

// 提取任务的 task 存的是触发原因，不是任务描述。
const EXTRACT_TRIGGER_LABEL: Record<string, string> = {
  idle: '闲置',
  catchup: '补提',
}

const STATUS_LABEL: Record<MemoryJobRecord['status'], string> = {
  queued: '排队中',
  running: '执行中',
  completed: '已完成',
  error: '失败',
  cancelled: '已取消',
}

function isExtract(job: MemoryJobRecord): boolean {
  return job.kind === 'extract_memory' || job.kind === 'extract_event'
}

function jobTitle(job: MemoryJobRecord): string {
  const label = KIND_LABEL[job.kind]
  if (isExtract(job)) return `${EXTRACT_TRIGGER_LABEL[job.task] || ''}${label}`.trim()
  return label
}

function jobDescription(job: MemoryJobRecord): string {
  if (job.kind === 'maintenance_memory') return '超容量记忆文件压回上限'
  if (job.kind === 'maintenance_events') return '事件链分批体检'
  if (isExtract(job)) return job.session_title || '处理新增会话内容'
  return job.task || job.session_title || '处理会话记忆'
}

function formatTime(timestamp: number): string {
  return new Date(timestamp * 1000).toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit' })
}

function stepTitle(step: MemoryJobStep): string {
  if (step.kind === 'task') return '任务输入'
  if (step.kind === 'thinking') return '思考'
  if (step.kind === 'assistant') return '模型输出'
  if (step.kind === 'error') return '执行错误'
  if (step.kind === 'tool_call') return `调用工具 · ${step.tool_name}`
  return `工具结果 · ${step.tool_name}`
}

function stepContent(step: MemoryJobStep): string {
  if (step.kind !== 'tool_call') return step.content
  try { return JSON.stringify(JSON.parse(step.tool_args_json), null, 2) }
  catch { return step.tool_args_json }
}

interface DisplayStep {
  step: MemoryJobStep
  result?: MemoryJobStep
}

function groupSteps(steps: MemoryJobStep[]): DisplayStep[] {
  const grouped: DisplayStep[] = []
  const pending = new Map<string, DisplayStep>()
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

export default function MemoryActivity({ requestedJobId }: { requestedJobId: string | null }) {
  const [records, setRecords] = useState<MemoryJobRecord[]>([])
  const [requestedRecord, setRequestedRecord] = useState<MemoryJobRecord | null>(null)
  const [selectedId, setSelectedId] = useState<string | null>(requestedJobId)
  const [steps, setSteps] = useState<MemoryJobStep[]>([])
  const [hasMore, setHasMore] = useState(false)
  const [loadingMore, setLoadingMore] = useState(false)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [stepsError, setStepsError] = useState('')

  useEffect(() => {
    let disposed = false
    let fetching = false
    let firstPage = true
    const refresh = async () => {
      if (fetching) return
      fetching = true
      try {
        const result = await api.listMemoryJobs()
        let requested: MemoryJobRecord | null = null
        if (firstPage && requestedJobId && !result.jobs.some((job) => job.id === requestedJobId)) {
          try { requested = await api.getMemoryJob(requestedJobId) } catch { /* 记录可能已被清理 */ }
        }
        if (!disposed) {
          setRecords((current) => {
            const latestIds = new Set(result.jobs.map((job) => job.id))
            return [...result.jobs, ...current.filter((job) => !latestIds.has(job.id))]
          })
          if (firstPage) setHasMore(result.jobs.length === 30)
          if (requested) setRequestedRecord(requested)
          firstPage = false
          setSelectedId((current) => current && (current !== requestedJobId || requested || result.jobs.some((job) => job.id === current))
            ? current : result.jobs[0]?.id || null)
          setError('')
        }
      } catch (reason) {
        if (!disposed) setError(reason instanceof Error ? reason.message : '无法加载执行记录')
      } finally {
        fetching = false
        if (!disposed) setLoading(false)
      }
    }
    void refresh()
    const timer = window.setInterval(() => void refresh(), 3000)
    return () => { disposed = true; window.clearInterval(timer) }
  }, [requestedJobId])

  const loadMore = async () => {
    if (loadingMore) return
    setLoadingMore(true)
    try {
      const result = await api.listMemoryJobs(30, records.length)
      setRecords((current) => {
        const existing = new Set(current.map((job) => job.id))
        return [...current, ...result.jobs.filter((job) => !existing.has(job.id))]
      })
      setHasMore(result.jobs.length === 30)
      setError('')
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '无法加载更早记录')
    } finally { setLoadingMore(false) }
  }

  useEffect(() => {
    setSteps([])
    setStepsError('')
    if (!selectedId) return
    let disposed = false
    let fetching = false
    let cursor = 0
    const refresh = async () => {
      if (fetching) return
      fetching = true
      try {
        // 分页补齐历史步骤；后续轮询只取新增步骤。
        for (let page = 0; page < 10; page++) {
          const result = await api.getMemoryJobSteps(selectedId, Math.max(0, cursor - 1))
          if (disposed) return
          if (result.steps.length) {
            cursor = result.steps[result.steps.length - 1].id
            setSteps((current) => {
              const updates = new Map(result.steps.map((step) => [step.id, step]))
              const existing = new Set(current.map((step) => step.id))
              return [...current.map((step) => updates.get(step.id) || step), ...result.steps.filter((step) => !existing.has(step.id))]
            })
          }
          if (result.steps.length < 100) break
        }
        if (!disposed) setStepsError('')
      } catch (reason) {
        if (!disposed) setStepsError(reason instanceof Error ? reason.message : '无法加载执行步骤')
      } finally { fetching = false }
    }
    void refresh()
    const timer = window.setInterval(() => void refresh(), 1500)
    return () => { disposed = true; window.clearInterval(timer) }
  }, [selectedId])

  const visibleRecords = requestedRecord && !records.some((job) => job.id === requestedRecord.id)
    ? [requestedRecord, ...records] : records
  const selected = visibleRecords.find((job) => job.id === selectedId)
  const displaySteps = groupSteps(steps)

  return <div className="memory-activity" role="region" aria-label="记忆执行内容">
    <div className="memory-activity__intro">
      <div><strong>任务列表</strong><span>运行中的步骤会自动更新</span></div>
      <span className="memory-activity__total">{requestedRecord ? '当前任务置顶' : '按时间排序'}</span>
    </div>
    {error && <div className="memory-message memory-message--error">{error}</div>}
    {loading && visibleRecords.length === 0 ? <div className="event-memory__placeholder">正在加载执行记录...</div> : visibleRecords.length === 0 ? (
      <div className="event-memory__placeholder">暂无记忆 Agent 执行记录</div>
    ) : <div className="memory-activity__layout">
      <div className="memory-activity__list" aria-label="记忆任务列表">
        {visibleRecords.map((job) => <button key={job.id} className={`memory-activity__job ${selectedId === job.id ? 'memory-activity__job--selected' : ''}`}
          onClick={() => setSelectedId(job.id)} aria-pressed={selectedId === job.id}>
          <span className="memory-activity__job-top"><strong>{jobTitle(job)}</strong><span className={`memory-activity__status memory-activity__status--${job.status}`}>{STATUS_LABEL[job.status]}</span></span>
          <span className="memory-activity__job-task">{jobDescription(job)}</span>
          <span className="memory-activity__job-meta">{formatTime(job.created_at)}{job.session_title ? ` · ${job.session_title}` : ''}</span>
        </button>)}
        {hasMore && <button className="memory-activity__more" disabled={loadingMore} onClick={() => { void loadMore() }}>{loadingMore ? '加载中...' : '加载更早记录'}</button>}
      </div>
      <div className="memory-activity__detail">
        {selected && <>
          <div className="memory-activity__detail-header">
            <div><strong>{jobTitle(selected)}</strong><span>{formatTime(selected.created_at)} · {STATUS_LABEL[selected.status]}</span></div>
            <span className="memory-activity__step-count">{displaySteps.length} 步</span>
          </div>
          {selected.error && <div className="memory-message memory-message--error">{selected.error}</div>}
          {stepsError && <div className="memory-message memory-message--error">{stepsError}</div>}
          {steps.length === 0 && <div className="memory-activity__waiting">{selected.status === 'queued' ? '等待执行' : selected.status === 'running' ? '正在准备执行...' : selected.kind.startsWith('maintenance') && selected.status === 'completed' ? '本次没有需要整理的记忆' : '这条记录没有执行步骤'}</div>}
          <div className="memory-activity__steps">
            {displaySteps.map(({ step, result }, index) => <details key={step.id} className={`memory-activity__step memory-activity__step--${step.kind}`}>
              <summary><span className="memory-activity__step-index">{index + 1}</span><span className="memory-activity__step-title">{step.kind === 'tool_call' ? `工具 · ${step.tool_name}` : stepTitle(step)}</span><time>{formatTime(step.created_at)}</time></summary>
              {step.kind === 'tool_call' ? <div className="memory-activity__tool-details">
                <div className="memory-activity__tool-part"><span>调用参数</span><pre>{stepContent(step)}</pre></div>
                {result ? <div className="memory-activity__tool-part"><span>工具结果 · {formatTime(result.created_at)}</span><pre>{stepContent(result)}</pre></div>
                  : <div className="memory-activity__tool-pending">{selected.status === 'running' ? '等待工具结果...' : '未记录工具结果'}</div>}
              </div> : step.kind === 'assistant'
                ? <div className="memory-activity__step-output"><MarkdownContent content={stepContent(step)} /></div>
                : <pre>{stepContent(step)}</pre>}
            </details>)}
          </div>
        </>}
      </div>
    </div>}
  </div>
}

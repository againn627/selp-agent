import { useEffect, useRef, useState } from 'react'
import * as api from '@/services/api'
import { useUIStore } from '@/stores/uiStore'
import type { MemoryJobRecord, MemoryJobStep } from '@/types'

const KIND_LABEL: Record<MemoryJobRecord['kind'], string> = {
  remember: '主动记忆',
  extract: '会话提取',
  maintenance: '每日整理',
  recall: '记忆查询',
}

const STATUS_LABEL: Record<MemoryJobRecord['status'], string> = {
  queued: '排队中',
  running: '执行中',
  completed: '已完成',
  error: '失败',
}

function jobTitle(job: MemoryJobRecord): string {
  if (job.kind === 'extract') return job.task === 'idle' ? '闲置会话提取' : '压缩触发提取'
  return KIND_LABEL[job.kind]
}

function jobDescription(job: MemoryJobRecord): string {
  if (job.kind === 'maintenance') return '检查记忆重复、冲突和过时内容'
  if (job.kind === 'extract') return job.session_title || '处理新增会话内容'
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

export default function MemoryActivityDialog() {
  const { memoryActivityOpen, memoryActivityJobId, closeMemoryActivity } = useUIStore()
  const closeButtonRef = useRef<HTMLButtonElement>(null)

  useEffect(() => {
    if (!memoryActivityOpen) return
    const previousFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null
    closeButtonRef.current?.focus()
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') closeMemoryActivity()
    }
    window.addEventListener('keydown', onKeyDown)
    return () => {
      window.removeEventListener('keydown', onKeyDown)
      if (previousFocus?.isConnected) previousFocus.focus()
    }
  }, [memoryActivityOpen, closeMemoryActivity])

  if (!memoryActivityOpen) return null
  return <div className="memory-activity-overlay" onClick={(event) => { if (event.target === event.currentTarget) closeMemoryActivity() }}>
    <section className="memory-activity-dialog" role="dialog" aria-modal="true" aria-labelledby="memory-activity-title">
      <header className="memory-activity-dialog__header">
        <div><h2 id="memory-activity-title">记忆执行记录</h2><p>记忆 Agent 的任务与完整执行过程</p></div>
        <button ref={closeButtonRef} className="dialog__close" onClick={closeMemoryActivity} aria-label="关闭执行记录">×</button>
      </header>
      <MemoryActivity key={memoryActivityJobId || 'all'} requestedJobId={memoryActivityJobId} />
    </section>
  </div>
}

function MemoryActivity({ requestedJobId }: { requestedJobId: string | null }) {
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
            <span className="memory-activity__step-count">{steps.length} 步</span>
          </div>
          {selected.error && <div className="memory-message memory-message--error">{selected.error}</div>}
          {stepsError && <div className="memory-message memory-message--error">{stepsError}</div>}
          {steps.length === 0 && <div className="memory-activity__waiting">{selected.status === 'queued' ? '等待执行' : selected.status === 'running' ? '正在准备执行...' : selected.kind === 'maintenance' && selected.status === 'completed' ? '本次没有需要整理的记忆' : '这条记录没有执行步骤'}</div>}
          <div className="memory-activity__steps">
            {steps.map((step, index) => <details key={step.id} className={`memory-activity__step memory-activity__step--${step.kind}`}>
              <summary><span className="memory-activity__step-index">{index + 1}</span><span className="memory-activity__step-title">{stepTitle(step)}</span><time>{formatTime(step.created_at)}</time></summary>
              <pre>{stepContent(step)}</pre>
            </details>)}
          </div>
        </>}
      </div>
    </div>}
  </div>
}

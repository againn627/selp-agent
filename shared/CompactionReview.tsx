import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { marked } from 'marked'
import { BookOpen, Check, ChevronRight, Copy, FileText, LoaderCircle, X } from 'lucide-react'
import type { SyncCompaction } from './sessionSync'
import { runPresentation } from './runPresentation'
import './compactionReview.css'

export interface CompactionDetail {
  compaction: SyncCompaction
  usage: { request_count: number; prompt_tokens: number; cached_tokens: number; completion_tokens: number } | null
  messages: Array<{ id: number; kind?: string; role: string; content: string; tool_name?: string; tool_args?: unknown; tool_call_id?: string; code?: string; loading?: boolean }>
  documents: Array<{ path: string; content: string }>
}
export type CompactionMessage = CompactionDetail['messages'][number]
export type CompactionStep =
  | { kind: 'tool'; message: CompactionMessage; result?: CompactionMessage }
  | { kind: 'thinking' | 'assistant' | 'feedback'; message: CompactionMessage }
type ReviewProps = {
  compaction: SyncCompaction
  load: (session: string, id: string) => Promise<CompactionDetail>
  variant?: 'inline' | 'trigger'
  history?: SyncCompaction[]
  renderStep: (step: CompactionStep) => ReactNode
  isToolFailed: (code?: string) => boolean
}
export type CompactionViewProps = Omit<ReviewProps, 'renderStep' | 'isToolFailed'>
function compactionLabel(status: SyncCompaction['status']): string {
  return runPresentation({ status: status === 'failed' ? 'error' : status === 'stopped' ? 'cancelled' : status }).label
}
const escape = (text: string) => text.replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]!)
const basename = (path: string) => path.split(/[\\/]/).filter(Boolean).pop() || path
const fileTitle = (path: string) => path === 'summary.md' ? '本次摘要' : basename(path).replace(/\.md$/i, '')
function duration(c: SyncCompaction): string {
  if (!c.finished_at) return ''
  const seconds = Math.max(0, Math.round(c.finished_at - c.started_at))
  return seconds < 60 ? `${seconds}秒` : `${Math.floor(seconds / 60)}分${seconds % 60 ? `${seconds % 60}秒` : ''}`
}
function timestamp(value: number): string {
  return new Date(value * 1000).toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false })
}

function CompactionUsage({ usage }: { usage: CompactionDetail['usage'] }) {
  if (!usage) return null
  return <div className="compact-review__meta">
    压缩用量 · {usage.request_count} 次请求 · 输入 {usage.prompt_tokens.toLocaleString('zh-CN')}（含缓存 {usage.cached_tokens.toLocaleString('zh-CN')}） · 输出 {usage.completion_tokens.toLocaleString('zh-CN')} tokens
  </div>
}
/** Decode file envelopes for reading; the exact returned JSON remains available separately. */
export function formatCompactionResult(content: string): { text: string; raw?: string } {
  try {
    const value = JSON.parse(content)
    if (value && typeof value === 'object' && typeof value.content === 'string') {
      return { text: value.content, raw: JSON.stringify(value, null, 2) }
    }
    return { text: JSON.stringify(value, null, 2) }
  } catch { return { text: content } }
}
/** Preserve execution order; pair results with their call without displaying them twice. */
export function compactionTimeline(messages: CompactionMessage[], running = false): CompactionStep[] {
  const steps: CompactionStep[] = []
  const pending = new Map<string, Extract<CompactionStep, { kind: 'tool' }>>()
  for (const message of messages) {
    if (message.kind === 'tool_call') {
      const step: Extract<CompactionStep, { kind: 'tool' }> = { kind: 'tool', message: { ...message, loading: running } }
      steps.push(step)
      if (message.tool_call_id) pending.set(message.tool_call_id, step)
    } else if (message.kind === 'tool_result') {
      const call = message.tool_call_id ? pending.get(message.tool_call_id) : undefined
      if (call) {
        call.result = message
        call.message.loading = false
        pending.delete(message.tool_call_id!)
      }
    } else if (message.kind === 'thinking') {
      steps.push({ kind: 'thinking', message })
    } else if (message.kind === 'assistant' && message.content.trim()) {
      steps.push({ kind: 'assistant', message })
    } else if (message.kind === 'notice' && message.role === 'user') {
      // Validation feedback is part of the correction loop. Configuration notices are not.
      steps.push({ kind: 'feedback', message })
    }
  }
  return steps
}

/** Links resolve only against this saved manifest, never against live workspace files. */
export function snapshotPath(current: string, target: string): string | null {
  if (/^[a-z][a-z\d+.-]*:/i.test(target) || target.startsWith('/') || target.startsWith('\\')) return null
  try {
    const parts = current.split('/').slice(0, -1)
    for (const part of decodeURIComponent(target.split('#')[0]).replace(/\\/g, '/').split('/')) {
      if (part === '..') { if (!parts.length) return null; parts.pop() }
      else if (part && part !== '.') parts.push(part)
    }
    return parts.join('/')
  } catch { return null }
}

function Document({ path, content, paths, select }: { path: string; content: string; paths: Set<string>; select: (path: string) => void }) {
  const html = useMemo(() => {
    const renderer = new marked.Renderer()
    renderer.html = token => escape(token.text)
    renderer.image = token => escape(token.text || '图片')
    renderer.link = token => {
      const label = renderer.parser.parseInline(token.tokens)
      const resolved = snapshotPath(path, token.href)
      if (resolved && paths.has(resolved)) return `<a href="#" data-snapshot="${escape(resolved)}">${label}</a>`
      if (/^https?:/i.test(token.href)) return `<a href="${escape(token.href)}" target="_blank" rel="noopener noreferrer">${label}</a>`
      return label
    }
    return marked.parse(content, { async: false, gfm: true, renderer }) as string
  }, [path, content, paths])
  return <div className="markdown-body compact-review__markdown" dangerouslySetInnerHTML={{ __html: html }} onClick={event => {
    const link = event.target instanceof Element ? event.target.closest<HTMLElement>('[data-snapshot]') : null
    if (link?.dataset.snapshot) { event.preventDefault(); select(link.dataset.snapshot) }
  }} />
}

export function CompactionEvent({ compaction, load, variant = 'inline', history, renderStep, isToolFailed }: ReviewProps) {
  const [isOpen, setIsOpen] = useState(false)
  const [processOpen, setProcessOpen] = useState(false)
  const [recordId, setRecordId] = useState(compaction.id)
  const [loaded, setLoaded] = useState<CompactionDetail | null>(null)
  const [error, setError] = useState('')
  const [selected, setSelected] = useState('summary.md')
  const [copied, setCopied] = useState(false)
  const dialog = useRef<HTMLDivElement>(null)
  const contentPane = useRef<HTMLDivElement>(null)
  const records = history?.length ? history : [compaction]
  const c = records.find(item => item.id === recordId) || compaction
  const detail = loaded?.compaction.id === c.id ? loaded : null
  const needsDetail = isOpen || processOpen
  useEffect(() => {
    if (!needsDetail) return
    let disposed = false
    let timer: ReturnType<typeof setTimeout> | undefined
    async function refresh() {
      try {
        const result = await load(c.session_id, c.id)
        if (disposed) return
        setLoaded(result); setError('')
        if (result.compaction.status === 'running') timer = setTimeout(refresh, 2000)
      } catch (e) { if (!disposed) setError(e instanceof Error ? e.message : String(e)) }
    }
    void refresh()
    return () => { disposed = true; clearTimeout(timer) }
  }, [needsDetail, c.id, c.session_id, c.status, load])
  useEffect(() => {
    if (!isOpen) return
    const previous = document.activeElement as HTMLElement | null
    dialog.current?.focus()
    const handler = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setIsOpen(false)
      if (event.key === 'Tab' && dialog.current) {
        const controls = [...dialog.current.querySelectorAll<HTMLElement>('button:not(:disabled), a[href], select, summary')].filter(item => item.getClientRects().length > 0)
        const first = controls[0], last = controls[controls.length - 1]
        if (event.shiftKey && (document.activeElement === first || document.activeElement === dialog.current)) { event.preventDefault(); last?.focus() }
        else if (!event.shiftKey && (document.activeElement === last || document.activeElement === dialog.current)) { event.preventDefault(); first?.focus() }
      }
    }
    document.addEventListener('keydown', handler)
    return () => { document.removeEventListener('keydown', handler); previous?.focus() }
  }, [isOpen])
  useEffect(() => { if (contentPane.current) contentPane.current.scrollTop = 0 }, [selected, c.id])
  const files = useMemo(() => [...(detail?.documents || [])].sort((a, b) => {
    if (a.path === b.path) return 0
    if (a.path === 'summary.md') return -1
    if (b.path === 'summary.md') return 1
    return a.path.localeCompare(b.path, 'zh-CN', { numeric: true })
  }), [detail?.documents])
  const paths = useMemo(() => new Set(files.map(f => f.path)), [files])
  const file = files.find(f => f.path === selected) || files[0]
  const info = detail?.compaction || c
  const timeline = useMemo(() => compactionTimeline(detail?.messages || [], info.status === 'running'), [detail?.messages, info.status])
  const stepCount = detail ? timeline.filter(step => step.kind === 'tool' || step.kind === 'thinking').length : compaction.step_count
  const failures = detail ? timeline.filter(step => step.kind === 'tool' && step.result && isToolFailed(step.result.code)).length : compaction.tool_failures
  const selectFile = (path: string) => { setSelected(path); setCopied(false) }
  const open = () => { setRecordId(compaction.id); selectFile('summary.md'); setError(''); setIsOpen(true) }
  const process = detail && <div className="compact-review__process">
    <CompactionUsage usage={detail.usage} />
    {info.error && <div className="compact-review__notice is-error" role="alert">{info.error}</div>}
    {timeline.map(step => <div className={`compact-review__trace-item is-${step.kind}`} key={step.message.id}>
      {step.kind === 'feedback' ? <div className="compact-review__notice is-error" role="status">{step.message.content}</div> : renderStep(step)}
    </div>)}
    {timeline.length === 0 && <p className="compact-review__no-operations">{info.status === 'running' ? '正在整理，过程记录将在执行后显示。' : '这份交接记录没有模型执行步骤。'}</p>}
  </div>

  return <>
    {variant === 'trigger' ? <button type="button" className="compact-review-trigger" onClick={open} title={`查看本轮交接摘要${records.length > 1 ? `（${records.length}次）` : ''}`} aria-label="查看交接摘要">
      <BookOpen size={14} /><span>查看摘要</span>{records.length > 1 && <span className="compact-review-trigger__count">{records.length}</span>}
    </button> : <div className="compact-event">
      <div className="compact-event__head"><button type="button" className="compact-event__toggle" onClick={() => setProcessOpen(value => !value)} aria-expanded={processOpen}>
        <ChevronRight size={13} className={`compact-review__chevron${processOpen ? ' is-open' : ''}`} />
        {compaction.status === 'running' ? <LoaderCircle size={14} className="compact-review__spinner" /> : <BookOpen size={14} />}
        <span className="compact-event__title">上下文整理</span><span className={compaction.status === 'failed' ? 'compact-event__error' : ''}>{compactionLabel(compaction.status)}</span>
        {duration(compaction) && <span>{duration(compaction)}</span>}
        {stepCount !== undefined && stepCount > 0 && <span>{stepCount} 个步骤</span>}
        {failures !== undefined && failures > 0 && <span className="compact-event__error">{failures} 个工具失败</span>}
      </button><button type="button" className="compact-event__view" onClick={open}><FileText size={13} />查看摘要</button></div>
      {processOpen && <div className="compact-event__process">
        {error && <div className="compact-review__notice is-error" role="alert">{error}</div>}
        {!detail && !error && <div className="compact-review__loading" role="status">正在读取整理过程…</div>}
        {detail && process}
      </div>}
    </div>}
    {isOpen && createPortal(<div className="compact-review__overlay" onClick={e => { if (e.target === e.currentTarget) setIsOpen(false) }}>
      <div className="compact-review" role="dialog" aria-modal="true" aria-label="交接摘要" tabIndex={-1} ref={dialog}>
        <header className="compact-review__header">
          <div className="compact-review__heading"><span className="compact-review__heading-icon"><BookOpen size={19} strokeWidth={1.7} /></span>
            <div><div className="compact-review__title"><strong>交接摘要</strong><span className={`compact-review__badge is-${info.status}`}>{compactionLabel(info.status)}</span></div>
              <div className="compact-review__meta">{timestamp(info.started_at)}{duration(info) && ` · 用时${duration(info)}`}</div>
              {detail && <CompactionUsage usage={detail.usage} />}
            </div>
          </div>
          <div className="compact-review__header-actions">
            {records.length > 1 && <select aria-label="选择交接记录" value={c.id} onChange={event => { setRecordId(event.target.value); selectFile('summary.md'); setError('') }}>
              {[...records].reverse().map((item, i) => <option key={item.id} value={item.id}>第{records.length - i}次 · {timestamp(item.started_at)}</option>)}
            </select>}
            {file && info.status === 'completed' && <button type="button" className="compact-review__copy" title="复制当前文档" onClick={() => { void navigator.clipboard.writeText(file.content).then(() => setCopied(true)).catch(() => setError('复制失败，请手动复制正文。')) }}>{copied ? <Check size={14} /> : <Copy size={14} />}{copied ? '已复制' : '复制'}</button>}
            <button type="button" className="compact-review__icon-button" onClick={() => setIsOpen(false)} aria-label="关闭"><X size={18} /></button>
          </div>
        </header>
        {error && <div className="compact-review__notice is-error" role="alert">{error}</div>}
        {!detail && !error && <div className="compact-review__empty" role="status"><LoaderCircle size={18} className="compact-review__spinner" />正在读取交接记录…</div>}
        {detail && (info.status !== 'completed' ? <div className="compact-review__empty">本次整理尚未完成，暂时没有可查看的摘要。整理过程可在对话中展开查看。</div> : <div className="compact-review__body">
          <aside className="compact-review__files" aria-label="本次交接文件">
            {files.map((f, i) => <DocumentListItem key={f.path} path={f.path} firstAppendix={f.path !== 'summary.md' && (i === 0 || files[i - 1].path === 'summary.md')} selected={f.path === file?.path} onSelect={() => selectFile(f.path)} />)}
          </aside>
          <div className="compact-review__document">
            {file ? <div className="compact-review__content" ref={contentPane}><Document path={file.path} content={file.content} paths={paths} select={selectFile} /></div> : <div className="compact-review__empty">没有可查看的交接文件。</div>}
          </div>
        </div>)}
      </div>
    </div>, document.body)}
  </>
}

function DocumentListItem({ path, firstAppendix, selected, onSelect }: { path: string; firstAppendix: boolean; selected: boolean; onSelect: () => void }) {
  return <>
    {(path === 'summary.md' || firstAppendix) && <div className="compact-review__file-group">{path === 'summary.md' ? '摘要' : '事项文档'}</div>}
    <button type="button" className={`compact-review__file${selected ? ' is-selected' : ''}`} aria-pressed={selected} title={path} onClick={onSelect}><FileText size={15} /><span>{fileTitle(path)}</span></button>
  </>
}

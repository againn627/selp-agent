import { useEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { marked } from 'marked'
import { BookOpen, Check, Copy, FileText, LoaderCircle, X } from 'lucide-react'
import type { SyncCompaction } from './sessionSync'
import { runPresentation } from './runPresentation'
import './compactionReview.css'

export interface CompactionDetail {
  compaction: SyncCompaction
  summary: string
}

type ReviewProps = {
  compaction: SyncCompaction
  load: (session: string, id: string) => Promise<CompactionDetail>
  variant?: 'inline' | 'trigger'
  history?: SyncCompaction[]
}
function compactionLabel(status: SyncCompaction['status']): string {
  return runPresentation({ status: status === 'failed' ? 'error' : status === 'stopped' ? 'cancelled' : status }).label
}
const escape = (text: string) => text.replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]!)
function duration(c: SyncCompaction): string {
  if (!c.finished_at) return ''
  const seconds = Math.max(0, Math.round(c.finished_at - c.started_at))
  return seconds < 60 ? `${seconds}秒` : `${Math.floor(seconds / 60)}分${seconds % 60 ? `${seconds % 60}秒` : ''}`
}
function timestamp(value: number): string {
  return new Date(value * 1000).toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false })
}
function tokenChange(c: SyncCompaction) {
  const format = (n: number) => n >= 1000 ? (Math.round(n / 100) / 10) + 'k' : String(n)
  return c.before_tokens != null && c.after_tokens != null
    ? format(c.before_tokens) + ' → 约 ' + format(c.after_tokens) + ' tokens' : ''
}

function Summary({ content }: { content: string }) {
  const html = useMemo(() => {
    const renderer = new marked.Renderer()
    renderer.html = token => escape(token.text)
    renderer.image = token => escape(token.text || '图片')
    renderer.link = token => {
      const label = renderer.parser.parseInline(token.tokens)
      if (/^https?:/i.test(token.href)) return `<a href="${escape(token.href)}" target="_blank" rel="noopener noreferrer">${label}</a>`
      return label
    }
    return marked.parse(content, { async: false, gfm: true, renderer }) as string
  }, [content])
  return <div className="markdown-body compact-review__markdown" dangerouslySetInnerHTML={{ __html: html }} />
}

export function CompactionEvent({ compaction, load, variant = 'inline', history }: ReviewProps) {
  const [isOpen, setIsOpen] = useState(false)
  const [recordId, setRecordId] = useState(compaction.id)
  const [loaded, setLoaded] = useState<CompactionDetail | null>(null)
  const [error, setError] = useState('')
  const [copied, setCopied] = useState(false)
  const dialog = useRef<HTMLDivElement>(null)
  const contentPane = useRef<HTMLDivElement>(null)
  const records = history?.length ? history : [compaction]
  const c = records.find(item => item.id === recordId) || compaction
  const detail = loaded?.compaction.id === c.id ? loaded : null
  useEffect(() => {
    if (!isOpen) return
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
  }, [isOpen, c.id, c.session_id, c.status, load])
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
  useEffect(() => { if (contentPane.current) contentPane.current.scrollTop = 0 }, [c.id])
  const info = c.status === 'running' && detail ? detail.compaction : c
  const open = () => { setRecordId(compaction.id); setCopied(false); setError(''); setIsOpen(true) }
  return <>
    {variant === 'trigger' ? <button type="button" className="compact-review-trigger" onClick={open} title={`查看本轮交接摘要${records.length > 1 ? `（${records.length}次）` : ''}`} aria-label="查看交接摘要">
      <BookOpen size={14} /><span>查看摘要</span>{records.length > 1 && <span className="compact-review-trigger__count">{records.length}</span>}
    </button> : <div className="compact-event">
      <div className="compact-event__head">
        <button type="button" className="compact-event__toggle" onClick={open}>
          {compaction.status === 'running' ? <LoaderCircle size={14} className="compact-review__spinner" /> : <BookOpen size={14} />}
          <span className="compact-event__title">{compaction.status === 'completed' ? '上下文已压缩' : '上下文整理' + compactionLabel(compaction.status)}</span>
          {tokenChange(compaction) && <span>{tokenChange(compaction)}</span>}
          {duration(compaction) && <span>{duration(compaction)}</span>}
        </button>
        <button type="button" className="compact-event__view" onClick={open}><FileText size={13} />查看摘要</button>
      </div>
    </div>}
    {isOpen && createPortal(<div className="compact-review__overlay" onClick={e => { if (e.target === e.currentTarget) setIsOpen(false) }}>
      <div className="compact-review" role="dialog" aria-modal="true" aria-label="交接摘要" tabIndex={-1} ref={dialog}>
        <header className="compact-review__header">
          <div className="compact-review__heading"><span className="compact-review__heading-icon"><BookOpen size={19} strokeWidth={1.7} /></span>
            <div><div className="compact-review__title"><strong>交接摘要</strong><span className={`compact-review__badge is-${info.status}`}>{compactionLabel(info.status)}</span></div>
              <div className="compact-review__meta">{timestamp(info.started_at)}{detail?.summary && " · " + Array.from(detail.summary).length + " 字符"}{tokenChange(info) && " · " + tokenChange(info)}{duration(info) && ` · 用时${duration(info)}`}</div>
            </div>
          </div>
          <div className="compact-review__header-actions">
            {records.length > 1 && <select aria-label="选择交接记录" value={c.id} onChange={event => { setRecordId(event.target.value); setCopied(false); setError('') }}>
              {[...records].reverse().map((item, i) => <option key={item.id} value={item.id}>第{records.length - i}次 · {timestamp(item.started_at)}</option>)}
            </select>}
            {detail && info.status === 'completed' && <button type="button" className="compact-review__copy" title="复制摘要" onClick={() => { void navigator.clipboard.writeText(detail.summary).then(() => setCopied(true)).catch(() => setError('复制失败，请手动复制正文。')) }}>{copied ? <Check size={14} /> : <Copy size={14} />}{copied ? '已复制' : '复制'}</button>}
            <button type="button" className="compact-review__icon-button" onClick={() => setIsOpen(false)} aria-label="关闭"><X size={18} /></button>
          </div>
        </header>
        {error && <div className="compact-review__notice is-error" role="alert">{error}</div>}
        {!detail && !error && <div className="compact-review__empty" role="status"><LoaderCircle size={18} className="compact-review__spinner" />正在读取交接记录…</div>}
        {detail && (info.status !== 'completed'
          ? <div className="compact-review__empty">{info.error || (info.status === 'running' ? '正在生成交接摘要…' : '本次整理未完成，原上下文已保留。')}</div>
          : <div className="compact-review__content" ref={contentPane} key={c.id}>
              <Summary content={detail.summary} />
            </div>)}
      </div>
    </div>, document.body)}
  </>
}

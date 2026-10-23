import { useEffect, useMemo, useState, type CSSProperties } from 'react'
import { FileCode, FileSearch, FileDiff, X } from 'lucide-react'
import * as api from '@/services/api'
import type { ChangeSummary, ChangedFile } from '@/services/api'
import { useWorkspaceStore, workspaceTarget } from '@/stores/workspaceStore'
import '@/styles/changes.css'

const STATUS: Record<ChangedFile['status'], string> = {
  added: '新增', modified: '修改', deleted: '删除',
}

function filename(path: string): string {
  return path.split(/[\\/]/).pop() || path
}

function Counts({ file }: { file: ChangedFile }) {
  if (file.note && !file.diff && file.added_chars == null) return <span className="change-review__note">无法逐行比较</span>
  const title = file.added_chars != null ? `新增 ${file.added_chars}、删除 ${file.deleted_chars} 字符` : '新增／删除行数'
  return <span className="change-review__counts" title={title}><span>+{file.added}</span> <span>-{file.deleted}</span></span>
}

interface DiffRow {
  kind: 'hunk' | 'add' | 'del' | 'ctx' | 'meta'
  oldNo: number | null
  newNo: number | null
  text: string
}

const HUNK_HEADER = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/

/** 把 unified diff 解析成带行号的行集合；删除行用旧行号，其余用新行号。 */
function parseUnifiedDiff(diff: string): DiffRow[] {
  const rows: DiffRow[] = []
  const lines = diff.split('\n')
  let oldNo = 1
  let newNo = 1
  lines.forEach((line, index) => {
    if (index === lines.length - 1 && line === '') return
    const hunk = HUNK_HEADER.exec(line)
    if (hunk) {
      oldNo = Number(hunk[1])
      newNo = Number(hunk[2])
      rows.push({ kind: 'hunk', oldNo: null, newNo: null, text: line })
      return
    }
    if (line.startsWith('--- ') || line.startsWith('+++ ')) return
    if (line.startsWith('\\')) {
      rows.push({ kind: 'meta', oldNo: null, newNo: null, text: line.slice(1).trim() })
      return
    }
    const prefix = line[0]
    const text = line.slice(1)
    if (prefix === '+') rows.push({ kind: 'add', oldNo: null, newNo: newNo++, text })
    else if (prefix === '-') rows.push({ kind: 'del', oldNo: oldNo++, newNo: null, text })
    else if (prefix === ' ' || line === '') rows.push({ kind: 'ctx', oldNo: oldNo++, newNo: newNo++, text })
    // 差异被截断时会留下不带前缀的残片，按普通文本展示，避免错位。
    else rows.push({ kind: 'meta', oldNo: null, newNo: null, text: line })
  })
  return rows
}

function DiffContent({ diff }: { diff: string }) {
  const rows = useMemo(() => parseUnifiedDiff(diff), [diff])
  const maxNo = rows.reduce((max, row) => Math.max(max, row.oldNo ?? 0, row.newNo ?? 0), 1)
  const style = { '--change-ln-ch': `${Math.max(String(maxNo).length, 2)}ch` } as CSSProperties
  // 首个 hunk 就在最前面，不需要额外的分隔条。
  const firstHunk = rows.findIndex((row) => row.kind === 'hunk')
  return <div className="change-review__diff" style={style}>
    {rows.map((row, index) => row.kind === 'hunk'
      ? index === firstHunk ? null : <div key={index} className="change-review__diff-row is-gap" />
      : row.kind === 'meta'
        ? <div key={index} className="change-review__diff-row is-meta">{'\\ '}{row.text}</div>
        : <div key={index} className={`change-review__diff-row is-${row.kind}`}>
          <span className="change-review__ln">{row.kind === 'del' ? row.oldNo : row.newNo}</span>
          <span className="change-review__sign">{row.kind === 'add' ? '+' : row.kind === 'del' ? '-' : ''}</span>
          <span className="change-review__code">{row.text || ' '}</span>
        </div>)}
  </div>
}

export default function ChangeReview({ sessionId, summary }: { sessionId: string; summary: ChangeSummary }) {
  const [open, setOpen] = useState(false)
  const [files, setFiles] = useState<ChangedFile[] | null>(null)
  const [selected, setSelected] = useState(0)
  const [error, setError] = useState('')

  useEffect(() => {
    if (!open) return
    const onKeyDown = (event: KeyboardEvent) => { if (event.key === 'Escape') setOpen(false) }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [open])

  useEffect(() => {
    setFiles(null)
    setSelected(0)
  }, [summary.run_id])

  if (summary.files.length === 0) return null
  const added = summary.files.reduce((total, file) => total + file.added, 0)
  const deleted = summary.files.reduce((total, file) => total + file.deleted, 0)

  const show = async () => {
    setOpen(true)
    if (files) return
    setError('')
    try {
      const detail = await api.loadChangeDetail(sessionId, summary.run_id)
      setFiles(detail.files)
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '加载变更失败')
    }
  }

  const selectedFile = files?.[selected]
  const canOpenFile = selectedFile?.status !== 'deleted' && workspaceTarget(selectedFile?.path || '')?.kind === 'file'
  return <>
    <button className="change-review__card" onClick={() => void show()}>
      <span className="change-review__icon"><FileDiff size={19} strokeWidth={1.7} /></span>
      <span className="change-review__card-text">
        <strong>{summary.files.length === 1 ? `${STATUS[summary.files[0].status]} ${filename(summary.files[0].path)}` : `本轮变更 ${summary.files.length} 个文件`}</strong>
        <span className="change-review__counts"><span>+{added}</span> <span>-{deleted}</span>{summary.partial && <em>部分文件未记录</em>}</span>
      </span>
      <span className="change-review__action">查看变更</span>
    </button>
    {open && <div className="change-review__overlay" onMouseDown={(event) => { if (event.target === event.currentTarget) setOpen(false) }}>
      <section className="change-review__dialog" role="dialog" aria-modal="true" aria-label="本轮文件变更">
        <header className="change-review__header">
          <div><strong>本轮文件变更</strong><span>{summary.files.length} 个文件 · +{added} −{deleted} 行</span></div>
          <button onClick={() => setOpen(false)} aria-label="关闭变更查看"><X size={19} /></button>
        </header>
        {summary.partial && <p className="change-review__warning">采集达到范围或大小上限，部分文件可能未记录。</p>}
        {error ? <p className="change-review__empty">{error}</p> : !files ? <p className="change-review__empty">正在加载...</p> :
          <div className="change-review__body">
            <nav className="change-review__files" aria-label="变更文件">
              {files.map((file, index) => <button key={`${file.path}-${index}`} className={index === selected ? 'is-selected' : ''} onClick={() => setSelected(index)} title={file.path}>
                <span>{filename(file.path)}</span><small data-status={file.status}>{STATUS[file.status]}</small><Counts file={file} />
              </button>)}
            </nav>
            {selectedFile && <div className="change-review__diff-panel">
              <div className="change-review__filebar">
                <FileCode size={14} aria-hidden="true" />
                <span className="change-review__filepath" title={selectedFile.path}>{selectedFile.path}</span>
                <button
                  type="button"
                  className="change-review__open"
                  disabled={!canOpenFile}
                  title={canOpenFile ? `在工作区中查看 ${selectedFile.path}` : '当前文件无法在工作区打开'}
                  aria-label="在工作区中查看"
                  onClick={() => {
                    useWorkspaceStore.getState().open(selectedFile.path)
                    setOpen(false)
                  }}
                >
                  <FileSearch size={15} aria-hidden="true" />
                </button>
              </div>
              {selectedFile.added_chars != null && <p className="change-review__note">字符变更：新增 {selectedFile.added_chars}、删除 {selectedFile.deleted_chars}（空格和换行各按一个字符计算）</p>}
              {selectedFile.note && <p className="change-review__warning">{selectedFile.note}</p>}
              {selectedFile.diff ? <DiffContent diff={selectedFile.diff} /> : <p className="change-review__empty">{selectedFile.note || '没有可展示的逐行差异'}</p>}
            </div>}
          </div>}
      </section>
    </div>}
  </>
}

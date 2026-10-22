import { useEffect, useState } from 'react'
import { FileDiff, PanelRightOpen, X } from 'lucide-react'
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

function DiffContent({ diff }: { diff: string }) {
  return <pre className="change-review__diff">{diff.split('\n').slice(2).filter((line) => !line.startsWith('@@ ')).map((line, index) => {
    const tone = line.startsWith('+') ? 'is-added' : line.startsWith('-') ? 'is-deleted' : ''
    return <span key={index} className={tone}>{line || ' '}</span>
  })}</pre>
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
                <span>{filename(file.path)}</span><small>{STATUS[file.status]}</small><Counts file={file} />
              </button>)}
            </nav>
            {selectedFile && <div className="change-review__diff-panel">
              <button
                type="button"
                className="change-review__path"
                disabled={!canOpenFile}
                title={canOpenFile ? `在工作区打开 ${selectedFile.path}` : '当前文件无法在工作区打开'}
                onClick={() => {
                  useWorkspaceStore.getState().open(selectedFile.path)
                  setOpen(false)
                }}
              >
                <span>{selectedFile.path}</span>
                {canOpenFile && <PanelRightOpen size={15} aria-hidden="true" />}
              </button>
              {selectedFile.added_chars != null && <p className="change-review__note">字符变更：新增 {selectedFile.added_chars}、删除 {selectedFile.deleted_chars}（空格和换行各按一个字符计算）</p>}
              {selectedFile.note && <p className="change-review__warning">{selectedFile.note}</p>}
              {selectedFile.diff ? <DiffContent diff={selectedFile.diff} /> : <p className="change-review__empty">{selectedFile.note || '没有可展示的逐行差异'}</p>}
            </div>}
          </div>}
      </section>
    </div>}
  </>
}

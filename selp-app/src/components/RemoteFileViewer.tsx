import { useEffect, useState } from 'react'
import { createPortal } from 'react-dom'
import { listDirectory, openDesktopFile, type RemoteFile } from '../api'
import { Sheet } from './Sheet'

type Directory = Awaited<ReturnType<typeof listDirectory>>

/** Mounted only on explicit clicks; stale responses never replace a newer selection. */
export function RemoteFileViewer({ path, onClose }: { path: string; onClose: () => void }) {
  const [target, setTarget] = useState(path)
  const [history, setHistory] = useState<string[]>([])
  const [file, setFile] = useState<RemoteFile | null>(null)
  const [directory, setDirectory] = useState<Directory | null>(null)
  const [text, setText] = useState('')
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  const [mediaError, setMediaError] = useState('')
  useEffect(() => {
    const abort = new AbortController()
    let active = true
    setLoading(true); setFile(null); setDirectory(null); setText(''); setError(''); setMediaError('')
    void (async () => {
      try {
        const result = await openDesktopFile(target)
        if (!active) return
        setFile(result)
        if (result.kind === 'directory') {
          const listing = await listDirectory(result.path, true)
          if (active) setDirectory(listing)
        } else if (result.kind === 'text' && result.url) {
          if ((result.size || 0) > 2 * 1024 * 1024) {
            setMediaError('文本超过 2 MB，请下载查看')
          } else {
            const response = await fetch(result.url, { signal: abort.signal, cache: 'no-store' })
            if (!response.ok) {
              const failure = await response.json().catch(() => null)
              throw new Error(failure?.detail || '文件读取失败，请重新打开')
            }
            const content = await response.text()
            if (active) setText(content)
          }
        }
      } catch (reason) {
        if (active) setError(reason instanceof Error ? reason.message : '文件读取失败')
      } finally { if (active) setLoading(false) }
    })()
    return () => { active = false; abort.abort() }
  }, [target])

  const navigate = (next: string) => { setHistory(previous => [...previous, target]); setTarget(next) }
  const back = () => {
    const previous = history[history.length - 1]
    if (previous) { setHistory(history.slice(0, -1)); setTarget(previous) }
  }
  const failed = () => setMediaError('暂时无法预览，文件可能已清理、访问已过期，或浏览器不支持此格式。可重新打开或下载查看。')
  return createPortal(<Sheet open title={file?.name || '查看电脑文件'}
    description={<span className="remote-file__path">{file?.path || target}</span>} onClose={onClose}
    footer={<>
      {history.length > 0 && <button className="btn-ghost sheet__btn" onClick={back}>返回</button>}
      {file?.url && <a className="btn-primary sheet__btn remote-file__download" href={`${file.url}?download=1`}
        target="_blank" rel="noopener noreferrer" referrerPolicy="no-referrer">下载文件</a>}
    </>}>
    {loading && <p className="sheet__message">加载中…</p>}
    {error && <p className="form-error">{error}</p>}
    {!loading && !error && <>
      {directory && <div className="dir-picker">
        {directory.parent && <button className="dir-picker__item" onClick={() => navigate(directory.parent!)}>↑ 上级目录</button>}
        {directory.entries.map(entry => <button key={entry.path} className="dir-picker__item" onClick={() => navigate(entry.path)}>
          <span>{entry.type === 'directory' ? '目录' : '文件'}</span><span className="dir-picker__name">{entry.name}</span>
        </button>)}
        {directory.entries.length === 0 && <p className="sheet__message">此目录为空</p>}
      </div>}
      {mediaError && <p className="sheet__message">{mediaError}</p>}
      {!mediaError && file?.url && <>
        {file.kind === 'image' && <img className="remote-file__image" src={file.url} alt={file.name} onError={failed} referrerPolicy="no-referrer" />}
        {file.kind === 'video' && <video className="remote-file__media" src={file.url} controls playsInline preload="none" onError={failed} />}
        {file.kind === 'audio' && <audio className="remote-file__media" src={file.url} controls preload="none" onError={failed} />}
        {file.kind === 'pdf' && <iframe className="remote-file__pdf" src={file.url} title={file.name} referrerPolicy="no-referrer" onError={failed} />}
        {file.kind === 'html' && <iframe className="remote-file__pdf" src={file.url} title={file.name}
          sandbox="allow-scripts" referrerPolicy="no-referrer" onError={failed} />}
        {file.kind === 'text' && <pre className="remote-file__text">{text}</pre>}
        {file.kind === 'unsupported' && <p className="sheet__message">此格式暂不支持在线预览，请下载查看。</p>}
      </>}
    </>}
  </Sheet>, document.body)
}

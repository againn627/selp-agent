import { useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { listDirectory, openDesktopFile, type RemoteFile } from '../api'
import { Sheet } from './Sheet'
import { prepareDesktopDownload, startBrowserDownload } from '../downloads'
import { MAX_LOCAL_VIDEO_BYTES, readVideoCache, saveVideoCache } from '../videoCache'

type Directory = Awaited<ReturnType<typeof listDirectory>>

function downloadLink(url: string): string {
  const link = new URL(url)
  link.searchParams.set('download', '1')
  return link.href
}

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
  const [downloading, setDownloading] = useState(false)
  const [downloadUrl, setDownloadUrl] = useState('')
  const [downloadError, setDownloadError] = useState('')
  const [copied, setCopied] = useState(false)
  const linkInput = useRef<HTMLInputElement>(null)
  const downloadRequest = useRef<AbortController | null>(null)
  const [localVideo, setLocalVideo] = useState<{ blob: Blob; url: string } | null>(null)
  useEffect(() => {
    const abort = new AbortController()
    let active = true
    let localUrl = ''
    setLoading(true); setFile(null); setDirectory(null); setText(''); setError(''); setMediaError('')
    setDownloading(false); setDownloadUrl(''); setDownloadError(''); setCopied(false)
    setLocalVideo(null)
    void (async () => {
      try {
        const result = await openDesktopFile(target, abort.signal)
        if (!active) return
        setFile(result)
        if (result.kind === 'directory') {
          const listing = await listDirectory(result.path, true)
          if (active) setDirectory(listing)
        } else if (result.kind === 'video' && result.url && result.size != null && result.size <= MAX_LOCAL_VIDEO_BYTES) {
          let blob = await readVideoCache(result)
          if (!active) return
          const cached = !!blob
          if (!blob) {
            const response = await fetch(result.url, { signal: abort.signal, cache: 'no-store' })
            if (!response.ok) throw new Error('视频读取失败，请重新打开')
            // Recheck the actual response: the file may have grown since stat.
            const length = Number(response.headers.get('content-length'))
            if (!length || length > MAX_LOCAL_VIDEO_BYTES) {
              await response.body?.cancel()
              return
            }
            blob = await response.blob()
          }
          if (!active) return
          localUrl = URL.createObjectURL(blob)
          setLocalVideo({ blob, url: localUrl })
          if (!cached) void saveVideoCache(result, blob)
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
    return () => {
      active = false; abort.abort()
      downloadRequest.current?.abort(); downloadRequest.current = null
      if (localUrl) URL.revokeObjectURL(localUrl)
    }
  }, [target])

  const navigate = (next: string) => { setHistory(previous => [...previous, target]); setTarget(next) }
  const back = () => {
    const previous = history[history.length - 1]
    if (previous) { setHistory(history.slice(0, -1)); setTarget(previous) }
  }
  const failed = () => setMediaError('暂时无法预览，文件可能已清理、访问已过期，或浏览器不支持此格式。可重新打开或下载查看。')
  const download = async () => {
    if (!file || downloading) return
    if (localVideo) {
      const request = new AbortController()
      downloadRequest.current?.abort(); downloadRequest.current = request
      const savedFile = new File([localVideo.blob], file.name, { type: localVideo.blob.type || 'video/mp4' })
      setDownloadError(''); setDownloading(true)
      try {
        if (navigator.canShare?.({ files: [savedFile] })) {
          try {
            await navigator.share({ files: [savedFile], title: file.name })
            return
          } catch (reason) {
            if (reason instanceof Error && reason.name === 'AbortError') return
            // Embedded browsers may advertise sharing but reject it; try download.
          }
        }
        if (request.signal.aborted) return
        startBrowserDownload(localVideo.url, file.name)
        const fallback = new URL(file.url!)
        fallback.searchParams.set('download', '1')
        setDownloadUrl(fallback.href)
      } finally {
        if (downloadRequest.current === request) setDownloading(false)
      }
      return
    }
    const request = new AbortController()
    downloadRequest.current?.abort()
    downloadRequest.current = request
    const timer = window.setTimeout(() => request.abort(), 15000)
    setDownloading(true); setDownloadError(''); setDownloadUrl(''); setCopied(false)
    try {
      const result = await prepareDesktopDownload(file.path, request.signal)
      if (request.signal.aborted) return
      startBrowserDownload(result.url, result.name)
      setDownloadUrl(result.url)
    } catch (reason) {
      if (downloadRequest.current === request) {
        setDownloadError(request.signal.aborted ? '下载准备超时，请检查电脑连接后重试' : reason instanceof Error ? reason.message : '下载失败，请重试')
      }
    } finally {
      window.clearTimeout(timer)
      if (downloadRequest.current === request) setDownloading(false)
    }
  }
  const linkUrl = file?.url ? downloadLink(downloadUrl || file.url) : ''
  const copyDownloadLink = async () => {
    if (!linkUrl) return
    try { await navigator.clipboard.writeText(linkUrl); setCopied(true) }
    catch {
      // WeChat may deny the async Clipboard API. Reuse the visible field for
      // legacy copying, or leave it selected for the native long-press menu.
      linkInput.current?.focus()
      linkInput.current?.select()
      try { setCopied(document.execCommand('copy')) } catch { setCopied(false) }
    }
  }
  return createPortal(<Sheet open title={file?.name || '查看电脑文件'}
    description={<span className="remote-file__path">{file?.path || target}</span>} onClose={onClose}
    footer={<>
      {history.length > 0 && <button className="btn-ghost sheet__btn" onClick={back}>返回</button>}
      {file?.url && <>
        <button className="btn-primary sheet__btn" disabled={downloading || loading} onClick={() => void download()}>
          {downloading ? '准备下载…' : localVideo ? '保存视频到手机' : '下载文件'}</button>
      </>}
    </>}>
    {loading && <p className="sheet__message">加载中…</p>}
    {error && <p className="form-error">{error}</p>}
    {downloadError && <p className="form-error" role="alert">{downloadError}</p>}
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
        {file.kind === 'video' && <video className="remote-file__media" src={localVideo?.url || file.url} controls playsInline preload="none" onError={failed} />}
        {file.kind === 'audio' && <audio className="remote-file__media" src={file.url} controls preload="none" onError={failed} />}
        {file.kind === 'pdf' && <iframe className="remote-file__pdf" src={file.url} title={file.name} referrerPolicy="no-referrer" onError={failed} />}
        {file.kind === 'html' && <iframe className="remote-file__pdf" src={file.url} title={file.name}
          sandbox="allow-scripts" referrerPolicy="no-referrer" onError={failed} />}
        {file.kind === 'text' && <pre className="remote-file__text">{text}</pre>}
        {file.kind === 'unsupported' && <p className="sheet__message">此格式暂不支持在线预览，请下载查看。</p>}
      </>}
    </>}
    {linkUrl && <div className="remote-file__link-row">
      <input ref={linkInput} className="remote-file__link" aria-label="下载链接，长按复制" readOnly
        value={linkUrl} onFocus={event => event.currentTarget.select()} spellCheck={false} />
      <button type="button" className="remote-file__copy" onClick={() => void copyDownloadLink()}>
        {copied ? '已复制' : '复制链接'}
      </button>
    </div>}
  </Sheet>, document.body)
}

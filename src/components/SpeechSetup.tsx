import { useCallback, useEffect, useRef, useState } from 'react'
import { Download, LoaderCircle, Play, Square, Trash2 } from 'lucide-react'
import * as api from '@/services/api'
import type { SpeechStatus } from '@/services/api'
import { useUIStore } from '@/stores/uiStore'

const PHASE_LABELS: Record<string, string> = {
  runtime: '下载 Python 运行时（约 22MB）',
  deps: '安装语音依赖（sherpa-onnx 等）',
  models: '下载识别与播报模型（约 1.05GB）',
  done: '完成',
}

/** 语音服务安装 + 进程管理块：一键下载运行时/依赖/模型，可单独启停。 */
export default function SpeechSetup() {
  const [status, setStatus] = useState<SpeechStatus | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const aliveRef = useRef(true)
  const pendingAutoStartRef = useRef(false)
  const showNotice = useUIStore((state) => state.showNotice)

  const refresh = useCallback(async () => {
    try {
      const next = await api.getSpeechStatus()
      if (aliveRef.current) {
        setStatus(next)
        setError(next.error || '')
        // 仅当本次会话里点过安装、且安装刚变为 ready 时自动启动一次
        if (pendingAutoStartRef.current && next.status === 'ready' && !next.service?.running) {
          pendingAutoStartRef.current = false
          void api.startSpeech()
            .then(() => { if (aliveRef.current) void refresh() })
            .catch(() => { /* 自动启动失败不打扰，用户可手动点启动 */ })
        }
      }
      return next
    } catch (reason) {
      if (aliveRef.current) setError(reason instanceof Error ? reason.message : '无法读取语音服务状态')
      return null
    }
  }, [])

  useEffect(() => {
    aliveRef.current = true
    void refresh()
    const timer = setInterval(() => { void refresh() }, 2000)
    return () => { aliveRef.current = false; clearInterval(timer) }
  }, [refresh])

  const runAction = async (label: string, fn: () => Promise<unknown>, okMsg?: string, autoStart = false) => {
    setBusy(true)
    setError('')
    if (autoStart) pendingAutoStartRef.current = true
    try {
      await fn()
      if (okMsg) showNotice(okMsg)
      await refresh()
    } catch (reason) {
      if (autoStart) pendingAutoStartRef.current = false
      const msg = reason instanceof Error ? reason.message : `${label}失败`
      setError(msg)
      showNotice(msg, 'error')
    } finally {
      setBusy(false)
    }
  }

  const st = status?.status ?? 'not_installed'
  const installing = st === 'installing'
  const ready = st === 'ready'
  // 只有安装完成（ready）后端口可达才算真正运行中。
  // 安装中若探测到 8765 可用，那是残留的旧语音进程，不代表本次安装已就绪。
  const running = ready && (status?.service?.running ?? false)

  return (
    <div className="speech-setup">
      <div className="speech-setup__head">
        <div className="speech-setup__state">
          <span className={`speech-setup__dot ${
            running ? 'speech-setup__dot--ready'
              : st === 'installing' ? 'speech-setup__dot--installing'
                : st === 'error' ? 'speech-setup__dot--error'
                  : ready ? 'speech-setup__dot--idle' : ''
          }`} />
          <span>
            <strong>本地语音引擎{running ? ' · 运行中' : ''}</strong>
            <small>
              {installing
                ? (PHASE_LABELS[status?.phase ?? ''] || '正在安装…')
                : !ready
                  ? (st === 'error' ? '安装失败，可重试' : '尚未安装，安装后即可使用语音输入与播报')
                  : running
                    ? '服务已就绪，语音输入与播报可用'
                    : '已安装，点「启动」开启语音服务'}
            </small>
          </span>
        </div>
        <div className="speech-setup__actions">
          {installing ? (
            <button className="btn btn--secondary" disabled><LoaderCircle size={14} className="speech-setup__spin" /> 安装中…</button>
          ) : !ready ? (
            <button className="btn btn--primary" disabled={busy} onClick={() => void runAction('安装', () => api.installSpeech(false), '正在安装语音服务，首次约需几分钟', true)}>
              <Download size={14} /> 安装语音
            </button>
          ) : (
            <>
              {!running && (
                <button className="btn btn--primary" disabled={busy} onClick={() => void runAction('启动', () => api.startSpeech(), '语音服务已启动')}>
                  <Play size={14} /> 启动
                </button>
              )}
              <button className="btn btn--secondary" disabled={busy} onClick={() => void runAction('重装', () => api.installSpeech(true), '正在重新安装语音服务…', true)} title="重新下载模型与依赖">
                重新安装
              </button>
              <button className="btn btn--secondary" disabled={busy || running} onClick={() => void runAction('卸载', () => api.uninstallSpeechModels(), '语音模型已卸载（运行时已保留）')}>
                <Trash2 size={14} /> 卸载模型
              </button>
              {running && (
                <button className="btn btn--danger" disabled={busy} onClick={() => void runAction('停止', () => api.stopSpeech(), '语音服务已停止')}>
                  <Square size={13} fill="currentColor" /> 停止
                </button>
              )}
            </>
          )}
        </div>
      </div>

      {installing && (
        <div className="speech-setup__progress">
          <div className="speech-setup__progress-row">
            <div className="speech-setup__bar">
              <span style={{ width: `${status?.progress ?? 0}%` }} />
            </div>
            <span className="speech-setup__percent">{status?.progress ?? 0}%</span>
          </div>
          <small>首次安装约需下载 1.1GB，可离开本页，完成后自动更新。</small>
        </div>
      )}

      {(error || st === 'error') && (
        <div className="speech-setup__error">
          {error || status?.error}
          {status?.log_file ? <small>安装日志：{status.log_file}</small> : null}
          {status?.service?.log_file ? <small>服务日志：{status.service.log_file}</small> : null}
        </div>
      )}
    </div>
  )
}

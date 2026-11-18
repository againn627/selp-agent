import { useEffect, useRef, useState } from 'react'
import { AlertTriangle, CheckCircle2, CircleHelp, Copy, Eye, EyeOff, LoaderCircle, RefreshCw, Trash2 } from 'lucide-react'
import * as api from '@/services/api'
import type { RemoteStatus } from '@/services/api'
import { useUIStore } from '@/stores/uiStore'
import '@/styles/interactions.css'
import '@/styles/remoteSettings.css'

const HELP_TEXT = '手机需安装 Tailscale 并登录同一网络才能访问上方地址；这是 Tailscale 私有网络，出门在外只要有网也能用，比直接暴露公网更安全。在手机浏览器打开后选「添加到主屏幕」，即可像 App 一样使用。开启或关闭远程访问会在重启应用后生效。访问码等同于本机操作权限，请勿外泄。'

/** 远程访问设置：管理访问码、启用开关、令牌有效期，并检测监听是否生效。 */
export default function RemoteSettings() {
  const [status, setStatus] = useState<RemoteStatus | null>(null)
  const [code, setCode] = useState('')
  const [showCode, setShowCode] = useState(false)
  const [ttlDraft, setTtlDraft] = useState('24')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const mounted = useRef(false)

  const load = async () => {
    try {
      const next = await api.getRemoteStatus()
      if (!mounted.current) return
      setStatus(next)
      setTtlDraft(String(next.token_ttl_hours))
      setError('')
    } catch (reason) {
      if (mounted.current) setError(reason instanceof Error ? reason.message : String(reason))
    }
  }
  useEffect(() => { mounted.current = true; void load(); return () => { mounted.current = false } }, [])

  const flash = (message: string) => {
    setNotice(message)
    window.setTimeout(() => { if (mounted.current) setNotice('') }, 2500)
  }
  const run = async (task: () => Promise<unknown>, done?: (result: any) => void) => {
    if (busy) return
    setBusy(true); setError('')
    try {
      const result = await task()
      if (mounted.current) { await load(); done?.(result) }
    } catch (reason) {
      if (mounted.current) setError(reason instanceof Error ? reason.message : String(reason))
    } finally {
      if (mounted.current) setBusy(false)
    }
  }

  const generate = () => run(
    () => api.generateRemoteCode(),
    (result) => { setCode(result.code || ''); setShowCode(true); flash('新访问码已生成，请妥善保存') },
  )
  const revoke = () => useUIStore.getState().showConfirm({
    message: '清空访问码？所有已登录的手机设备会立即下线。',
    danger: true,
    onConfirm: () => { void run(() => api.clearRemoteCode(), () => { setCode(''); setShowCode(false); flash('访问码已清空') }) },
  })
  const toggle = (enabled: boolean) => run(() => api.setRemoteEnabled(enabled))
  const saveTtl = () => {
    const hours = Number(ttlDraft)
    if (!Number.isInteger(hours) || hours < 1 || hours > 720) { setError('令牌有效期需为 1–720 的整数小时'); return }
    void run(() => api.setRemoteTtl(hours), () => flash('令牌有效期已保存'))
  }
  const copy = async (value: string, label: string) => {
    try { await navigator.clipboard.writeText(value); flash(`${label}已复制`) }
    catch { setError('复制失败，请手动选择复制') }
  }

  /** 紧凑状态：图标 + 文案，跟在「启用远程访问」标题后。 */
  const statusBadge = () => {
    if (!status?.enabled) return null
    if (status.needs_restart) {
      return <span className="remote-settings__badge remote-settings__badge--warn" title="需完全退出并重新打开 Selp Agent，后端才会监听远程地址；当前手机还连不上。"><AlertTriangle size={13} />重启后生效</span>
    }
    return <span className="remote-settings__badge remote-settings__badge--ok"><CheckCircle2 size={13} />当前已生效</span>
  }

  return (
    <section className="settings-section remote-settings">
      <div className="settings-section__header">
        <div>
          <h3 className="remote-settings__title">
            远程访问
            <span className="remote-settings__help" tabIndex={0} aria-label="远程访问说明">
              <CircleHelp size={15} />
              <span className="remote-settings__help-pop" role="tooltip">{HELP_TEXT}</span>
            </span>
          </h3>
          <p>用手机 App 或浏览器远程下发任务、查看进度。</p>
        </div>
      </div>

      {error && <p className="form-dialog__error" role="alert">{error}</p>}
      {notice && <p className="remote-settings__notice" role="status">{notice}</p>}

      {!status ? (
        <p className="settings-list__empty">加载中…</p>
      ) : (
        <>
          <div className="remote-settings__row">
            <div className="remote-settings__info">
              <strong className="remote-settings__row-title">启用远程访问 {statusBadge()}</strong>
              <span>开启后手机可在同一 Tailscale 网络内访问</span>
            </div>
            <button
              type="button"
              className={`btn ${status.enabled ? 'btn--primary' : 'btn--secondary'}`}
              disabled={busy || !status.has_access_code}
              onClick={() => toggle(!status.enabled)}
            >{status.enabled ? '已启用' : '未启用'}</button>
          </div>

          <div className="remote-settings__row remote-settings__row--stack">
            <div className="remote-settings__info">
              <strong>访问码</strong>
              <span>在手机端输入此码配对；更换后所有设备立即下线</span>
            </div>
            {status.has_access_code ? (
              <div className="remote-settings__code">
                <code>{code ? (showCode ? code : '••••••••••••') : '••••••••••••'}</code>
                {code && (
                  <>
                    <button type="button" className="btn btn--ghost" disabled={busy} onClick={() => setShowCode(v => !v)}>
                      {showCode ? <EyeOff size={14} /> : <Eye size={14} />}{showCode ? '隐藏' : '显示'}
                    </button>
                    <button type="button" className="btn btn--ghost" disabled={busy} onClick={() => void copy(code, '访问码')}>
                      <Copy size={14} />复制
                    </button>
                  </>
                )}
              </div>
            ) : (
              <p className="remote-settings__hint">尚未设置访问码，点击下方按钮生成一个。</p>
            )}
            <div className="remote-settings__actions">
              <button type="button" className="btn btn--primary" disabled={busy} onClick={generate}>
                {busy ? <LoaderCircle className="form-dialog__spinner" size={14} /> : <RefreshCw size={14} />}
                {status.has_access_code ? '更换访问码' : '生成访问码'}
              </button>
              {status.has_access_code && (
                <button type="button" className="btn btn--ghost" disabled={busy} onClick={revoke}>
                  <Trash2 size={14} />清空
                </button>
              )}
            </div>
          </div>

          <div className="remote-settings__row remote-settings__row--stack">
            <div className="remote-settings__info">
              <strong>访问地址</strong>
              <span>手机连接同一 Tailscale 网络后，用浏览器打开此地址，输入访问码即可</span>
            </div>
            <div className="remote-settings__address">
              <input
                readOnly
                value={status.access_address}
                onFocus={(e) => e.target.select()}
                aria-label="远程访问地址"
              />
              <button type="button" className="btn btn--secondary" onClick={() => void copy(status.access_address, '访问地址')}>
                <Copy size={14} />复制
              </button>
            </div>
            {!status.tailscale_detected && (
              <p className="remote-settings__hint">未检测到本机 Tailscale 地址，上方为占位示例。请确认 Tailscale 已安装并登录，再重新打开本页。</p>
            )}
          </div>

          <div className="remote-settings__row">
            <div className="remote-settings__info">
              <strong>令牌有效期</strong>
              <span>手机登录后可保持的天数，到期需重新输入访问码</span>
            </div>
            <div className="remote-settings__ttl">
              <input
                type="number" min={1} max={720} value={ttlDraft}
                onChange={(e) => setTtlDraft(e.target.value)}
              />
              <span>小时</span>
              <button type="button" className="btn btn--secondary" disabled={busy} onClick={saveTtl}>保存</button>
            </div>
          </div>
        </>
      )}
    </section>
  )
}

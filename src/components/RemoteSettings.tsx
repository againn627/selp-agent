import { useEffect, useRef, useState } from 'react'
import QRCode from 'qrcode'
import { AlertTriangle, CheckCircle2, CircleHelp, Copy, ExternalLink, LoaderCircle, RefreshCw, Trash2 } from 'lucide-react'
import * as api from '@/services/api'
import type { RemoteStatus, ServeApplyResult } from '@/services/api'
import { useUIStore } from '@/stores/uiStore'
import '@/styles/interactions.css'
import '@/styles/remoteSettings.css'

const HELP_TEXT = '① 电脑和手机都安装 Tailscale 并登录同一账号；② 打开下方「启用远程访问」，应用会自动配置 HTTPS，首次需在网页授权一次 Serve 功能（按页面提示操作）；③ 用手机扫描二维码完成登录，再在浏览器菜单选「添加到主屏幕」，即可像 App 一样使用。HTTPS 是手机系统通知和录音的前提。二维码等同于本机操作权限，请勿外泄。'

/** 远程访问设置：管理访问码、启用开关、令牌有效期，并展示 HTTPS（Tailscale Serve）配置状态。 */
export default function RemoteSettings() {
  const [status, setStatus] = useState<RemoteStatus | null>(null)
  const [code, setCode] = useState('')
  const [ttlDraft, setTtlDraft] = useState('24')
  const [qrDataUrl, setQrDataUrl] = useState('')
  const [qrNonce, setQrNonce] = useState(0)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [applyResult, setApplyResult] = useState<ServeApplyResult | null>(null)
  const showNotice = useUIStore((state) => state.showNotice)
  const mounted = useRef(false)

  const load = async () => {
    try {
      const next = await api.getRemoteStatus()
      if (!mounted.current) return
      setStatus(next)
      setTtlDraft(String(next.token_ttl_hours))
      setError('')
      void loadPairing()
    } catch (reason) {
      if (mounted.current) setError(reason instanceof Error ? reason.message : String(reason))
    }
  }
  useEffect(() => { mounted.current = true; void load(); return () => { mounted.current = false } }, [])

  /** 配对二维码：扫码即在本机 HTTPS 地址上用访问码自动登录。访问码、HTTPS 或手动刷新时重算。 */
  useEffect(() => {
    let alive = true
    if (!status?.https_enabled || !code) { setQrDataUrl(''); return }
    const url = `${status.access_address}/?access_code=${encodeURIComponent(code)}`
    void QRCode.toDataURL(url, { width: 220, margin: 2, errorCorrectionLevel: 'M' })
      .then((data) => { if (alive) setQrDataUrl(data) })
      .catch(() => { if (alive) setQrDataUrl('') })
    return () => { alive = false }
  }, [status?.https_enabled, status?.access_address, code, qrNonce])

  /** 从本机接口读取当前访问码，用于生成二维码（刷新页面后也能显示）。 */
  const loadPairing = async () => {
    try {
      const pairing = await api.getRemotePairing()
      if (!mounted.current) return
      setCode(pairing.code)
    } catch { /* 二维码拿不到不影响其它设置 */ }
  }

  const run = async (task: () => Promise<any>, done?: (result: any) => void) => {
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
    (result) => { setCode(result.code || ''); showNotice('新访问码已生成，手机需重新扫码') },
  )
  const revoke = () => useUIStore.getState().showConfirm({
    message: '清空访问码？所有已登录的手机设备会立即下线。',
    danger: true,
    onConfirm: () => { void run(() => api.clearRemoteCode(), () => { setCode(''); showNotice('访问码已清空') }) },
  })
  /** 开关远程访问：后端自动配置/撤销 Serve，立即生效。 */
  const toggle = (enabled: boolean) => run(
    () => api.setRemoteEnabled(enabled),
    (result) => {
      setApplyResult(result.apply_result ?? null)
      if (result.apply_result?.ok && enabled) showNotice('HTTPS 已自动开启，手机地址已更新')
    },
  )
  /** 重试配置 HTTPS（不改启用开关）；未启用时仅刷新状态。 */
  const retry = () => {
    if (!status?.enabled) { void run(() => Promise.resolve()); return }
    void run(
      () => api.applyRemoteServe(true),
      (result) => {
        setApplyResult(result.apply_result ?? null)
        if (result.apply_result?.ok) showNotice('HTTPS 已自动开启，手机地址已更新')
      },
    )
  }
  /** 用系统浏览器打开一次性授权页，避免落在内置浏览器里。 */
  const openAuthorize = () => {
    const url = applyResult?.authorize_url || status?.authorize_url
    if (!url) return
    void Promise.resolve(window.electronAPI?.openExternal(url))
      .then(() => showNotice('已用浏览器打开授权页面，开启后回到这里点「重试」'))
      .catch(() => setError('打开浏览器失败，请手动复制下方授权链接访问'))
  }
  const saveTtl = () => {
    const hours = Number(ttlDraft)
    if (!Number.isInteger(hours) || hours < 0 || hours > 720) { setError('令牌有效期需为 0–720 的整数小时（0 表示永不过期）'); return }
    void run(() => api.setRemoteTtl(hours), () => showNotice('令牌有效期已保存'))
  }

  const copyPairUrl = () => {
    if (!status) return
    void copy(`${status.access_address}/?access_code=${code}`, '配对链接')
  }
  /** 刷新二维码：重读当前访问码并强制重绘（换码、重启服务后用）。 */
  const refreshQr = async () => {
    await loadPairing()
    setQrNonce((n) => n + 1)
    showNotice('二维码已刷新')
  }
  const copy = async (value: string, label: string) => {
    try { await navigator.clipboard.writeText(value); showNotice(`${label}已复制`) }
    catch { setError('复制失败，请手动选择复制') }
  }

  /** 开关旁紧凑状态：看 HTTPS 是否已配好，而不是监听地址。 */
  const statusBadge = () => {
    if (!status?.enabled) return null
    if (status.https_enabled) return <span className="remote-settings__badge remote-settings__badge--ok"><CheckCircle2 size={13} />当前已生效</span>
    if (status.serve_pending || applyResult?.needs_authorization || (applyResult && !applyResult.ok)) {
      return <span className="remote-settings__badge remote-settings__badge--warn"><AlertTriangle size={13} />HTTPS 待配置</span>
    }
    return <span className="remote-settings__badge remote-settings__badge--ok"><CheckCircle2 size={13} />当前已生效</span>
  }

  /** HTTPS 状态徽章：检测 Tailscale Serve 是否已把当前端口代理成 HTTPS。 */
  const httpsBadge = () => {
    if (!status) return null
    if (status.https_enabled) {
      const exposed = status.https_exposed_port ?? 443
      return <span className="remote-settings__badge remote-settings__badge--ok" title={`对外 HTTPS 端口 ${exposed}`}><CheckCircle2 size={13} />HTTPS {exposed} 已生效</span>
    }
    if (!status.tailscale_running) {
      return <span className="remote-settings__badge remote-settings__badge--warn"><AlertTriangle size={13} />Tailscale 未运行</span>
    }
    return <span className="remote-settings__badge remote-settings__badge--warn"><AlertTriangle size={13} />待开启 HTTPS</span>
  }

  /** 访问地址下方的 HTTPS 引导区：授权 / 失败重试 / 正常提示。 */
  const httpsGuide = () => {
    if (!status) return null
    if (status.https_enabled) {
      if (!status.has_access_code) {
        return <p className="remote-settings__hint">HTTPS 已就绪。请先在下方生成一个访问码，再用手机扫码配对。</p>
      }
      return null
    }
    if (!status.tailscale_running) {
      return (
        <>
          <p className="remote-settings__hint">未检测到 Tailscale 连接。请先在电脑上安装 Tailscale 并登录，确认系统托盘已连接，再点「重新检测」。</p>
          <div className="remote-settings__address">
            <button type="button" className="btn btn--secondary" disabled={busy} onClick={retry}><RefreshCw size={14} />重新检测</button>
          </div>
        </>
      )
    }
    if (applyResult?.needs_authorization) {
      return (
        <>
          <p className="remote-settings__hint"><AlertTriangle size={14} /> Tailscale Serve 需要在网页授权一次（整个网络只需一次）。点击下方按钮用系统浏览器打开授权页，开启后回来点「我授权好了，重试」。</p>
          <div className="remote-settings__address">
            <button type="button" className="btn btn--primary" disabled={busy} onClick={openAuthorize}><ExternalLink size={14} />用浏览器打开授权页</button>
            <button type="button" className="btn btn--secondary" disabled={busy} onClick={retry}><RefreshCw size={14} />我授权好了，重试</button>
          </div>
          <p className="remote-settings__hint">若浏览器没自动打开，请手动复制此链接访问：<code>{applyResult.authorize_url || status.authorize_url}</code></p>
        </>
      )
    }
    if (applyResult && !applyResult.ok) {
      return (
        <>
          <p className="remote-settings__hint"><AlertTriangle size={14} /> HTTPS 配置失败：{applyResult.error}</p>
          <div className="remote-settings__address">
            <button type="button" className="btn btn--secondary" disabled={busy} onClick={retry}><RefreshCw size={14} />重试</button>
          </div>
        </>
      )
    }
    return (
      <>
        <p className="remote-settings__hint">开启「启用远程访问」后会自动配置 HTTPS，立即生效、无需重启。系统通知和手机录音需要 HTTPS。</p>
        <div className="remote-settings__address">
          <button type="button" className="btn btn--secondary" disabled={busy} onClick={retry}><RefreshCw size={14} />重新检测 / 配置</button>
        </div>
      </>
    )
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

      {!status ? (
        <p className="settings-list__empty">加载中…</p>
      ) : (
        <>
          <div className="remote-settings__row">
            <div className="remote-settings__info">
              <strong className="remote-settings__row-title">启用远程访问 {statusBadge()}</strong>
              <span>开启后自动配置 HTTPS，手机可在同一 Tailscale 网络内访问</span>
            </div>
            <button
              type="button"
              className={`btn ${status.enabled ? 'btn--primary' : 'btn--secondary'}`}
              disabled={busy || !status.has_access_code}
              onClick={() => toggle(!status.enabled)}
            >{busy ? <LoaderCircle className="form-dialog__spinner" size={14} /> : null}{status.enabled ? '已启用' : '未启用'}</button>
          </div>

          {/* 扫码配对主区：HTTPS 就绪且有访问码时展示二维码；否则展示检测/引导信息。 */}
          <div className="remote-settings__row remote-settings__row--stack">
            <div className="remote-settings__info">
              <strong className="remote-settings__row-title">手机连接 {httpsBadge()}</strong>
              <span>手机连接同一 Tailscale 网络，扫码即可登录并自动保持连接</span>
            </div>
            {status.https_enabled && status.has_access_code ? (
              <div className="remote-settings__pair">
                <div className="remote-settings__pair-qr">
                  {qrDataUrl
                    ? <img src={qrDataUrl} alt="扫码配对二维码" />
                    : <span className="remote-settings__pair-loading">二维码生成中…</span>}
                </div>
                <div className="remote-settings__pair-info">
                  <p>用手机相机或浏览器扫码完成登录，再在浏览器菜单选「添加到主屏幕」，即可像 App 一样使用。扫码后无需再输入访问码。</p>
                  <div className="remote-settings__actions">
                    <button type="button" className="btn btn--secondary" disabled={busy} onClick={() => void refreshQr()}><RefreshCw size={14} />刷新二维码</button>
                    <button type="button" className="btn btn--ghost" disabled={!code} onClick={copyPairUrl}><Copy size={14} />复制配对链接</button>
                  </div>
                </div>
              </div>
            ) : httpsGuide()}
          </div>

          <div className="remote-settings__row">
            <div className="remote-settings__info">
              <strong>令牌有效期</strong>
              <span>手机登录后可保持的时长；设为 0 则永不过期，换访问码仍会让所有设备下线</span>
            </div>
            <div className="remote-settings__ttl">
              <input
                type="number" min={0} max={720} value={ttlDraft}
                onChange={(e) => setTtlDraft(e.target.value)}
              />
              <span>小时</span>
              <button type="button" className="btn btn--secondary" disabled={busy} onClick={saveTtl}>保存</button>
            </div>
          </div>

          <div className="remote-settings__row remote-settings__row--foot">
            <div className="remote-settings__info">
              <strong>访问码</strong>
              <span>{status.has_access_code ? '已设置。更换或清空后，所有手机需重新扫码。' : '尚未设置，生成后即可扫码配对。'}</span>
            </div>
            <div className="remote-settings__actions">
              <button type="button" className="btn btn--ghost" disabled={busy} onClick={generate}>
                <RefreshCw size={14} />{status.has_access_code ? '更换' : '生成'}
              </button>
              {status.has_access_code && (
                <button type="button" className="btn btn--ghost" disabled={busy} onClick={revoke}>
                  <Trash2 size={14} />清空
                </button>
              )}
            </div>
          </div>
        </>
      )}
    </section>
  )
}

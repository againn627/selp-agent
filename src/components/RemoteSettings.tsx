import { useEffect, useRef, useState } from 'react'
import QRCode from 'qrcode'
import { AlertTriangle, CheckCircle2, CircleHelp, Copy, LoaderCircle, RefreshCw, Wifi } from 'lucide-react'
import * as api from '@/services/api'
import type { RemoteStatus } from '@/services/api'
import { useUIStore } from '@/stores/uiStore'
import '@/styles/interactions.css'
import '@/styles/remoteSettings.css'

const HELP_TEXT = [
  '① 先准备好一个能从手机访问的公网 HTTPS 地址（樱花 Frp、cpolar、自有域名或 Tailscale 均可）。',
  '② 把该地址填到下方「公网地址」并保存，本机隧道要把请求转发到本地后端端口。',
  '③ 打开「启用远程访问」，会自动生成访问码；用手机扫码登录，再选「添加到主屏幕」。',
  '本软件不内置也不绑定任何域名，谁部署谁配置自己的地址。',
  'HTTPS 是手机通知和录音的前提；二维码等同于本机权限，请勿外泄。',
].join('\n')

/** 远程访问设置：配置公网地址、管理访问码与有效期，并生成扫码登录二维码。
 *  项目不绑定任何穿透工具，公网地址由用户自行配置（樱花/cpolar/自有域名/Tailscale 等）。 */
export default function RemoteSettings() {
  const [status, setStatus] = useState<RemoteStatus | null>(null)
  const [code, setCode] = useState('')
  const [ttlDraft, setTtlDraft] = useState('24')
  const [publicUrlDraft, setPublicUrlDraft] = useState('')
  const [qrDataUrl, setQrDataUrl] = useState('')
  const [busy, setBusy] = useState(false)
  const [checking, setChecking] = useState(false)
  const [error, setError] = useState('')
  const showNotice = useUIStore((state) => state.showNotice)
  const mounted = useRef(false)

  const load = async () => {
    try {
      const next = await api.getRemoteStatus()
      if (!mounted.current) return
      setStatus(next)
      setTtlDraft(String(next.token_ttl_hours))
      setPublicUrlDraft(next.public_url || '')
      setError('')
      void loadPairing()
    } catch (reason) {
      if (mounted.current) setError(reason instanceof Error ? reason.message : String(reason))
    }
  }
  useEffect(() => { mounted.current = true; void load(); return () => { mounted.current = false } }, [])

  /** 配对二维码：扫码即在公网 HTTPS 地址上用访问码自动登录。 */
  useEffect(() => {
    let alive = true
    if (!status?.https_enabled || !code) { setQrDataUrl(''); return }
    const url = `${status.access_address}/?access_code=${encodeURIComponent(code)}`
    void QRCode.toDataURL(url, { width: 220, margin: 2, errorCorrectionLevel: 'M' })
      .then((data) => { if (alive) setQrDataUrl(data) })
      .catch(() => { if (alive) setQrDataUrl('') })
    return () => { alive = false }
  }, [status?.https_enabled, status?.access_address, code])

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
  /** 开关远程访问：立即生效，不依赖任何穿透工具。 */
  const toggle = (enabled: boolean) => run(
    () => api.setRemoteEnabled(enabled),
    (result) => {
      if (enabled && result.https_enabled) showNotice('远程访问已开启')
      else if (enabled) showNotice('已开启，请先配置公网 HTTPS 地址')
    },
  )

  const savePublicUrl = () => run(
    () => api.setRemotePublicUrl(publicUrlDraft.trim()),
    () => showNotice('公网地址已保存'),
  )

  const checkPublicUrl = async () => {
    if (checking) return
    setChecking(true); setError('')
    try {
      const result = await api.checkRemotePublicUrl()
      if (!mounted.current) return
      if (result.ok) showNotice(`公网地址可达（HTTP ${result.status ?? 200}）`)
      else setError(`公网地址当前不可达：${result.error || '未知原因'}。请确认隧道已启动、本地后端在运行。`)
    } catch (reason) {
      if (mounted.current) setError(reason instanceof Error ? reason.message : String(reason))
    } finally {
      if (mounted.current) setChecking(false)
    }
  }

  const saveTtl = () => {
    const hours = Number(ttlDraft)
    if (!Number.isInteger(hours) || hours < 0 || hours > 720) { setError('二维码有效期需为 0–720 的整数小时（0 表示永久）'); return }
    void run(() => api.setRemoteTtl(hours), () => showNotice('二维码有效期已保存'))
  }

  const copyPairUrl = () => {
    if (!status) return
    void copy(`${status.access_address}/?access_code=${code}`, '配对链接')
  }
  const copy = async (value: string, label: string) => {
    try { await navigator.clipboard.writeText(value); showNotice(`${label}已复制`) }
    catch { setError('复制失败，请手动选择复制') }
  }

  /** 统一状态徽章：只显示一次，合并启用与公网地址状态。 */
  const statusBadge = () => {
    if (!status) return null
    if (!status.enabled) return <span className="remote-settings__badge remote-settings__badge--warn"><AlertTriangle size={13} />未启用</span>
    if (!status.public_url) return <span className="remote-settings__badge remote-settings__badge--warn"><AlertTriangle size={13} />待配置地址</span>
    if (status.https_enabled && status.has_access_code) return <span className="remote-settings__badge remote-settings__badge--ok"><CheckCircle2 size={13} />已生效</span>
    return <span className="remote-settings__badge remote-settings__badge--warn"><AlertTriangle size={13} />待生成访问码</span>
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
              <span>开启后生成访问码，手机通过下方公网地址访问本机</span>
            </div>
            <button
              type="button"
              className={`btn ${status.enabled ? 'btn--primary' : 'btn--secondary'}`}
              disabled={busy}
              onClick={async () => { if (status.enabled) { await toggle(false); return } if (!status.has_access_code) await generate(); await toggle(true) }}
            >{busy ? <LoaderCircle className="form-dialog__spinner" size={14} /> : null}{status.enabled ? '关闭' : '一键开启'}</button>
          </div>

          {/* 公网地址：谁部署谁配置，项目不内置任何域名 */}
          <div className="remote-settings__row remote-settings__row--stack">
            <div className="remote-settings__info">
              <strong className="remote-settings__row-title">公网地址</strong>
              <span>填一个手机可访问的公网 HTTPS 地址，例如 https://xxx.natfrp.cc（樱花 Frp / cpolar / 自有域名 / Tailscale 均可）</span>
            </div>
            <div className="remote-settings__address">
              <input
                type="url"
                value={publicUrlDraft}
                placeholder="https://your-name.natfrp.cc"
                onChange={(e) => setPublicUrlDraft(e.target.value)}
                aria-label="公网 HTTPS 地址"
              />
              <button type="button" className="btn btn--primary" disabled={busy} onClick={savePublicUrl}>保存</button>
              <button type="button" className="btn btn--secondary" disabled={checking || !status.public_url} onClick={checkPublicUrl}>
                {checking ? <LoaderCircle className="form-dialog__spinner" size={14} /> : <Wifi size={14} />}检测
              </button>
            </div>
            <p className="remote-settings__hint">
              需在自己的路由器/穿透工具里把该域名的请求转发到本地后端端口（安装版 6790、测试版 6791）。地址可留空以回退到启动时的环境变量默认值；HTTPS 是手机通知和录音的前提。
            </p>
          </div>

          {/* 扫码卡片：公网 HTTPS 就绪且有访问码时展示二维码（含有效期）。 */}
          {status.https_enabled && status.has_access_code ? (
            <div className="remote-settings__pair">
              <div className="remote-settings__pair-qr">
                {qrDataUrl
                  ? <img src={qrDataUrl} alt="扫码配对二维码" />
                  : <span className="remote-settings__pair-loading">二维码生成中…</span>}
              </div>
              <div className="remote-settings__pair-info">
                <strong>手机扫码即连</strong>
                <p>用手机相机或浏览器扫码登录，再选「添加到主屏幕」即可像 App 一样使用。</p>
                <div className="remote-settings__actions">
                  <button type="button" className="btn btn--secondary" disabled={busy} onClick={generate}><RefreshCw size={14} />刷新</button>
                  <button type="button" className="btn btn--secondary" disabled={!code} onClick={copyPairUrl}><Copy size={14} />复制</button>
                </div>
                <div className="remote-settings__pair-ttl">
                  <span>二维码有效期</span>
                  <input
                    type="number" min={0} max={720} value={ttlDraft}
                    onChange={(e) => setTtlDraft(e.target.value)}
                    aria-label="二维码有效期（小时）"
                  />
                  <span>小时（0 为永久）</span>
                  <button type="button" className="btn btn--primary remote-settings__save-btn" disabled={busy} onClick={saveTtl}>保存</button>
                </div>
              </div>
            </div>
          ) : (
            <div className="remote-settings__guide">
              <p className="remote-settings__hint">
                {status.enabled && !status.public_url
                  ? '已开启远程访问，但还没配置公网地址。请在上方填入并从手机可访问的 HTTPS 地址后保存，二维码会出现在这里。'
                  : '配置好公网 HTTPS 地址并开启远程访问后，即可在此扫码配对手机。'}
              </p>
            </div>
          )}
        </>
      )}
    </section>
  )
}

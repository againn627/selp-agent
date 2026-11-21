import { useEffect, useRef, useState, type MouseEvent } from 'react'
import QRCode from 'qrcode'
import { AlertTriangle, CheckCircle2, CircleHelp, Copy, LoaderCircle, RefreshCw, Wifi, Zap, Globe2, Server } from 'lucide-react'
import * as api from '@/services/api'
import type { RemoteStatus } from '@/services/api'
import { useUIStore } from '@/stores/uiStore'
import '@/styles/interactions.css'
import '@/styles/remoteSettings.css'

const HELP_TEXT = [
  '两种模式：',
  '① 一键直连（推荐）：你提供自己的域名 + 阿里云 AccessKey（只需 DNS 权限）。软件自动更新 IPv6 解析、签 HTTPS 证书、反代到本机，手机直连不走第三方中继，快且稳。需要电脑有公网 IPv6。',
  '② 第三方隧道（兜底）：你自己用樱花 Frp / cpolar 等搞定一个公网 HTTPS 地址，填到下方。适合电脑没有 IPv6 的场景。',
  'AccessKey 用本机 DPAPI 加密存储，不会明文落库、也不会上传。',
  '二维码等同于本机权限，请勿外泄。',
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

  // 一键直连：3 个输入 + 状态
  const [mode, setMode] = useState<'direct' | 'tunnel'>('direct')
  const [ipv6State, setIpv6State] = useState<{ checked: boolean; ok: boolean; ip: string; error: string }>({ checked: false, ok: false, ip: '', error: '' })
  const [domainDraft, setDomainDraft] = useState('')
  const [rrDraft, setRrDraft] = useState('home')
  const [akIdDraft, setAkIdDraft] = useState('')
  const [akSecretDraft, setAkSecretDraft] = useState('')
  const [hasSavedKey, setHasSavedKey] = useState(false)
  const [ddnsStatus, setDdnsStatus] = useState<api.DdnsStatus | null>(null)
  const [caddyStatus, setCaddyStatus] = useState<api.CaddyStatus | null>(null)
  const [directBusy, setDirectBusy] = useState(false)

  const load = async () => {
    try {
      const next = await api.getRemoteStatus()
      if (!mounted.current) return
      setStatus(next)
      setTtlDraft(String(next.token_ttl_hours))
      setPublicUrlDraft(next.public_url || '')
      setError('')
      void loadPairing()
      void loadDirect()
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

  /** 读取一键直连配置与运行状态。 */
  const loadDirect = async () => {
    try {
      const [ddnsCfg, ddnsSt, caddyCfg, caddySt] = await Promise.all([
        api.getDdnsConfig(), api.getDdnsStatus(), api.getCaddyConfig(), api.getCaddyStatus(),
      ])
      if (!mounted.current) return
      setDomainDraft(ddnsCfg.domain || caddyCfg.domain || '')
      setRrDraft(ddnsCfg.rr || 'home')
      setAkIdDraft(ddnsCfg.access_key_id || '')
      setHasSavedKey(ddnsCfg.has_access_key)
      setDdnsStatus(ddnsSt)
      setCaddyStatus(caddySt)
    } catch { /* 直连配置读不到不影响基础设置 */ }
  }

  // Electron 会拦截 <a target="_blank">，必须显式走 shell.openExternal 用系统浏览器打开。
  const openAliyunAkPage = (event: MouseEvent<HTMLAnchorElement>) => {
    event.preventDefault()
    const url = 'https://ram.console.aliyun.com/manage/ak'
    if (window.electronAPI?.openExternal) void window.electronAPI.openExternal(url).catch(() => window.open(url, '_blank', 'noopener,noreferrer'))
    else window.open(url, '_blank', 'noopener,noreferrer')
  }

  // 点击日志路径在资源管理器中定位；后端 status() 已保证文件存在。
  const revealLog = () => {
    const logPath = caddyStatus?.log_path
    if (!logPath) return
    if (!window.electronAPI?.revealWorkspaceFile) { showNotice('请在桌面应用中打开日志文件'); return }
    void window.electronAPI.revealWorkspaceFile(logPath)
      .catch(() => showNotice('日志文件可能已被移动或清理，无法定位', 'error'))
  }

  const checkIpv6 = async () => {
    setDirectBusy(true)
    try {
      const r = await api.detectIpv6()
      if (!mounted.current) return
      setIpv6State({ checked: true, ok: r.ok, ip: r.ipv6 || '', error: r.error || '' })
    } catch (reason) {
      if (mounted.current) setIpv6State({ checked: true, ok: false, ip: '', error: reason instanceof Error ? reason.message : String(reason) })
    } finally { if (mounted.current) setDirectBusy(false) }
  }

  /** 保存 DDNS+Caddy 域名配置，并立即刷新解析。 */
  const saveDirectConfig = async () => {
    if (!domainDraft.trim()) { setError('请先填写域名'); return }
    setDirectBusy(true); setError('')
    try {
      await api.setDdnsConfig({
        domain: domainDraft.trim(), rr: rrDraft.trim() || 'home',
        access_key_id: akIdDraft.trim(), access_key_secret: akSecretDraft.trim(),
      })
      await api.setCaddyConfig({ domain: `${rrDraft.trim() || 'home'}.${domainDraft.trim()}`, port: 443 })
      if (mounted.current) {
        setAkSecretDraft('')
        setHasSavedKey(true)
        showNotice('域名配置已保存')
      }
      await loadDirect()
    } catch (reason) {
      if (mounted.current) setError(reason instanceof Error ? reason.message : String(reason))
    } finally { if (mounted.current) setDirectBusy(false) }
  }

  /** 刷新 DDNS 解析（检测 IPv6 + 更新 DNS 记录）。 */
  const doRefreshDdns = async () => {
    setDirectBusy(true); setError('')
    try {
      const r = await api.refreshDdns()
      if (!mounted.current) return
      setDdnsStatus(r)
      if (r.error) setError(`解析更新失败：${r.error}`)
      else showNotice(`解析已更新：${r.ipv6}（${r.action || 'ok'}）`)
    } catch (reason) {
      if (mounted.current) setError(reason instanceof Error ? reason.message : String(reason))
    } finally { if (mounted.current) setDirectBusy(false) }
  }

  /** 启动/停止内置 Caddy，并把公网地址同步给二维码逻辑。 */
  const toggleCaddy = async () => {
    setDirectBusy(true); setError('')
    try {
      const next = caddyStatus?.running ? await api.stopCaddy() : await api.startCaddy()
      if (!mounted.current) return
      setCaddyStatus(next)
      if (next.running) {
        await api.setRemotePublicUrl(next.address)
        await load()
        showNotice('直连已启动，证书签发中（首次约几十秒），稍后扫码即可')
      } else {
        showNotice('直连已停止')
      }
    } catch (reason) {
      if (mounted.current) setError(reason instanceof Error ? reason.message : String(reason))
    } finally { if (mounted.current) setDirectBusy(false) }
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

      {/* 模式切换 */}
      <div className="remote-settings__tabs" role="tablist">
        <button type="button" role="tab" aria-selected={mode === 'direct'}
          className={`remote-settings__tab ${mode === 'direct' ? 'remote-settings__tab--active' : ''}`}
          onClick={() => setMode('direct')}>
          <Zap size={14} />一键直连（推荐）
        </button>
        <button type="button" role="tab" aria-selected={mode === 'tunnel'}
          className={`remote-settings__tab ${mode === 'tunnel' ? 'remote-settings__tab--active' : ''}`}
          onClick={() => setMode('tunnel')}>
          <Server size={14} />第三方隧道（兜底）
        </button>
      </div>

      {mode === 'direct' ? (
        <div className="remote-settings__direct">
          {/* 步骤 1：IPv6 检测 */}
          <div className="remote-settings__step">
            <div className="remote-settings__step-head"><Globe2 size={15} /><strong>① 检测 IPv6</strong></div>
            <p className="remote-settings__hint">直连需要电脑有公网 IPv6。手机可忽略——手机的 IPv6 换网会变但不影响连接。</p>
            <div className="remote-settings__ipv6-row">
              <button type="button" className="btn btn--secondary" disabled={directBusy} onClick={checkIpv6}>
                {directBusy ? <LoaderCircle className="form-dialog__spinner" size={14} /> : <Wifi size={14} />}检测本机 IPv6
              </button>
              {ipv6State.checked && (
                <span className={ipv6State.ok ? 'remote-settings__badge remote-settings__badge--ok' : 'remote-settings__badge remote-settings__badge--warn'}>
                  {ipv6State.ok ? <><CheckCircle2 size={13} />可用 {ipv6State.ip}</> : <><AlertTriangle size={13} />{ipv6State.error}</>}
                </span>
              )}
            </div>
          </div>

          {/* 步骤 2：域名 + AccessKey */}
          <div className="remote-settings__step">
            <div className="remote-settings__step-head"><Globe2 size={15} /><strong>② 填域名与阿里云密钥</strong></div>
            <p className="remote-settings__hint">
              域名用你自己的（如 example.com），软件会创建 <code>{rrDraft || 'home'}.{domainDraft || '你的域名'}</code> 的解析。
              AccessKey 需要有云解析 DNS 权限，可用子账号密钥；只在本机加密存储，不上传。
              <a href="https://ram.console.aliyun.com/manage/ak" onClick={openAliyunAkPage}>去阿里云创建 AccessKey ↗</a>
            </p>
            <div className="remote-settings__fields">
              <label>域名<input type="text" value={domainDraft} placeholder="example.com" onChange={(e) => setDomainDraft(e.target.value)} /></label>
              <label>主机记录<input type="text" value={rrDraft} placeholder="home" onChange={(e) => setRrDraft(e.target.value)} /></label>
              <label>AccessKey ID<input type="text" value={akIdDraft} placeholder="LTAI..." autoComplete="off" onChange={(e) => setAkIdDraft(e.target.value)} /></label>
              <label>AccessKey Secret<input type="password" value={akSecretDraft} placeholder={hasSavedKey ? '已保存，留空则不修改' : '请输入'} autoComplete="new-password" onChange={(e) => setAkSecretDraft(e.target.value)} /></label>
            </div>
            <div className="remote-settings__actions">
              <button type="button" className="btn btn--secondary" disabled={directBusy || !akSecretDraft.trim()} onClick={saveDirectConfig}>保存配置</button>
              <button type="button" className="btn btn--secondary" disabled={directBusy || !hasSavedKey} onClick={doRefreshDdns}><RefreshCw size={14} />刷新解析</button>
              {ddnsStatus?.ipv6 && <span className="remote-settings__hint">当前解析：<code>{ddnsStatus.ipv6}</code>{ddnsStatus.error ? ` · ${ddnsStatus.error}` : ''}</span>}
            </div>
          </div>

          {/* 步骤 3：启动直连 */}
          <div className="remote-settings__step">
            <div className="remote-settings__step-head"><Zap size={15} /><strong>③ 启动直连</strong></div>
            <p className="remote-settings__hint">
              软件会自动申请 HTTPS 证书（首次几十秒）并反代到本机后端 6790 端口。
              需在路由器 IPv6 防火墙放行 443 端口到这台电脑。
            </p>
            {caddyStatus?.log_path && <div className="remote-settings__log-row">
              <span>日志：</span><a href="#" className="remote-settings__log-link" onClick={(e) => { e.preventDefault(); revealLog() }} title="在资源管理器中打开日志文件">{caddyStatus.log_path}</a>
            </div>}
            <div className="remote-settings__actions">
              <button type="button" className={`btn ${caddyStatus?.running ? 'btn--secondary' : 'btn--primary'}`} disabled={directBusy || !hasSavedKey} onClick={toggleCaddy}>
                {directBusy ? <LoaderCircle className="form-dialog__spinner" size={14} /> : null}
                {caddyStatus?.running ? '停止直连' : '启动直连'}
              </button>
              {caddyStatus && (
                <span className={caddyStatus.running ? 'remote-settings__badge remote-settings__badge--ok' : 'remote-settings__badge remote-settings__badge--warn'}>
                  {caddyStatus.running ? <><CheckCircle2 size={13} />运行中 {caddyStatus.address}</> : '未运行'}
                </span>
              )}
            </div>
          </div>

          {/* 直连模式二维码：Caddy 运行时用当前地址登录 */}
          {caddyStatus?.running && status?.has_access_code && (
            <div className="remote-settings__pair">
              <div className="remote-settings__pair-qr">
                {qrDataUrl ? <img src={qrDataUrl} alt="扫码配对二维码" /> : <span className="remote-settings__pair-loading">二维码生成中…</span>}
              </div>
              <div className="remote-settings__pair-info">
                <strong>手机扫码即连</strong>
                <p>直连已就绪，扫码登录并把页面「添加到主屏幕」即可。首次若提示证书未就绪，请稍等几十秒再刷新。</p>
                <div className="remote-settings__actions">
                  <button type="button" className="btn btn--secondary" disabled={busy} onClick={generate}><RefreshCw size={14} />刷新码</button>
                  <button type="button" className="btn btn--secondary" disabled={!code} onClick={copyPairUrl}><Copy size={14} />复制</button>
                </div>
              </div>
            </div>
          )}
        </div>
      ) : (
      !status ? (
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
      )
      )}
    </section>
  )
}

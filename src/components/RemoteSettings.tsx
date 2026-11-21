import { useEffect, useRef, useState, type MouseEvent } from 'react'
import QRCode from 'qrcode'
import { AlertTriangle, CheckCircle2, CircleHelp, Copy, LoaderCircle, RefreshCw, Wifi, Zap, Globe2, Server } from 'lucide-react'
import * as api from '@/services/api'
import type { RemoteStatus, CaddyStatus as CaddyStatusType } from '@/services/api'
import { useUIStore } from '@/stores/uiStore'
import '@/styles/interactions.css'
import '@/styles/remoteSettings.css'

const HELP_TEXT = [
  '两种连接方式，可同时开启、互不冲突，共用一个访问码：',
  '① 一键直连：你提供自己的域名 + 阿里云 AccessKey（只需 DNS 权限）。软件自动更新 IPv6 解析、签 HTTPS 证书、反代到本机，手机直连不走第三方中继，快且稳。需要电脑有公网 IPv6；手机流量若与宽带 IPv6 不通，可改用下方隧道。',
  '② 第三方隧道：你自己用樱花 Frp / cpolar 等搞定一个公网 HTTPS 地址，填到下方。适合手机流量、或电脑没有 IPv6 的场景。',
  '两张二维码用同一个访问码，按手机当前网络扫对应那张即可：WiFi 扫直连，流量扫隧道。',
  'AccessKey 用本机 DPAPI 加密存储，不会明文落库、也不会上传。',
  '二维码等同于本机权限，请勿外泄。',
].join('\n')

type ReachState = 'idle' | 'checking' | 'ok' | 'fail'
type Mode = 'direct' | 'tunnel'

/** 单张二维码卡片：直连/隧道各一张，共用访问码；连通状态在上方徽章体现，这里只放二维码与复制。 */
function PairingCard({ title, hint, qrDataUrl, onCopy }: {
  title: string
  hint: string
  qrDataUrl: string
  onCopy: () => void
}) {
  return (
    <div className="remote-settings__pair">
      <div className="remote-settings__pair-qr">
        {qrDataUrl ? <img src={qrDataUrl} alt={`${title}二维码`} /> : <span className="remote-settings__pair-loading">二维码生成中…</span>}
      </div>
      <div className="remote-settings__pair-info">
        <strong>{title}</strong>
        <p>{hint}</p>
        <div className="remote-settings__actions">
          <button type="button" className="btn btn--secondary" disabled={!qrDataUrl} onClick={onCopy}><Copy size={14} />复制链接</button>
        </div>
      </div>
    </div>
  )
}

export default function RemoteSettings() {
  const [status, setStatus] = useState<RemoteStatus | null>(null)
  const [code, setCode] = useState('')
  const [ttlDraft, setTtlDraft] = useState('24')
  const [directQr, setDirectQr] = useState('')
  const [tunnelQr, setTunnelQr] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const showNotice = useUIStore((state) => state.showNotice)
  const mounted = useRef(false)

  // 两种连接方式各自独立的运行状态与探测结果。
  const [caddyStatus, setCaddyStatus] = useState<CaddyStatusType | null>(null)
  const [tunnelQrUrl, setTunnelQrUrl] = useState('')
  const [directReach, setDirectReach] = useState<ReachState>('idle')
  const [directReachError, setDirectReachError] = useState('')
  const [tunnelReach, setTunnelReach] = useState<ReachState>('idle')
  const [tunnelReachError, setTunnelReachError] = useState('')
  const probedRef = useRef<Record<Mode, boolean>>({ direct: false, tunnel: false })

  // 当前展开配置的是哪种方式（仅影响配置区显示，不影响运行状态）。
  const [mode, setMode] = useState<Mode>('direct')
  const [ipv6State, setIpv6State] = useState<{ checked: boolean; ok: boolean; ip: string; error: string }>({ checked: false, ok: false, ip: '', error: '' })
  const [domainDraft, setDomainDraft] = useState('')
  const [rrDraft, setRrDraft] = useState('home')
  const [akIdDraft, setAkIdDraft] = useState('')
  const [akSecretDraft, setAkSecretDraft] = useState('')
  const [hasSavedKey, setHasSavedKey] = useState(false)
  const [ddnsStatus, setDdnsStatus] = useState<api.DdnsStatus | null>(null)
  const [publicUrlDraft, setPublicUrlDraft] = useState('')
  const [directBusy, setDirectBusy] = useState(false)

  const remoteStatusRef = useRef<RemoteStatus | null>(null)
  const caddyStatusRef = useRef<CaddyStatusType | null>(null)

  // 直连是否生效：以 Caddy 运行状态为准（Caddy 只由直连卡启停）。
  const directRunning = !!caddyStatus?.running
  // 隧道是否生效：总开关开着、且配置了隧道地址、且 Caddy 未把它顶掉。
  // enabled 是全局登录总闸，任一方式启动都会打开；这里用本地持久的 tunnel_base_url
  // 与 status.enabled 组合判断，避免两种方式的开关互相覆盖。
  const tunnelRunning = !!status?.enabled && !!tunnelQrUrl

  const load = async () => {
    void loadPairing()
    void loadDirect()
    try {
      const next = await api.getRemoteStatus()
      if (!mounted.current) return
      remoteStatusRef.current = next
      setStatus(next)
      setTtlDraft(String(next.token_ttl_hours))
      setPublicUrlDraft(next.tunnel_base_url || '')
      setTunnelQrUrl(next.tunnel_base_url || '')
      setError('')
    } catch (reason) {
      if (mounted.current) setError(reason instanceof Error ? reason.message : String(reason))
    }
    void api.getCaddyStatus()
      .then((caddySt) => {
        if (!mounted.current) return
        caddyStatusRef.current = caddySt
        setCaddyStatus(caddySt)
      })
      .catch(() => {})
  }
  useEffect(() => { mounted.current = true; void load(); return () => { mounted.current = false } }, [])

  /** 探测指定地址；结果写入对应卡片的诊断状态。 */
  const probeReach = async (kind: Mode, url: string): Promise<boolean> => {
    if (!url) return false
    const setReach = kind === 'direct' ? setDirectReach : setTunnelReach
    const setErr = kind === 'direct' ? setDirectReachError : setTunnelReachError
    setReach('checking'); setErr('')
    try {
      const result = await api.checkRemotePublicUrl(url)
      if (!mounted.current) return false
      if (result.ok) { setReach('ok'); return true }
      setReach('fail'); setErr(result.error || '未知原因'); return false
    } catch (reason) {
      if (!mounted.current) return false
      setReach('fail'); setErr(reason instanceof Error ? reason.message : String(reason)); return false
    }
  }

  /** 生效后各探测一次，仅作诊断；两种地址各探一次。 */
  useEffect(() => {
    if (!status) return
    const directUrl = status.direct_url || ''
    if (directRunning && directUrl && !probedRef.current.direct) {
      probedRef.current.direct = true
      void probeReach('direct', directUrl)
    }
    if (tunnelRunning && tunnelQrUrl && !probedRef.current.tunnel) {
      probedRef.current.tunnel = true
      void probeReach('tunnel', tunnelQrUrl)
    }
  }, [status, directRunning, tunnelRunning, tunnelQrUrl])

  /** 两张二维码：各自地址 + 同一个访问码；不依赖实时探测。 */
  useEffect(() => {
    let alive = true
    if (!code || !status) { setDirectQr(''); setTunnelQr(''); return }
    const directUrl = status.direct_url || ''
    const tunnelUrl = status.tunnel_base_url || ''
    if (directUrl) {
      void QRCode.toDataURL(`${directUrl}/?access_code=${encodeURIComponent(code)}`, { width: 220, margin: 2, errorCorrectionLevel: 'M' })
        .then((d) => { if (alive) setDirectQr(d) }).catch(() => { if (alive) setDirectQr('') })
    } else setDirectQr('')
    if (tunnelUrl) {
      void QRCode.toDataURL(`${tunnelUrl}/?access_code=${encodeURIComponent(code)}`, { width: 220, margin: 2, errorCorrectionLevel: 'M' })
        .then((d) => { if (alive) setTunnelQr(d) }).catch(() => { if (alive) setTunnelQr('') })
    } else setTunnelQr('')
    return () => { alive = false }
  }, [status?.direct_url, status?.tunnel_base_url, code])

  /** 从本机接口读取当前访问码（刷新页面后也能显示）。 */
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
      const [ddnsCfg, ddnsSt, caddyCfg] = await Promise.all([
        api.getDdnsConfig(), api.getDdnsStatus(), api.getCaddyConfig(),
      ])
      if (!mounted.current) return
      setDomainDraft(ddnsCfg.domain || caddyCfg.domain || '')
      setRrDraft(ddnsCfg.rr || 'home')
      setAkIdDraft(ddnsCfg.access_key_id || '')
      setHasSavedKey(ddnsCfg.has_access_key)
      setDdnsStatus(ddnsSt)
    } catch { /* 直连配置读不到不影响基础设置 */ }
    void api.getCaddyStatus()
      .then((caddySt) => { if (mounted.current) { caddyStatusRef.current = caddySt; setCaddyStatus(caddySt) } })
      .catch(() => {})
  }

  const openAliyunAkPage = (event: MouseEvent<HTMLAnchorElement>) => {
    event.preventDefault()
    const url = 'https://ram.console.aliyun.com/manage/ak'
    if (window.electronAPI?.openExternal) void window.electronAPI.openExternal(url).catch(() => window.open(url, '_blank', 'noopener,noreferrer'))
    else window.open(url, '_blank', 'noopener,noreferrer')
  }

  const revealLog = () => {
    const logPath = caddyStatus?.log_path || status?.log_path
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
      await load()
    } catch (reason) {
      if (mounted.current) setError(reason instanceof Error ? reason.message : String(reason))
    } finally { if (mounted.current) setDirectBusy(false) }
  }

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

  const saveTtl = () => {
    const hours = Number(ttlDraft)
    if (!Number.isInteger(hours) || hours < 0 || hours > 720) { setError('有效期需为 0–720 的整数小时（0 表示永久）'); return }
    void run(() => api.setRemoteTtl(hours), () => showNotice('有效期已保存'))
  }

  /** 直连启停：只管 Caddy，不动隧道地址与总开关的其它用途。 */
  const toggleDirect = async () => {
    if (directBusy) return
    setDirectBusy(true); setError('')
    try {
      if (directRunning) {
        await api.stopCaddy()
        // 直连和隧道共用一个总开关：停直连时若隧道也没开，才关总闸。
        if (!tunnelRunning) await api.setRemoteEnabled(false)
        if (mounted.current) {
          setDirectReach('idle'); setDirectReachError('')
          showNotice('直连已停止')
        }
      } else {
        const next = await api.startCaddy()
        if (!mounted.current) return
        setCaddyStatus(next)
        if (next.running) {
          if (!status?.has_access_code) {
            const g = await api.generateRemoteCode()
            setCode(g.code || '')
          }
          // 总开关是登录唯一总闸，任一方式启动都要打开；直连地址由 caddy 域名推导，
          // 不再写 public_base_url，因此不会覆盖隧道地址。
          await api.setRemoteEnabled(true)
          if (mounted.current) {
            probedRef.current.direct = false
            showNotice('直连已启动')
          }
        }
      }
      await load()
    } catch (reason) {
      if (mounted.current) setError(reason instanceof Error ? reason.message : String(reason))
    } finally { if (mounted.current) setDirectBusy(false) }
  }

  /** 保存隧道地址（独立存储，不影响直连）。 */
  const savePublicUrl = () => run(
    () => api.setRemoteTunnelUrl(publicUrlDraft.trim()),
    () => showNotice('隧道地址已保存，点「启动」后生效'),
  )

  /** 隧道启停：只开关自己的地址与总闸，不动 Caddy。 */
  const toggleTunnel = async () => {
    if (busy) return
    if (!tunnelQrUrl.trim()) { setError('请先填写并保存隧道公网地址'); return }
    setBusy(true); setError('')
    try {
      if (tunnelRunning) {
        // 直连还在跑就保持总闸打开（登录需要），否则才真正关闭。
        if (!directRunning) await api.setRemoteEnabled(false)
        if (mounted.current) { probedRef.current.tunnel = false; showNotice('隧道已关闭') }
      } else {
        await api.setRemoteTunnelUrl(tunnelQrUrl.trim())
        if (!status?.has_access_code) {
          const g = await api.generateRemoteCode()
          if (mounted.current) setCode(g.code || '')
        }
        await api.setRemoteEnabled(true)
        if (mounted.current) { probedRef.current.tunnel = false; showNotice('隧道已启动') }
      }
      await load()
    } catch (reason) {
      if (mounted.current) setError(reason instanceof Error ? reason.message : String(reason))
    } finally { if (mounted.current) setBusy(false) }
  }

  const copy = async (value: string, label: string) => {
    try { await navigator.clipboard.writeText(value); showNotice(`${label}已复制`) }
    catch { setError('复制失败，请手动选择复制') }
  }
  const copyDirect = () => { if (status?.direct_url) void copy(`${status.direct_url}/?access_code=${code}`, '直连链接') }
  const copyTunnel = () => { if (status?.tunnel_base_url) void copy(`${status.tunnel_base_url}/?access_code=${code}`, '隧道链接') }

  const statusBadge = (running: boolean, reach: ReachState) => {
    if (!running) return <span className="remote-settings__badge remote-settings__badge--warn"><AlertTriangle size={13} />未启动</span>
    if (reach === 'fail') return <span className="remote-settings__badge remote-settings__badge--warn"><AlertTriangle size={13} />异常</span>
    return <span className="remote-settings__badge remote-settings__badge--ok"><CheckCircle2 size={13} />已启动</span>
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
          <p>用手机 App 或浏览器远程下发任务、查看进度。两种连接方式可同时开启，共用一个访问码。</p>
        </div>
      </div>

      {error && <p className="form-dialog__error" role="alert">{error}</p>}

      {/* 配置区：左右 tab 只切换填哪项，不影响两种方式的运行状态 */}
      <div className="remote-settings__config">
        <div className="remote-settings__tabs" role="tablist" aria-label="配置方式">
          <button type="button" role="tab" aria-selected={mode === 'direct'}
            className={`remote-settings__tab ${mode === 'direct' ? 'remote-settings__tab--active' : ''}`}
            onClick={() => setMode('direct')}>
            <Zap size={16} />
            <span><strong>一键直连配置</strong><small>域名 + 阿里云密钥，供 WiFi / 同网使用</small></span>
          </button>
          <button type="button" role="tab" aria-selected={mode === 'tunnel'}
            className={`remote-settings__tab ${mode === 'tunnel' ? 'remote-settings__tab--active' : ''}`}
            onClick={() => setMode('tunnel')}>
            <Server size={16} />
            <span><strong>第三方隧道配置</strong><small>樱花 / cpolar 地址，供手机流量使用</small></span>
          </button>
        </div>
        <p className="remote-settings__hint remote-settings__tabs-hint">这里只切换填写哪种配置；两种方式可同时开启，互不影响。</p>

      {mode === 'direct' ? (
        <div className="remote-settings__direct">
          <div className="remote-settings__step">
            <div className="remote-settings__step-head"><Globe2 size={15} /><strong>① 检测 IPv6</strong></div>
            <p className="remote-settings__hint">直连需要电脑有公网 IPv6。手机流量若与宽带 IPv6 不通，用下方的隧道即可。</p>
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

          <div className="remote-settings__step">
            <div className="remote-settings__step-head"><Globe2 size={15} /><strong>② 填域名与阿里云密钥</strong></div>
            <p className="remote-settings__hint">
              域名用你自己的（如 example.com），软件会创建 <code>{rrDraft || 'home'}.{domainDraft || '你的域名'}</code> 的解析。域名需先完成实名认证，否则无法申请证书。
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

          <div className="remote-settings__step">
            <div className="remote-settings__step-head"><Zap size={15} /><strong>③ 直连说明与日志</strong></div>
            <p className="remote-settings__hint">软件会自动申请 HTTPS 证书（首次几十秒）并反代到本机后端。需在路由器 IPv6 防火墙放行 443 端口到这台电脑。直连的启动/停止在下方「直连」卡片。</p>
            {caddyStatus?.log_path && <div className="remote-settings__log-row">
              <span>日志：</span><a href="#" className="remote-settings__log-link" onClick={(e) => { e.preventDefault(); revealLog() }} title="在资源管理器中打开日志文件">{caddyStatus.log_path}</a>
            </div>}
          </div>
        </div>
      ) : (
        <div className="remote-settings__step">
          <div className="remote-settings__step-head"><Server size={15} /><strong>隧道公网地址</strong></div>
          <p className="remote-settings__hint">填一个手机可访问的公网 HTTPS 地址，例如 https://xxx.natfrp.cc（樱花 Frp / cpolar / 自有域名 / Tailscale 均可）。需在穿透工具里把该域名转发到本地后端端口。该地址独立保存，不会被直连覆盖。</p>
          <div className="remote-settings__address">
            <input type="url" value={publicUrlDraft} placeholder="https://your-name.natfrp.cc" onChange={(e) => setPublicUrlDraft(e.target.value)} aria-label="隧道公网 HTTPS 地址" />
            <button type="button" className="btn btn--secondary" disabled={busy} onClick={savePublicUrl}>保存</button>
          </div>
        </div>
      )}
      </div>

      {/* 手机配对：一个整体。顶部共用访问码/刷新，下面左右两列，各列自带启停+地址+二维码 */}
      <div className="remote-settings__pair-section">
        <div className="remote-settings__pair-section-head"><strong>手机配对</strong></div>

        <div className="remote-settings__code-bar">
          <div className="remote-settings__code-bar-row">
            <span className="remote-settings__code-bar-label">访问码（直连 / 隧道共用）</span>
            <button type="button" className="btn btn--secondary" disabled={busy} onClick={generate}><RefreshCw size={14} />刷新码</button>
            <span className="remote-settings__hint">二维码等同于本机权限，刷新后旧码立即失效。</span>
          </div>
          <div className="remote-settings__code-bar-row remote-settings__code-bar-ttl">
            <span>有效期</span>
            <input type="number" min={0} max={720} value={ttlDraft} onChange={(e) => setTtlDraft(e.target.value)} aria-label="二维码有效期（小时）" />
            <span>小时（0 为永久）</span>
            <button type="button" className="btn btn--primary remote-settings__save-btn" disabled={busy} onClick={saveTtl}>保存</button>
          </div>
        </div>

        <div className="remote-settings__qr-grid">
          <div className="remote-settings__pair-col">
            <div className="remote-settings__pair-head">
              <div className="remote-settings__launch-info">
                <strong className="remote-settings__row-title">
                  <Zap size={14} /> 一键直连 {statusBadge(directRunning, directReach)}
                  {directRunning && <button type="button" className="remote-settings__recheck" title="重新检测连通性" onClick={() => { if (status?.direct_url) void probeReach('direct', status.direct_url) }}><Wifi size={13} /></button>}
                </strong>
                <span className="remote-settings__launch-addr">{status?.direct_url || '配置域名并启动后自动生成直连地址'}</span>
                {directRunning && directReach === 'fail' && <span className="remote-settings__reach-error">连不上：{directReachError}</span>}
              </div>
              <button type="button" className={`btn ${directRunning ? 'btn--danger' : 'btn--primary'}`} disabled={directBusy} onClick={toggleDirect}>
                {directBusy ? <LoaderCircle className="form-dialog__spinner" size={14} /> : null}{directRunning ? '停止' : '启动'}
              </button>
            </div>
            {directRunning && directQr ? (
              <PairingCard title="直连二维码（WiFi / 同网）" hint="手机连 WiFi 时扫这张，直连最快。" qrDataUrl={directQr} onCopy={copyDirect} />
            ) : (
              <div className="remote-settings__pair-empty">启动直连后显示二维码</div>
            )}
          </div>

          <div className="remote-settings__pair-col">
            <div className="remote-settings__pair-head">
              <div className="remote-settings__launch-info">
                <strong className="remote-settings__row-title">
                  <Server size={14} /> 第三方隧道 {statusBadge(tunnelRunning, tunnelReach)}
                  {tunnelRunning && <button type="button" className="remote-settings__recheck" title="重新检测连通性" onClick={() => { if (status?.tunnel_base_url) void probeReach('tunnel', status.tunnel_base_url) }}><Wifi size={13} /></button>}
                </strong>
                <span className="remote-settings__launch-addr">{status?.tunnel_base_url || '在上方「第三方隧道配置」里填写并保存地址'}</span>
                {tunnelRunning && tunnelReach === 'fail' && <span className="remote-settings__reach-error">连不上：{tunnelReachError}</span>}
              </div>
              <button type="button" className={`btn ${tunnelRunning ? 'btn--danger' : 'btn--primary'}`} disabled={busy} onClick={toggleTunnel}>
                {busy ? <LoaderCircle className="form-dialog__spinner" size={14} /> : null}{tunnelRunning ? '停止' : '启动'}
              </button>
            </div>
            {tunnelRunning && tunnelQr ? (
              <PairingCard title="隧道二维码（手机流量）" hint="手机用流量、或直连连不上时扫这张。" qrDataUrl={tunnelQr} onCopy={copyTunnel} />
            ) : (
              <div className="remote-settings__pair-empty">启动隧道后显示二维码</div>
            )}
          </div>
        </div>
      </div>
    </section>
  )
}

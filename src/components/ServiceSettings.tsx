import { useCallback, useEffect, useRef, useState } from 'react'
import { ChevronDown, LoaderCircle, Play, Square } from 'lucide-react'
import * as api from '@/services/api'
import type { ServiceCapability, ServiceConfig, ServiceStatus } from '@/types'

/**
 * 外部服务配置区（按能力 kind 复用）。
 *
 * 面板结构对所有能力都固定：状态 + 启停 + 连接参数；
 * 可换的只是服务地址背后的实现，本机进程或线上 API 都走同一套界面。
 */
export default function ServiceSettings({ kind }: { kind: string }) {
  const [capability, setCapability] = useState<ServiceCapability | null>(null)
  const [config, setConfig] = useState<ServiceConfig | null>(null)
  const [status, setStatus] = useState<ServiceStatus | null>(null)
  const [error, setError] = useState('')
  // 启停、测试连接的结果一律显示在按钮旁边，点哪儿就在哪儿出结果
  const [feedback, setFeedback] = useState<{ tone: 'ok' | 'error'; text: string } | null>(null)
  const [busy, setBusy] = useState(false)
  const [testing, setTesting] = useState(false)
  const [saving, setSaving] = useState(false)
  const [saved, setSaved] = useState(false)
  const [advancedOpen, setAdvancedOpen] = useState(false)
  const aliveRef = useRef(true)

  const poll = useCallback(async () => {
    const next = await api.getServiceStatus(kind).catch(() => null)
    if (aliveRef.current && next) {
      setStatus(next)
      // 轮询发现服务已恢复，就把上一次“连不上”的旧结果收走，避免状态和提示对着干
      if (next.healthy) setFeedback((current) => (current?.tone === 'error' ? null : current))
    }
    return next
  }, [kind])

  useEffect(() => {
    aliveRef.current = true
    void api.listServices()
      .then((value) => {
        const found = value.services.find((item) => item.kind === kind) || null
        if (aliveRef.current) setCapability(found)
      })
      .catch(() => undefined)
    void api.getServiceConfig(kind).then((value) => {
      if (aliveRef.current) setConfig(value)
    }).catch((err) => {
      if (aliveRef.current) setError(err instanceof Error ? err.message : '无法读取服务配置')
    })
    void poll()
    const timer = setInterval(() => { void poll() }, 3000)
    return () => { aliveRef.current = false; clearInterval(timer) }
  }, [kind, poll])

  const change = (patch: Partial<ServiceConfig>) => {
    setConfig((current) => (current ? { ...current, ...patch } : current))
    setSaved(false)
  }

  const save = async () => {
    if (!config) return
    setSaving(true); setError(''); setFeedback(null)
    try {
      setConfig(await api.saveServiceConfig(kind, {
        base_url: config.base_url, token: config.token,
        health_path: config.health_path, warmup_path: config.warmup_path,
        release_path: config.release_path, start_command: config.start_command,
        stop_command: config.stop_command, timeout: config.timeout,
      }))
      setSaved(true)
      void poll()
    } catch (err) {
      setFeedback({ tone: 'error', text: err instanceof Error ? err.message : '保存失败' })
    } finally { setSaving(false) }
  }

  const run = async (action: 'start' | 'stop') => {
    setBusy(true); setError(''); setFeedback(null)
    try {
      const result = action === 'start' ? await api.startService(kind) : await api.stopService(kind)
      setStatus(result)
      setFeedback({ tone: 'ok', text: result.message })
      // 用户主动点启动，就地把服务准备好（加载模型），不用等第一次说话才加载
      if (action === 'start' && result.reachable) void api.warmupService(kind).catch(() => undefined)
    } catch (err) {
      setFeedback({ tone: 'error', text: err instanceof Error ? err.message : '操作失败' })
      void poll()
    } finally { setBusy(false) }
  }

  const testConnection = async () => {
    if (!config) return
    setTesting(true); setError(''); setFeedback(null)
    try {
      // 用表单当前值测试，不必先保存；改了地址也能直接验证
      const next = await api.testService(kind, {
        base_url: config.base_url, token: config.token, health_path: config.health_path,
        warmup_path: config.warmup_path, release_path: config.release_path,
        start_command: config.start_command, stop_command: config.stop_command,
        timeout: config.timeout,
      })
      setStatus(next)
      if (next.healthy) setFeedback({ tone: 'ok', text: '连接正常' })
      else if (next.reachable) setFeedback({ tone: 'error', text: next.error || '地址可达，但健康检查未通过' })
      else setFeedback({ tone: 'error', text: '连不上，确认地址和令牌，并确认服务已启动' })
    } catch (err) {
      setFeedback({ tone: 'error', text: err instanceof Error ? err.message : '测试失败' })
    } finally { setTesting(false) }
  }

  const reachable = Boolean(status?.reachable)
  const healthy = Boolean(status?.healthy)
  const dotClass = healthy ? ' runtime-status-dot--ready' : reachable ? ' runtime-status-dot--installing' : ''
  const stateClass = healthy ? 'runtime-item__state--ready' : reachable ? 'runtime-item__state--installing' : ''
  const stateText = healthy ? '已连接' : reachable ? '地址可达，未就绪' : '未连接'
  const title = capability?.title || '外部服务'
  const address = status?.base_url || config?.base_url || ''

  return (
    <div className="settings-section runtime-settings">
      <div className="section-header">
        <div className="section-heading"><h3>{title}</h3></div>
      </div>

      {error && <div className="runtime-global-error">{error}</div>}

      <div className="settings-list">
        <div className="settings-list__item service-item">
          <span className={`runtime-status-dot${dotClass}`} />
          <div className="settings-list__info runtime-item__info">
            <div className={`runtime-item__state ${stateClass}`}>{stateText}</div>
            <div className="runtime-item__path" title={address}>{address || '—'}</div>
            {status?.error && <div className="runtime-item__error" title={status.error}>{status.error}</div>}
          </div>
          <div className="settings-list__actions service-item__actions">
            {busy ? (
              <span className="runtime-item__installing" aria-label="处理中" title="处理中">
                <LoaderCircle size={15} className="runtime-icon--spinning" />
              </span>
            ) : reachable ? (
              status?.can_stop ? (
                <button className="btn btn--secondary service-item__button" onClick={() => void run('stop')}>
                  <Square size={11} fill="currentColor" /><span>停止</span>
                </button>
              ) : null
            ) : (
              status?.can_start ? (
                <button className="btn btn--primary service-item__button" onClick={() => void run('start')}>
                  <Play size={12} /><span>启动</span>
                </button>
              ) : null
            )}
          </div>
        </div>
      </div>

      {config && (
        <div className="service-form">
          <label className="service-form__row">
            <span>服务地址</span>
            <input value={config.base_url} onChange={(event) => change({ base_url: event.target.value })}
              placeholder="http://127.0.0.1:8765" spellCheck={false} />
          </label>
          <label className="service-form__row">
            <span>访问令牌</span>
            <input value={config.token} onChange={(event) => change({ token: event.target.value })}
              placeholder="留空表示不需要鉴权" spellCheck={false} />
          </label>

          <button className="service-form__toggle" onClick={() => setAdvancedOpen((open) => !open)}>
            <ChevronDown size={14} className={advancedOpen ? 'is-open' : ''} />
            <span>高级设置</span>
          </button>

          {advancedOpen && (
            <>
              <label className="service-form__row">
                <span>健康检查</span>
                <input value={config.health_path} onChange={(event) => change({ health_path: event.target.value })}
                  placeholder="/health，留空则不探测" spellCheck={false} />
              </label>
              <label className="service-form__row">
                <span>预热接口</span>
                <input value={config.warmup_path} onChange={(event) => change({ warmup_path: event.target.value })}
                  placeholder="/v1/audio/warmup，留空则不预热" spellCheck={false} />
              </label>
              <label className="service-form__row">
                <span>释放接口</span>
                <input value={config.release_path} onChange={(event) => change({ release_path: event.target.value })}
                  placeholder="/v1/audio/unload，留空则不主动释放" spellCheck={false} />
              </label>
              <label className="service-form__row">
                <span>启动命令</span>
                <input value={config.start_command} onChange={(event) => change({ start_command: event.target.value })}
                  placeholder="线上 API 留空；本机服务填完整命令" spellCheck={false} />
              </label>
              <label className="service-form__row">
                <span>停止命令</span>
                <input value={config.stop_command} onChange={(event) => change({ stop_command: event.target.value })}
                  placeholder="服务自带的停止脚本，留空则不提供停止" spellCheck={false} />
              </label>
            </>
          )}

          <div className="service-form__footer">
            {feedback && (
              <span className={`service-form__feedback service-form__feedback--${feedback.tone}`}>{feedback.text}</span>
            )}
            <button className="btn btn--secondary" disabled={testing || busy} onClick={() => void testConnection()}>
              {testing ? '测试中' : '测试连接'}
            </button>
            <button className="btn btn--primary" disabled={saving} onClick={() => void save()}>
              {saving ? '保存中' : saved ? '已保存' : '保存'}
            </button>
          </div>
        </div>
      )}
    </div>
  )
}

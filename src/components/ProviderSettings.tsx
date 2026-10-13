import { useEffect, useState } from 'react'
import * as api from '@/services/api'
import { useAppStore } from '@/stores/appStore'
import { useUIStore } from '@/stores/uiStore'
import type { ActiveModel, CodeBuddyStatus, CodeBuddyUsage, ProviderConfig } from '@/types'

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : '请求失败'
}

function nextActive(providers: ProviderConfig[]): ActiveModel | null {
  const provider = providers.find((item) => item.type === 'openai' && item.models.length > 0)
  return provider?.type === 'openai' ? { provider_id: provider.id, model_id: provider.models[0].id } : null
}

export default function ProviderSettings() {
  const { providers, activeModel, codeBuddyModels, fetchProviders, fetchStatus, fetchCodeBuddyModels, clearCodeBuddyModels } = useAppStore()
  const { openProviderDialog, showConfirm } = useUIStore()
  const [expanded, setExpanded] = useState<string | null>(null)
  const [account, setAccount] = useState<CodeBuddyStatus | null>(null)
  const [usage, setUsage] = useState<CodeBuddyUsage | null>(null)
  const [loginState, setLoginState] = useState('')
  const [loginUrl, setLoginUrl] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const hasCodeBuddy = providers.some((provider) => provider.type === 'codebuddy')

  const refreshCodeBuddy = async () => {
    setError('')
    const status = await api.getCodeBuddyStatus()
    setAccount(status)
    if (!status.logged_in) {
      setUsage(null)
      clearCodeBuddyModels()
      return
    }
    const [catalog, quota] = await Promise.allSettled([fetchCodeBuddyModels(), api.getCodeBuddyUsage()])
    if (catalog.status === 'rejected') setError(`模型目录：${errorText(catalog.reason)}`)
    if (quota.status === 'fulfilled') setUsage(quota.value.usage)
    else { setUsage(null); setError(`剩余额度：${errorText(quota.reason)}`) }
  }

  useEffect(() => {
    if (!hasCodeBuddy) return
    void refreshCodeBuddy().catch((err) => setError(errorText(err)))
  }, [hasCodeBuddy])

  useEffect(() => {
    if (!loginState) return
    let disposed = false
    let polling = false
    const poll = async () => {
      if (polling) return
      polling = true
      try {
        const result = await api.pollCodeBuddyLogin(loginState)
        if (disposed || result.status !== 'complete') return
        setLoginState('')
        setLoginUrl('')
        await refreshCodeBuddy()
      } catch (err) {
        if (!disposed) { setLoginState(''); setError(errorText(err)) }
      } finally {
        polling = false
      }
    }
    const timer = window.setInterval(() => void poll(), 1500)
    void poll()
    return () => { disposed = true; window.clearInterval(timer) }
  }, [loginState])

  const login = async (site: 'cn' | 'intl') => {
    setBusy(true)
    setError('')
    try {
      const result = await api.startCodeBuddyLogin(site)
      setLoginState(result.state)
      setLoginUrl(result.auth_url)
      if (window.electronAPI) await window.electronAPI.openExternal(result.auth_url)
      else window.open(result.auth_url, '_blank', 'noopener,noreferrer')
    } catch (err) {
      setError(errorText(err))
    } finally {
      setBusy(false)
    }
  }

  const logout = async () => {
    setBusy(true)
    setError('')
    try {
      await api.logoutCodeBuddy()
      setLoginState('')
      setLoginUrl('')
      await refreshCodeBuddy()
    } catch (err) {
      setError(errorText(err))
    } finally {
      setBusy(false)
    }
  }

  const remove = (provider: ProviderConfig) => showConfirm({
    message: `删除提供商“${provider.name}”及其模型配置？`, danger: true, confirmText: '删除',
    onConfirm: async () => {
      const remaining = providers.filter((item) => item.id !== provider.id)
      const active = activeModel?.provider_id === provider.id ? nextActive(remaining) : activeModel
      await api.saveProviders(remaining, active)
      if (provider.type === 'codebuddy') {
        await api.logoutCodeBuddy()
        clearCodeBuddyModels()
      }
      await fetchProviders()
      await fetchStatus()
      if (expanded === provider.id) setExpanded(null)
    },
  })

  const quota = usage?.primary
  return <div className="settings-section provider-settings">
    <div className="section-header">
      <span className="section-header__title">提供商 <span className="section-header__count">{providers.length}</span></span>
      <button className="btn btn--secondary" onClick={() => openProviderDialog()}>+ 添加提供商</button>
    </div>
    {error && <div className="general-message general-message--error">{error}</div>}
    {providers.length === 0 && <div className="empty-state">添加提供商后，即可配置和选择模型。</div>}
    {providers.map((provider) => {
      const open = expanded === provider.id
      const isCodeBuddy = provider.type === 'codebuddy'
      const subtitle = isCodeBuddy
        ? account?.logged_in ? `${account.site === 'intl' ? '国际站' : '中国站'} · ${codeBuddyModels.length} 个可用模型${quota?.remaining === undefined ? '' : ` · 剩余 ${quota.remaining.toLocaleString('zh-CN')}`}` : '未登录'
        : `${provider.models.length} 个模型 · ${provider.base_url}`
      return <div className="provider-card" key={provider.id}>
        <div className="provider-card__header">
          <button className="provider-card__toggle" onClick={() => setExpanded(open ? null : provider.id)} aria-expanded={open}>
            <span className="provider-card__arrow">{open ? '▾' : '▸'}</span>
            <span className="provider-card__heading"><strong>{provider.name}</strong><small>{subtitle}</small></span>
          </button>
          <div className="settings-list__actions">
            {!isCodeBuddy && <button className="icon-action" title="编辑提供商" onClick={() => openProviderDialog(provider.id)}>✎</button>}
            <button className="icon-action icon-action--danger" title="删除提供商" onClick={() => remove(provider)}>×</button>
          </div>
        </div>
        {open && (provider.type === 'openai' ? <div className="provider-card__body">
          <div className="settings-list__description">API 地址：{provider.base_url}</div>
          <div className="settings-list__description">{provider.models.length ? provider.models.map((model) => model.name || model.id).join(' · ') : '尚未配置模型'}</div>
          <button className="btn btn--secondary" onClick={() => openProviderDialog(provider.id)}>管理模型</button>
        </div> : <div className="provider-card__body">
          {account?.logged_in ? <>
            <div>{account.nickname || '已登录'} · {account.site === 'intl' ? '国际站' : '中国站'}</div>
            {account.enterprise_name && <div className="settings-list__description">{account.enterprise_name}</div>}
            <div className="provider-card__quota">剩余额度：{quota?.remaining === undefined ? '暂无数据'
              : `${quota.remaining.toLocaleString('zh-CN')} / ${(quota.limit ?? 0).toLocaleString('zh-CN')}`}</div>
            {quota?.resets_at && <div className="settings-list__description">重置：{quota.resets_at}</div>}
            <div className="provider-card__actions">
              <button className="btn btn--secondary" disabled={busy} onClick={() => void refreshCodeBuddy().catch((err) => setError(errorText(err)))}>刷新目录与额度</button>
              <button className="btn btn--ghost" disabled={busy} onClick={() => void logout()}>退出登录</button>
            </div>
            <div className="settings-list__description">可用模型会直接出现在聊天框的模型选择器中。</div>
          </> : <>
            <div className="settings-list__description">登录后自动读取 CodeBuddy 可用模型和额度。</div>
            <div className="provider-card__actions">
              <button className="btn btn--primary" disabled={busy || !!loginState} onClick={() => void login('cn')}>登录中国站</button>
              <button className="btn btn--secondary" disabled={busy || !!loginState} onClick={() => void login('intl')}>登录国际站</button>
            </div>
            {loginState && <div className="settings-list__description">等待浏览器完成登录…</div>}
            {loginUrl && <a className="codebuddy-auth-link" href={loginUrl} target="_blank" rel="noopener noreferrer"
              onClick={(event) => {
                if (!window.electronAPI) return
                event.preventDefault()
                void window.electronAPI.openExternal(loginUrl).catch((err) => setError(errorText(err)))
              }}>手动打开登录页</a>}
          </>}
        </div>)}
      </div>
    })}
  </div>
}

import { useEffect, useState } from 'react'
import * as api from '@/services/api'
import { useAppStore } from '@/stores/appStore'
import { useUIStore } from '@/stores/uiStore'
import type { OpenAIProvider, ProviderConfig, ProviderModel } from '@/types'

type Kind = 'deepseek' | 'openai' | 'codebuddy'

function newForm(kind: Kind): OpenAIProvider {
  return {
    id: '', type: 'openai', name: kind === 'deepseek' ? 'DeepSeek' : kind === 'codebuddy' ? 'CodeBuddy' : '',
    base_url: kind === 'deepseek' ? 'https://api.deepseek.com' : '',
    api_key: '', models: [], temperature: 0.7, max_tokens: 24576,
  }
}

export default function ProviderDialog() {
  const { providerDialogOpen, editingProviderId, closeProviderDialog } = useUIStore()
  const { providers, activeModel, fetchProviders, fetchStatus } = useAppStore()
  const editing = providers.find((provider) => provider.id === editingProviderId)
  const [kind, setKind] = useState<Kind>('deepseek')
  const [form, setForm] = useState<OpenAIProvider>(() => newForm('deepseek'))
  const [catalog, setCatalog] = useState<ProviderModel[]>([])
  const [catalogSearch, setCatalogSearch] = useState('')
  const [selected, setSelected] = useState<string[]>([])
  const [catalogOpen, setCatalogOpen] = useState(false)
  const [advancedOpen, setAdvancedOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    if (!providerDialogOpen) return
    const nextKind = editing?.type === 'codebuddy' ? 'codebuddy'
      : editing?.type === 'openai' && editing.base_url === 'https://api.deepseek.com' ? 'deepseek' : 'openai'
    setKind(editing ? nextKind : 'deepseek')
    setForm(editing?.type === 'openai' ? { ...editing, models: [...editing.models] } : { ...newForm(editing ? nextKind : 'deepseek'), ...(editing ? { name: editing.name } : {}) })
    setCatalog([])
    setCatalogSearch('')
    setSelected([])
    setCatalogOpen(false)
    setAdvancedOpen(false)
    setError('')
  }, [providerDialogOpen, editingProviderId])

  if (!providerDialogOpen) return null

  const setKindAndDefaults = (value: Kind) => {
    setKind(value)
    setForm(newForm(value))
    setCatalog([])
    setCatalogSearch('')
    setCatalogOpen(false)
    setSelected([])
  }

  const updateModel = (index: number, change: Partial<ProviderModel>) => {
    setForm((current) => ({
      ...current,
      models: current.models.map((model, i) => i === index ? { ...model, ...change } : model),
    }))
  }

  const discover = async () => {
    setBusy(true)
    setError('')
    try {
      const result = await api.discoverModels(form.base_url, form.api_key)
      setCatalog(result.models)
      setCatalogSearch('')
      setSelected([])
      setCatalogOpen(true)
    } catch (err) {
      setError(err instanceof Error ? err.message : '无法获取模型目录')
    } finally {
      setBusy(false)
    }
  }

  const addSelected = () => {
    const known = new Set(form.models.map((model) => model.id))
    const additions = catalog.filter((model) => selected.includes(model.id) && !known.has(model.id))
    setForm((current) => ({ ...current, models: [...current.models, ...additions] }))
    setCatalogOpen(false)
  }

  const visibleCatalog = catalog.filter((model) =>
    `${model.name} ${model.id}`.toLowerCase().includes(catalogSearch.trim().toLowerCase()))

  const valid = kind === 'codebuddy' ? Boolean(form.name.trim()) : Boolean(form.name.trim() && form.base_url.trim()
    && form.models.every((model) => model.id.trim())
    && new Set(form.models.map((model) => model.id.trim())).size === form.models.length
    && form.max_tokens > 0)

  const save = async () => {
    if (!valid || busy) return
    setBusy(true)
    setError('')
    try {
      const id = editing?.id || crypto.randomUUID().slice(0, 8)
      const provider: ProviderConfig = kind === 'codebuddy'
        ? { id, type: 'codebuddy', name: form.name.trim() }
        : { ...form, id, name: form.name.trim(), base_url: form.base_url.trim(),
          models: form.models.map((model) => ({ ...model, id: model.id.trim(), name: model.name.trim() })) }
      const next = editing ? providers.map((item) => item.id === id ? provider : item) : [...providers, provider]
      let active = activeModel
      if (active?.provider_id === id && provider.type === 'openai'
        && !provider.models.some((model) => model.id === active?.model_id)) {
        active = provider.models[0] ? { provider_id: id, model_id: provider.models[0].id } : null
      }
      if (!active && provider.type === 'openai' && provider.models[0]) {
        active = { provider_id: id, model_id: provider.models[0].id }
      }
      await api.saveProviders(next, active)
      await fetchProviders()
      await fetchStatus()
      closeProviderDialog()
    } catch (err) {
      setError(err instanceof Error ? err.message : '保存提供商失败')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="dialog-overlay" onClick={closeProviderDialog}>
      <div className="dialog provider-dialog" onClick={(event) => event.stopPropagation()}>
        <div className="dialog__header">
          <span className="dialog__title">{editing ? '编辑提供商' : '添加提供商'}</span>
          <button className="dialog__close" onClick={closeProviderDialog}>×</button>
        </div>
        <div className="dialog__body">
          {!editing && <div className="form-group">
            <label className="form-label">提供商类型</label>
            <div className="provider-kind-list">
              {(['deepseek', 'openai', 'codebuddy'] as const).map((value) => (
                <button key={value} className={`provider-kind ${kind === value ? 'provider-kind--active' : ''}`}
                  onClick={() => setKindAndDefaults(value)}>
                  {value === 'deepseek' ? 'DeepSeek' : value === 'openai' ? 'OpenAI 兼容' : 'CodeBuddy'}
                </button>
              ))}
            </div>
          </div>}
          <div className="form-group"><label className="form-label">名称</label>
            <input className="form-input" value={form.name} onChange={(event) => setForm({ ...form, name: event.target.value })} placeholder={kind === 'codebuddy' ? '例如：个人 CodeBuddy、企业 CodeBuddy' : '提供商名称'} /></div>
          {kind === 'codebuddy' ? (
            <div className="form-hint">添加后在对应卡片中独立登录账号，可分别配置个人账号和企业账号。</div>
          ) : <>
            <div className="form-group"><label className="form-label">API 地址</label>
              <input className="form-input" value={form.base_url} onChange={(event) => setForm({ ...form, base_url: event.target.value })} placeholder="https://api.example.com/v1" /></div>
            <div className="form-group"><label className="form-label">API Key</label>
              <input className="form-input" type="password" value={form.api_key} onChange={(event) => setForm({ ...form, api_key: event.target.value })} placeholder="可留空用于本地接口" /></div>
            <div className="provider-models-heading">
              <span>模型</span>
              <button className="btn btn--secondary" disabled={busy || !form.base_url.trim()} onClick={() => void discover()}>获取可用模型</button>
            </div>
            {catalogOpen && <div className="provider-catalog">
              <div className="provider-catalog__heading">选择要添加的模型</div>
              {catalog.length > 0 && <div className="provider-catalog__toolbar">
                <input className="form-input" value={catalogSearch} onChange={(event) => setCatalogSearch(event.target.value)} placeholder="搜索模型" />
                <button className="btn btn--ghost" onClick={() => setSelected(visibleCatalog.every((model) => selected.includes(model.id))
                  ? selected.filter((id) => !visibleCatalog.some((model) => model.id === id))
                  : [...new Set([...selected, ...visibleCatalog.map((model) => model.id)])])}>
                  {visibleCatalog.length > 0 && visibleCatalog.every((model) => selected.includes(model.id)) ? '取消全选' : '全选'}
                </button>
              </div>}
              {catalog.length === 0 ? <div className="form-hint">目录为空，可以手动添加模型。</div> : <div className="provider-catalog__list">{visibleCatalog.map((model) => (
                <label className="provider-catalog__row" key={model.id}>
                  <input type="checkbox" checked={selected.includes(model.id)} onChange={(event) => setSelected((current) =>
                    event.target.checked ? [...current, model.id] : current.filter((id) => id !== model.id))} />
                  <span>{model.name || model.id}</span><small>{model.id}</small>
                </label>
              ))}</div>}
              <div className="provider-catalog__actions">
                <button className="btn btn--ghost" onClick={() => setCatalogOpen(false)}>取消</button>
                <button className="btn btn--primary" disabled={selected.length === 0} onClick={addSelected}>添加所选</button>
              </div>
            </div>}
            {form.models.map((model, index) => <div className="provider-model-row" key={index}>
              <input className="form-input" value={model.id} onChange={(event) => updateModel(index, { id: event.target.value })} placeholder="模型 ID" />
              <input className="form-input" value={model.name} onChange={(event) => updateModel(index, { name: event.target.value })} placeholder="显示名称（可选）" />
              <input className="form-input" type="number" min={1} aria-label="上下文窗口（tokens）" title="模型上下文窗口（tokens），留空按压缩设置触发" placeholder="窗口（可选）"
                value={model.context_window ?? ''} onChange={(event) => updateModel(index, { context_window: event.target.value ? Number(event.target.value) : null })} />
              <button className="icon-action" title="删除模型" onClick={() => setForm((current) => ({ ...current, models: current.models.filter((_, i) => i !== index) }))}>×</button>
            </div>)}
            <button className="btn btn--secondary" onClick={() => setForm((current) => ({ ...current, models: [...current.models, { id: '', name: '' }] }))}>+ 手动添加模型</button>
            <button className="provider-advanced-toggle" onClick={() => setAdvancedOpen((open) => !open)}>{advancedOpen ? '▾' : '▸'} 高级设置</button>
            {advancedOpen && <div className="form-row">
              <div className="form-group"><label className="form-label">Temperature</label>
                <input className="form-input" type="number" min="0" max="2" step="0.1" value={form.temperature} onChange={(event) => setForm({ ...form, temperature: Number(event.target.value) })} /></div>
              <div className="form-group"><label className="form-label">Max Tokens</label>
                <input className="form-input" type="number" min="1" value={form.max_tokens} onChange={(event) => setForm({ ...form, max_tokens: Number(event.target.value) })} /></div>
            </div>}
          </>}
          {error && <div className="general-message general-message--error">{error}</div>}
        </div>
        <div className="dialog__footer">
          <button className="btn btn--ghost" onClick={closeProviderDialog}>取消</button>
          <button className="btn btn--primary" onClick={() => void save()} disabled={!valid || busy}>{editing ? '保存' : '添加提供商'}</button>
        </div>
      </div>
    </div>
  )
}

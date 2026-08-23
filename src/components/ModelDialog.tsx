import { useState, useEffect } from 'react'
import { useUIStore } from '@/stores/uiStore'
import { useAppStore } from '@/stores/appStore'
import * as api from '@/services/api'
import type { ModelConfig } from '@/types'

const DEFAULT_MAX_TOKENS = 20481

export default function ModelDialog() {
  const { modelDialogOpen, editingModel, closeModelDialog } = useUIStore()
  const { fetchModels, fetchStatus, models, activeModelId } = useAppStore()
  const [form, setForm] = useState<ModelConfig>({
    id: '', model: '', api_key: '', base_url: 'https://api.deepseek.com',
    temperature: 0.7, max_tokens: DEFAULT_MAX_TOKENS, vision: 'unsupported',
  })
  const [advancedOpen, setAdvancedOpen] = useState(false)

  useEffect(() => {
    if (modelDialogOpen) {
      if (editingModel) {
        setForm({ ...editingModel })
      } else {
        setForm({
          id: '', model: '', api_key: '', base_url: 'https://api.deepseek.com',
          temperature: 0.7, max_tokens: DEFAULT_MAX_TOKENS, vision: 'unsupported',
        })
      }
      setAdvancedOpen(false)
    }
  }, [modelDialogOpen, editingModel])

  if (!modelDialogOpen) return null

  const isEdit = !!editingModel

  const handleSave = async () => {
    if (!form.model.trim()) return
    let modelId = form.id
    if (!isEdit) {
      modelId = crypto.randomUUID().slice(0, 8)
    }
    const newModel: ModelConfig = { ...form, id: modelId }
    const newModels = isEdit
      ? models.map((m) => (m.id === modelId ? newModel : m))
      : [...models, newModel]
    // 新增模型自动设为活跃
    const newActiveId = isEdit ? activeModelId : modelId
    await api.saveModels(newModels, newActiveId)
    await fetchModels()
    await fetchStatus()
    closeModelDialog()
  }

  return (
    <div className="dialog-overlay" onClick={closeModelDialog}>
      <div className="dialog" onClick={(e) => e.stopPropagation()}>
        <div className="dialog__header">
          <span className="dialog__title">{isEdit ? '编辑模型' : '新增模型'}</span>
          <button className="dialog__close" onClick={closeModelDialog}>×</button>
        </div>
        <div className="dialog__body">
          <div className="form-group">
            <label className="form-label">Base URL</label>
            <input
              className="form-input"
              value={form.base_url}
              onChange={(e) => setForm({ ...form, base_url: e.target.value })}
              placeholder="https://api.deepseek.com"
            />
          </div>
          <div className="form-group">
            <label className="form-label">Model ID *</label>
            <input
              className="form-input"
              value={form.model}
              onChange={(e) => setForm({ ...form, model: e.target.value })}
              placeholder="deepseek-v4-pro"
            />
          </div>
          <div className="form-group">
            <label className="form-label">API Key</label>
            <input
              className="form-input"
              type="password"
              value={form.api_key}
              onChange={(e) => setForm({ ...form, api_key: e.target.value })}
              placeholder="sk-..."
            />
          </div>

          <div className="form-group">
            <label className="form-label">图片理解能力</label>
            <div className="vision-options" role="group" aria-label="图片理解能力">
              <button
                type="button"
                className={`vision-option ${form.vision === 'supported' ? 'vision-option--active' : ''}`}
                onClick={() => setForm({ ...form, vision: 'supported' })}
              >
                支持
              </button>
              <button
                type="button"
                className={`vision-option ${form.vision !== 'supported' ? 'vision-option--active' : ''}`}
                onClick={() => setForm({ ...form, vision: 'unsupported' })}
              >
                不支持
              </button>
            </div>
            <div className="form-hint">开启后才可以选择或粘贴图片。</div>
          </div>

          {/* 高级配置（默认折叠） */}
          <div className="form-group">
            <button
              type="button"
              className="collapsible-header"
              onClick={() => setAdvancedOpen((v) => !v)}
            >
              <span className={`collapsible-header__arrow ${advancedOpen ? 'collapsible-header__arrow--open' : ''}`}>▸</span>
              <span>高级配置</span>
              <span className="collapsible-header__summary">
                Temperature {form.temperature ?? 0.7} · Max Tokens {form.max_tokens ?? DEFAULT_MAX_TOKENS}
              </span>
            </button>
            {advancedOpen && (
              <div className="form-row" style={{ marginTop: '8px' }}>
                <div className="form-group">
                  <label className="form-label">Temperature</label>
                  <input
                    className="form-input"
                    type="number"
                    step="0.1"
                    min="0"
                    max="2"
                    value={form.temperature ?? 0.7}
                    onChange={(e) => setForm({ ...form, temperature: parseFloat(e.target.value) })}
                  />
                </div>
                <div className="form-group">
                  <label className="form-label">Max Tokens</label>
                  <input
                    className="form-input"
                    type="number"
                    step="1024"
                    min="1"
                    max="65536"
                    value={form.max_tokens ?? DEFAULT_MAX_TOKENS}
                    onChange={(e) => setForm({ ...form, max_tokens: parseInt(e.target.value) })}
                  />
                </div>
              </div>
            )}
          </div>
        </div>
        <div className="dialog__footer">
          <button className="btn btn--ghost" onClick={closeModelDialog}>取消</button>
          <button className="btn btn--primary" onClick={handleSave} disabled={!form.model.trim()}>
            {isEdit ? '保存' : '创建'}
          </button>
        </div>
      </div>
    </div>
  )
}

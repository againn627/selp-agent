import { useState } from 'react'
import { useUIStore, type SettingsTab } from '@/stores/uiStore'
import { useAppStore } from '@/stores/appStore'
import * as api from '@/services/api'
import type { Skill } from '@/types'

const TABS: { key: SettingsTab; label: string }[] = [
  { key: 'models', label: '模型' },
  { key: 'projects', label: '项目' },
  { key: 'skills', label: '技能' },
]

export default function SettingsPanel() {
  const { settingsOpen, settingsTab, closeSettings, setSettingsTab, openModelDialog, openProjectDialog, showConfirm } = useUIStore()
  const { models, activeModelId, projects, currentProjectHashId, skills, fetchModels, fetchProjects, fetchSkills, switchModel, switchProject } = useAppStore()

  const [selectedSkill, setSelectedSkill] = useState<Skill | null>(null)

  if (!settingsOpen) return null

  const handleDeleteModel = (id: string, name: string) => {
    if (models.length <= 1) return
    showConfirm({
      message: `确定要删除模型"${name}"吗？`,
      danger: true,
      confirmText: '删除',
      onConfirm: async () => {
        const newModels = models.filter((m) => m.id !== id)
        const newActive = activeModelId === id ? newModels[0]?.id : activeModelId
        await api.saveModels(newModels, newActive)
        await fetchModels()
      },
    })
  }

  const handleSwitchProject = async (hashId: string) => {
    await switchProject(hashId)
  }

  const handleDeleteProject = (hashId: string, path: string) => {
    showConfirm({
      message: `确定要删除项目"${path.split(/[\\/]/).pop()}"吗？`,
      danger: true,
      confirmText: '删除',
      onConfirm: async () => {
        await api.deleteProject(hashId)
        await fetchProjects()
      },
    })
  }

  const handleDeleteSkill = (name: string) => {
    showConfirm({
      message: `确定要删除 Skill "${name}" 吗？此操作不可撤销。`,
      danger: true,
      confirmText: '删除',
      onConfirm: async () => {
        await api.deleteSkill(name)
        await fetchSkills()
        setSelectedSkill(null)
      },
    })
  }

  const handleViewSkill = async (name: string) => {
    const detail = await api.getSkill(name)
    setSelectedSkill(detail)
  }

  return (
    <>
      <div className="settings-overlay" onClick={closeSettings} />
      <div className="settings-panel">
        <div className="settings-panel__header">
          <span className="settings-panel__title">设置</span>
          <button className="dialog__close" onClick={closeSettings}>×</button>
        </div>

        <div className="settings-panel__tabs">
          {TABS.map((t) => (
            <button
              key={t.key}
              className={`settings-tab ${settingsTab === t.key ? 'settings-tab--active' : ''}`}
              onClick={() => setSettingsTab(t.key)}
            >
              {t.label}
            </button>
          ))}
        </div>

        <div className="settings-panel__body">
          {/* ─── 模型 ─── */}
          {settingsTab === 'models' && (
            <div>
              <div className="section-header">
                <span className="section-header__title">模型列表</span>
                <button className="btn btn--secondary" onClick={() => openModelDialog()}>+ 添加</button>
              </div>
              {models.length === 0 ? (
                <div className="empty-state">暂无模型，点击"添加"创建。</div>
              ) : (
                models.map((m) => (
                  <div key={m.id} className="list-item">
                    <span className={`list-item__dot ${m.id === activeModelId ? 'list-item__dot--active' : ''}`} />
                    <div className="list-item__info">
                      <div className="list-item__title">{m.model}</div>
                      <div className="list-item__sub truncate">{m.base_url}</div>
                    </div>
                    <div className="list-item__actions">
                      {m.id !== activeModelId && (
                        <button className="list-item__btn" onClick={() => switchModel(m.id)} title="设为活跃">✓</button>
                      )}
                      <button className="list-item__btn" onClick={() => openModelDialog(m)} title="编辑">✎</button>
                      <button
                        className="list-item__btn list-item__btn--danger"
                        onClick={() => handleDeleteModel(m.id, m.model)}
                        disabled={models.length <= 1}
                        title="删除"
                      >×</button>
                    </div>
                  </div>
                ))
              )}
            </div>
          )}

          {/* ─── 项目 ─── */}
          {settingsTab === 'projects' && (
            <div>
              <div className="section-header">
                <span className="section-header__title">项目列表</span>
                <button className="btn btn--secondary" onClick={() => openProjectDialog()}>+ 添加</button>
              </div>
              {/* 默认工作区 */}
              <div className="list-item">
                <span className={`list-item__dot ${!currentProjectHashId ? 'list-item__dot--active' : ''}`} />
                <div className="list-item__info">
                  <div className="list-item__title">默认工作区</div>
                  <div className="list-item__sub">无项目绑定</div>
                </div>
                <div className="list-item__actions">
                  {currentProjectHashId && (
                    <button className="list-item__btn" onClick={() => handleSwitchProject('')} title="切换">✓</button>
                  )}
                </div>
              </div>
              {projects.map((p) => (
                <div key={p.hash_id} className="list-item">
                  <span className={`list-item__dot ${p.hash_id === currentProjectHashId ? 'list-item__dot--active' : ''}`} />
                  <div className="list-item__info">
                    <div className="list-item__title truncate">{p.path.split(/[\\/]/).pop()}</div>
                    <div className="list-item__sub truncate">{p.path}</div>
                  </div>
                  <div className="list-item__actions">
                    {p.hash_id !== currentProjectHashId && (
                      <button className="list-item__btn" onClick={() => handleSwitchProject(p.hash_id)} title="切换">✓</button>
                    )}
                    <button className="list-item__btn" onClick={() => openProjectDialog(p.hash_id)} title="编辑">✎</button>
                    <button
                      className="list-item__btn list-item__btn--danger"
                      onClick={() => handleDeleteProject(p.hash_id, p.path)}
                      title="删除"
                    >×</button>
                  </div>
                </div>
              ))}
            </div>
          )}

          {/* ─── 技能 ─── */}
          {settingsTab === 'skills' && (
            <div>
              <div className="section-header">
                <span className="section-header__title">Skill 列表</span>
              </div>
              {skills.length === 0 ? (
                <div className="empty-state">暂无 Skill。</div>
              ) : (
                <>
                  {skills.map((s) => (
                    <div key={s.name} className="list-item">
                      <div className="list-item__info">
                        <div className="list-item__title">{s.name}</div>
                        <div className="list-item__sub truncate">{s.description}</div>
                      </div>
                      <div className="list-item__actions">
                        <button className="list-item__btn" onClick={() => handleViewSkill(s.name)} title="查看">👁</button>
                        <button
                          className="list-item__btn list-item__btn--danger"
                          onClick={() => handleDeleteSkill(s.name)}
                          title="删除"
                        >×</button>
                      </div>
                    </div>
                  ))}
                  {selectedSkill && (
                    <div style={{
                      marginTop: '12px', padding: '12px',
                      background: 'var(--bg-mantle)', border: '1px solid var(--border)',
                      borderRadius: 'var(--radius-sm)',
                    }}>
                      <div style={{ fontWeight: 600, marginBottom: '6px', color: 'var(--blue)' }}>
                        {selectedSkill.name}
                      </div>
                      <div style={{ fontSize: 'var(--font-sm)', color: 'var(--text-sub)', marginBottom: '8px' }}>
                        {selectedSkill.description}
                      </div>
                      {selectedSkill.readme && (
                        <pre style={{
                          fontSize: 'var(--font-xs)', color: 'var(--text-dim)',
                          whiteSpace: 'pre-wrap', maxHeight: '200px', overflow: 'auto',
                          fontFamily: 'var(--font-mono)',
                        }}>
                          {selectedSkill.readme}
                        </pre>
                      )}
                      <button
                        className="btn btn--ghost"
                        style={{ marginTop: '8px' }}
                        onClick={() => setSelectedSkill(null)}
                      >关闭</button>
                    </div>
                  )}
                </>
              )}
            </div>
          )}
        </div>
      </div>
    </>
  )
}

import { useState, useEffect } from 'react'
import { useUIStore } from '@/stores/uiStore'
import { useAppStore } from '@/stores/appStore'
import * as api from '@/services/api'

export default function ProjectDialog() {
  const { projectDialogOpen, editingProjectHashId, closeProjectDialog } = useUIStore()
  const { projects, fetchProjects, switchProject } = useAppStore()
  const [path, setPath] = useState('')
  const [prompt, setPrompt] = useState('')

  useEffect(() => {
    if (!projectDialogOpen) return
    if (editingProjectHashId) {
      const proj = projects.find((p) => p.hash_id === editingProjectHashId)
      if (proj) { setPath(proj.path); setPrompt(proj.prompt || '') }
    } else {
      setPath(''); setPrompt('')
    }
  }, [projectDialogOpen, editingProjectHashId, projects])

  if (!projectDialogOpen) return null
  const isEdit = !!editingProjectHashId

  const handleSelectDir = async () => {
    const dir = await window.electronAPI?.selectDirectory()
    if (dir) setPath(dir)
  }

  const handleSave = async () => {
    if (!path.trim()) return
    const result = await api.saveProject({ hash_id: editingProjectHashId || undefined, path, prompt })
    await fetchProjects()
    if (!isEdit) await switchProject(result.hash_id)
    closeProjectDialog()
  }

  return (
    <div className="dialog-overlay" onClick={closeProjectDialog}>
      <div className="dialog" onClick={(e) => e.stopPropagation()}>
        <div className="dialog__header">
          <span className="dialog__title">{isEdit ? '编辑项目' : '新建项目'}</span>
          <button className="dialog__close" onClick={closeProjectDialog}>×</button>
        </div>
        <div className="dialog__body">
          <div className="form-group">
            <label className="form-label">项目路径 {!isEdit && '*'}</label>
            <div style={{ display: 'flex', gap: '8px' }}>
              <input
                className="form-input"
                value={path}
                onChange={(e) => setPath(e.target.value)}
                placeholder="选择或输入项目目录..."
                readOnly={isEdit}
                style={{ flex: 1 }}
              />
              {!isEdit && (
                <button className="btn btn--secondary" onClick={handleSelectDir}>选择...</button>
              )}
            </div>
          </div>
          <div className="form-group">
            <label className="form-label">项目规范</label>
            <textarea
              className="form-textarea"
              value={prompt}
              onChange={(e) => setPrompt(e.target.value)}
              placeholder="描述项目结构、编码规范、常用命令等..."
            />
          </div>
          {!isEdit && (
            <div className="form-hint">保存后将自动切换到此项目。</div>
          )}
        </div>
        <div className="dialog__footer">
          <button className="btn btn--ghost" onClick={closeProjectDialog}>取消</button>
          <button className="btn btn--primary" onClick={handleSave} disabled={!path.trim()}>
            {isEdit ? '保存' : '创建'}
          </button>
        </div>
      </div>
    </div>
  )
}

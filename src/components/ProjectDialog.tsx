import { useEffect, useState } from 'react'
import { useUIStore } from '@/stores/uiStore'
import { useAppStore } from '@/stores/appStore'
import { useNewSessionDraftStore } from '@/stores/newSessionDraftStore'
import * as api from '@/services/api'

export default function ProjectDialog() {
  const { projectDialogOpen, editingProjectHashId, closeProjectDialog } = useUIStore()
  const { projects, fetchProjects, selectProject } = useAppStore()
  const [paths, setPaths] = useState<string[]>([])
  const [name, setName] = useState('')

  useEffect(() => {
    if (!projectDialogOpen) return
    const project = projects.find((item) => item.hash_id === editingProjectHashId)
    setPaths(project ? [project.path, ...(project.auxiliary_paths || [])].filter(Boolean) : [])
    setName(project?.name || '')
  }, [projectDialogOpen, editingProjectHashId, projects])

  if (!projectDialogOpen) return null
  const isEdit = Boolean(editingProjectHashId)

  const handleAddDirectory = async () => {
    const directory = await window.electronAPI?.selectDirectory()
    if (directory && !paths.includes(directory)) setPaths((current) => [...current, directory])
  }

  const handleSetMain = (index: number) => {
    setPaths((current) => [current[index], ...current.filter((_, itemIndex) => itemIndex !== index)])
  }

  const handleRemove = (index: number) => {
    setPaths((current) => current.filter((_, itemIndex) => itemIndex !== index))
  }

  const handleSave = async () => {
    if (paths.length === 0) return
    const result = await api.saveProject({
      hash_id: editingProjectHashId || undefined,
      name: name.trim(),
      path: paths[0],
      auxiliary_paths: paths.slice(1),
    })
    await fetchProjects()
    if (!isEdit) {
      if (useNewSessionDraftStore.getState().active) useNewSessionDraftStore.getState().setProject(result.hash_id)
      selectProject(result.hash_id)
    }
    closeProjectDialog()
  }

  return (
    <div className="dialog-overlay" onClick={closeProjectDialog}>
      <div className="dialog project-dialog" onClick={(event) => event.stopPropagation()}>
        <div className="dialog__header">
          <span className="dialog__title">{isEdit ? '编辑项目' : '新建项目'}</span>
          <button className="dialog__close" onClick={closeProjectDialog}>×</button>
        </div>
        <div className="dialog__body">
          <label className="form-group" style={{ display: 'block' }}>
            <span className="form-label">项目名称</span>
            <input className="form-input" value={name} onChange={(event) => setName(event.target.value)} placeholder="留空时使用主目录名称" maxLength={100} />
          </label>
          <div className="project-dialog__intro">
            第一个目录为主目录，命令默认在主目录执行；其它目录用于参考和跨项目文件操作。
          </div>

          <div className="project-directory-list">
            {paths.map((path, index) => (
              <div className="project-directory" key={path}>
                <svg className="project-directory__icon" width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true">
                  <path d="M3.75 6.75A1.75 1.75 0 015.5 5h4l2 2h7A1.75 1.75 0 0120.25 8.75v8.75a1.75 1.75 0 01-1.75 1.75h-13a1.75 1.75 0 01-1.75-1.75V6.75z" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" />
                </svg>
                <div className="project-directory__info">
                  <div className="project-directory__name">{path.split(/[\\/]/).pop()}</div>
                  <div className="project-directory__path">{path}</div>
                </div>
                {index === 0 ? (
                  <span className="project-directory__badge">主目录</span>
                ) : (
                  <button className="project-directory__main" onClick={() => handleSetMain(index)}>设为主目录</button>
                )}
                <button className="icon-action icon-action--danger" onClick={() => handleRemove(index)} title="移除目录" aria-label="移除目录">
                  <TrashIcon />
                </button>
              </div>
            ))}
            {paths.length === 0 && <div className="project-directory-list__empty">尚未选择目录</div>}
          </div>

          <button className="project-dialog__add" onClick={handleAddDirectory}>
            <span>+</span> 添加目录
          </button>
        </div>
        <div className="dialog__footer">
          <button className="btn btn--ghost" onClick={closeProjectDialog}>取消</button>
          <button className="btn btn--primary" onClick={handleSave} disabled={paths.length === 0}>保存</button>
        </div>
      </div>
    </div>
  )
}

function TrashIcon() {
  return (
    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <path d="M4 7h16M9 7V4.75h6V7M7 7l.75 12.25h8.5L17 7M10 10.5v5M14 10.5v5" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  )
}

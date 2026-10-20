import { useRef, useCallback, useEffect, useState } from 'react'
import { ChevronDown, FileText, Folder, FolderOpen, Image as ImageIcon, Plus, X } from 'lucide-react'
import { useChatStore } from '@/stores/chatStore'
import { useSessionStore } from '@/stores/sessionStore'
import { useAppStore } from '@/stores/appStore'
import { useUIStore } from '@/stores/uiStore'
import { useNewSessionDraftStore } from '@/stores/newSessionDraftStore'
import {
  displayAttachmentName,
  isPastedImagePath,
  normalizePath,
  parseMessageAttachments,
  type AttachmentKind,
  type PathAttachment,
} from '@/utils/messageAttachments'
import ImagePreview from './ImagePreview'

export default function InputBar() {
  const { loading, statusText, contextTokens, contextLimit, contextEstimated, refreshContextTokens, editingMessage, sendMessage, stopMessage, rewindMessage, cancelEditing } = useChatStore()
  const currentSessionId = useSessionStore((s) => s.currentSessionId)
  const createSession = useSessionStore((s) => s.createSession)
  const draftActive = useNewSessionDraftStore((s) => s.active)
  const draftProjectId = useNewSessionDraftStore((s) => s.projectId)
  const { providers, activeModel, codeBuddyModels, status, projects, currentProjectHashId, switchModel, fetchCodeBuddyModels } = useAppStore()
  const { modelSelectorOpen, toggleModelSelector, closeModelSelector, openSettings, openProjectDialog, showNotice, clearNotice } = useUIStore()
  const textareaRef = useRef<HTMLTextAreaElement>(null)
  const menuRef = useRef<HTMLDivElement>(null)
  const [attachments, setAttachments] = useState<PathAttachment[]>([])
  const [selectedImage, setSelectedImage] = useState<{ path: string; name: string; preview?: string } | null>(null)
  const [attachmentMenuOpen, setAttachmentMenuOpen] = useState(false)
  const [rewinding, setRewinding] = useState(false)
  const [creating, setCreating] = useState(false)
  const [pendingAttachments, setPendingAttachments] = useState(0)
  const creatingRef = useRef(false)
  const visibleProjects = projects.filter((project) => project.enabled)
  const activeProvider = providers.find((provider) => provider.id === activeModel?.provider_id)
  const activeEntry = activeProvider?.type === 'openai'
    ? activeProvider.models.find((model) => model.id === activeModel?.model_id)
    : codeBuddyModels.find((model) => model.id === activeModel?.model_id)
  const modelGroups = providers.map((provider) => ({
    provider,
    models: provider.type === 'openai' ? provider.models : codeBuddyModels,
  }))

  useEffect(() => {
    if (modelSelectorOpen && providers.some((provider) => provider.type === 'codebuddy')) {
      void fetchCodeBuddyModels().catch(() => undefined)
    }
  }, [modelSelectorOpen, providers, fetchCodeBuddyModels])

  const autoResize = useCallback(() => {
    const el = textareaRef.current
    if (!el) return
    el.style.height = '48px'
    el.style.height = Math.min(el.scrollHeight, 200) + 'px'
  }, [])

  useEffect(() => { autoResize() }, [autoResize])

  useEffect(() => {
    const draft = useNewSessionDraftStore.getState()
    if (textareaRef.current) textareaRef.current.value = draft.active ? draft.text : ''
    setAttachments(draft.active ? draft.attachments : [])
    setSelectedImage(null)
    setAttachmentMenuOpen(false)
    cancelEditing()
    autoResize()
  }, [currentSessionId, draftActive, cancelEditing, autoResize])

  const updateAttachments = (updater: (current: PathAttachment[]) => PathAttachment[]) => {
    if (draftActive) {
      const draft = useNewSessionDraftStore.getState()
      const next = updater(draft.attachments)
      draft.setAttachments(next)
      setAttachments(next)
    } else {
      setAttachments(updater)
    }
  }

  const composerIsCurrent = () => {
    const draft = useNewSessionDraftStore.getState()
    return useSessionStore.getState().currentSessionId === currentSessionId
      && draft.active === draftActive
      && (!draftActive || draft.projectId === draftProjectId)
  }

  useEffect(() => {
    if (!editingMessage || editingMessage.sessionId !== currentSessionId) return
    const parsed = parseMessageAttachments(editingMessage.content, editingMessage.payload)
    setAttachments(parsed.attachments)
    if (textareaRef.current) {
      textareaRef.current.value = parsed.text
      autoResize()
      textareaRef.current.focus()
      textareaRef.current.setSelectionRange(parsed.text.length, parsed.text.length)
    }
  }, [editingMessage, currentSessionId, autoResize])

  // 模型选择下拉外部点击关闭
  useEffect(() => {
    if (!modelSelectorOpen && !attachmentMenuOpen) return
    const handler = (e: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) {
        closeModelSelector()
        setAttachmentMenuOpen(false)
      }
    }
    document.addEventListener('mousedown', handler)
    return () => document.removeEventListener('mousedown', handler)
  }, [modelSelectorOpen, attachmentMenuOpen, closeModelSelector])

  const handleSend = async () => {
    const text = textareaRef.current?.value.trim() || ''
    if ((!text && attachments.length === 0) || loading || rewinding || pendingAttachments > 0 || creatingRef.current || !activeModel) return
    if (draftActive && !draftProjectId) return
    if (!draftActive && !currentSessionId) return
    const message = text
    const parts = attachments.map(({kind, path, name}) => ({type: kind, path, name}))
    if (editingMessage) {
      setRewinding(true)
      try {
        await rewindMessage(editingMessage.sessionId, editingMessage.messageId)
      } catch (error) {
        showNotice(error instanceof Error ? error.message : '无法重新编辑消息', 'error')
        return
      } finally {
        setRewinding(false)
      }
    }
    let sessionId = currentSessionId
    if (draftActive) {
      creatingRef.current = true
      setCreating(true)
      try {
        sessionId = await createSession(draftProjectId)
      } catch (error) {
        showNotice(error instanceof Error ? error.message : '创建会话失败', 'error')
        return
      } finally {
        creatingRef.current = false
        setCreating(false)
      }
    }
    if (textareaRef.current) textareaRef.current.value = ''
    updateAttachments(() => [])
    autoResize()
    void sendMessage(sessionId, message, parts)
  }

  const handleSelectAttachments = async (kind: AttachmentKind) => {
    const currentProject = projects.find((project) => project.hash_id === (draftActive ? draftProjectId : currentProjectHashId))
    if (!currentProject || !window.electronAPI) return

    setAttachmentMenuOpen(false)
    const selected = await window.electronAPI.selectAttachments(kind, currentProject.path || undefined)
    if (selected.length === 0 || !composerIsCurrent()) return

    setPendingAttachments(count => count + 1)
    const selectedAttachments = await Promise.all(selected.map(async (path) => ({
      path,
      kind,
      preview: kind === 'image' ? await window.electronAPI!.readAttachmentPreview(path) || undefined : undefined,
    }))).finally(() => setPendingAttachments(count => count - 1))
    if (!composerIsCurrent()) return
    updateAttachments((current) => {
      const known = new Set(current.map((item) => normalizePath(item.path)))
      return [
        ...current,
        ...selectedAttachments
          .filter((item) => !known.has(normalizePath(item.path)))
      ]
    })
    textareaRef.current?.focus()
  }

  const handlePaste = async (event: React.ClipboardEvent<HTMLTextAreaElement>) => {
    const files = Array.from(event.clipboardData.items).filter(item => item.kind === 'file' && item.type.startsWith('image/')).map(item => item.getAsFile()).filter((file): file is File => !!file)
    if (!files.length || !window.electronAPI) return
    event.preventDefault()
    setPendingAttachments(count => count + 1)
    try {
      const images = await Promise.all(files.map(async file => {
        const path = await window.electronAPI!.saveClipboardImage(await file.arrayBuffer(), file.type)
        const preview = await window.electronAPI!.readAttachmentPreview(path)
        return { path, name: displayAttachmentName(path), kind: 'image' as const, preview: preview || undefined }
      }))
      if (composerIsCurrent()) updateAttachments(current => [...current, ...images])
    } catch (error) {
      showNotice(error instanceof Error ? error.message : '无法读取剪贴板图片', 'error')
    } finally { setPendingAttachments(count => count - 1) }
  }

  const handleStop = () => {
    if (currentSessionId) stopMessage(currentSessionId)
  }

  const handleCancelEditing = () => {
    cancelEditing()
    updateAttachments(() => [])
    if (textareaRef.current) textareaRef.current.value = ''
    autoResize()
  }

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault()
      void handleSend()
    }
  }

  const handleSwitch = (providerId: string, modelId: string) => {
    clearNotice()
    void switchModel(providerId, modelId).catch((err) => showNotice(err instanceof Error ? err.message : '切换模型失败', 'error'))
    closeModelSelector()
  }

  const disabled = !activeModel || loading || rewinding || creating || pendingAttachments > 0 || (draftActive ? !draftProjectId : !currentSessionId)
  const compacting = statusText === '上下文压缩中'
  const modelLabel = activeEntry?.name || activeModel?.model_id || status?.model_name || '无模型'
  const contextLabel = contextTokens === null
    ? ''
    : contextTokens >= 1000 ? `${(contextTokens / 1000).toFixed(1)}k` : String(contextTokens)
  const contextLimitLabel = contextLimit >= 1000 ? `${(contextLimit / 1000).toFixed(0)}k` : String(contextLimit)
  const contextPercent = contextTokens === null ? 0 : Math.min(100, Math.round((contextTokens / contextLimit) * 100))

  return (
    <div className="input-bar">
      {draftActive && (
        <div className="input-bar__project-row">
          <div className="input-bar__project-control">
            <div className="input-bar__project-select">
              <Folder className="input-bar__project-icon" size={14} strokeWidth={1.7} aria-hidden="true" />
              <select className="input-bar__project" aria-label="新会话项目" title={visibleProjects.find((project) => project.hash_id === draftProjectId)?.name} disabled={visibleProjects.length === 0} value={draftProjectId} onChange={(event) => {
                useNewSessionDraftStore.getState().setProject(event.target.value)
                useAppStore.getState().selectProject(event.target.value)
              }}>
                {visibleProjects.length === 0 && <option value="">暂无可用项目</option>}
                {visibleProjects.map((project) => <option key={project.hash_id} value={project.hash_id}>{project.name}</option>)}
              </select>
              <ChevronDown className="input-bar__project-chevron" size={12} strokeWidth={1.7} aria-hidden="true" />
            </div>
            <span className="input-bar__project-divider" aria-hidden="true" />
            <button type="button" className="input-bar__add-project" onClick={() => openProjectDialog()} title="新建项目" aria-label="新建项目">
              <Plus size={15} strokeWidth={1.8} aria-hidden="true" />
            </button>
          </div>
        </div>
      )}
      <div className="input-bar__container">
        {editingMessage && (
          <div className="input-bar__editing">
            <span>正在编辑上一条消息</span>
            <button onClick={handleCancelEditing} title="取消编辑" aria-label="取消编辑">
              <X size={13} />
            </button>
          </div>
        )}
        {attachments.length > 0 && (
          <div className="input-bar__attachments">
            {attachments.map((attachment, index) => {
              const name = displayAttachmentName(
                attachment.path,
                attachment.kind === 'image'
                  ? attachments.slice(0, index + 1).filter((item) => isPastedImagePath(item.path)).length
                  : 1,
              )
              return <div className="input-attachment" key={normalizePath(attachment.path)} title={attachment.path}>
                {attachment.kind === 'image' ? <button
                  type="button"
                  className="input-attachment__open"
                  title={`查看 ${name}`}
                  onClick={() => setSelectedImage({ path: attachment.path, name, preview: attachment.preview })}
                >
                  {attachment.preview ? <img className="input-attachment__preview" src={attachment.preview} alt="" /> : <ImageIcon size={13} />}
                  <span>{name}</span>
                </button> : <>
                  {attachment.kind === 'file' ? <FileText size={13} /> : <FolderOpen size={13} />}
                  <span>{name}</span>
                </>}
                <button
                  onClick={() => updateAttachments((current) => current.filter((item) => item !== attachment))}
                  title="移除"
                  aria-label={`移除 ${attachment.path}`}
                >
                  <X size={12} />
                </button>
              </div>
            })}
          </div>
        )}
        {selectedImage && <ImagePreview path={selectedImage.path} name={selectedImage.name} preview={selectedImage.preview} onClose={() => setSelectedImage(null)} />}
        <textarea
          ref={textareaRef}
          className="input-bar__textarea"
          placeholder={!activeModel ? '请先配置模型...' : draftActive && !draftProjectId ? '请先选择项目...' : '输入你的问题... (Enter 发送, Shift+Enter 换行)'}
          rows={1}
          onInput={(event) => {
            autoResize()
            if (draftActive) useNewSessionDraftStore.getState().setText(event.currentTarget.value)
          }}
          onKeyDown={handleKeyDown}
          onPaste={(event) => void handlePaste(event)}
          disabled={disabled}
        />

        <div className="input-bar__footer" ref={menuRef}>
          <div className="input-bar__attachment-control">
            <button
              className="input-bar__attachment-btn"
              onClick={() => { closeModelSelector(); setAttachmentMenuOpen((open) => !open) }}
              disabled={disabled || !window.electronAPI}
              title="添加文件或目录"
              aria-label="添加文件或目录"
            >
              <Plus size={17} />
            </button>
            {attachmentMenuOpen && (
              <div className="input-bar__attachment-menu">
                <button onClick={() => void handleSelectAttachments('file')}>
                  <FileText size={15} />
                  <span>选择文件</span>
                </button>
                <div className="input-bar__image-action">
                  <button
                    onClick={() => void handleSelectAttachments('image')}
                    title="选择图片"
                  >
                    <ImageIcon size={15} />
                    <span>选择图片</span>
                  </button>
                </div>
                <button onClick={() => void handleSelectAttachments('directory')}>
                  <FolderOpen size={15} />
                  <span>选择目录</span>
                </button>
              </div>
            )}
          </div>

          <div className="input-bar__actions">
            <button className="input-bar__model-btn" onClick={() => { setAttachmentMenuOpen(false); toggleModelSelector() }} disabled={loading}>
              {contextLabel && (
                <span
                  className="input-bar__context"
                  style={{ background: `conic-gradient(var(--blue) ${contextPercent}%, var(--bg-surface2) 0)` }}
                  title={`${contextEstimated ? '预估' : '模型返回'}上下文 token 数：${contextLabel}/${contextLimitLabel}`}
                >
                  <span>{contextPercent}%</span>
                </span>
              )}
              <span className="truncate">{modelLabel}</span>
              <span className="model-selector__btn-arrow">▾</span>
            </button>

            {loading ? (
              <button className="input-bar__send input-bar__send--stop" onClick={handleStop} disabled={compacting} title={compacting ? '上下文压缩中' : '停止'} aria-label={compacting ? '上下文压缩中' : '停止'}>
                <svg width="10" height="10" viewBox="0 0 10 10"><rect width="10" height="10" fill="currentColor"/></svg>
              </button>
            ) : (
              <button
                className="input-bar__send"
                onClick={() => void handleSend()}
                disabled={disabled}
                title="发送"
              >
                <svg width="13" height="13" viewBox="0 0 14 14" fill="none">
                  <path d="M7 12V2M2 7l5-5 5 5" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"/>
                </svg>
              </button>
            )}

            {modelSelectorOpen && (
              <div className="model-selector__menu">
                {modelGroups.every((group) => group.models.length === 0) && (
                  <div style={{ padding: '8px 10px', fontSize: 'var(--font-sm)', color: 'var(--text-dim)' }}>
                    暂无模型
                  </div>
                )}
                {modelGroups.map(({ provider, models }) => <div key={provider.id}>
                  <div className="model-selector__group">{provider.name}</div>
                  {models.map((model) => <button key={model.id}
                    className={`model-selector__item ${activeModel?.provider_id === provider.id && activeModel.model_id === model.id ? 'model-selector__item--active' : ''}`}
                    onClick={() => handleSwitch(provider.id, model.id)}>
                    <span className="model-selector__item-dot" />
                    <span className="truncate">{model.name || model.id}</span>
                  </button>)}
                </div>)}
                <div className="model-selector__divider" />
                <button
                  className="model-selector__action"
                  onClick={() => { closeModelSelector(); openSettings('providers') }}
                >
                  <span>⚙</span> 管理提供商...
                </button>
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  )
}

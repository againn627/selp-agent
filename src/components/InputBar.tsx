import { useRef, useCallback, useEffect, useState } from 'react'
import { FileText, FolderOpen, Image as ImageIcon, Plus, X } from 'lucide-react'
import { useChatStore } from '@/stores/chatStore'
import { useSessionStore } from '@/stores/sessionStore'
import { useAppStore } from '@/stores/appStore'
import { useUIStore } from '@/stores/uiStore'
import {
  messageWithAttachments,
  displayAttachmentName,
  isPastedImagePath,
  normalizePath,
  parseMessageAttachments,
  type AttachmentKind,
  type PathAttachment,
} from '@/utils/messageAttachments'

export default function InputBar() {
  const { loading, statusText, contextTokens, contextLimit, contextEstimated, refreshContextTokens, editingMessage, sendMessage, stopMessage, rewindMessage, cancelEditing } = useChatStore()
  const currentSessionId = useSessionStore((s) => s.currentSessionId)
  const { providers, activeModel, codeBuddyModels, status, projects, currentProjectHashId, switchModel, fetchCodeBuddyModels } = useAppStore()
  const { modelSelectorOpen, toggleModelSelector, closeModelSelector, openSettings, showNotice, clearNotice } = useUIStore()
  const textareaRef = useRef<HTMLTextAreaElement>(null)
  const menuRef = useRef<HTMLDivElement>(null)
  const [attachments, setAttachments] = useState<PathAttachment[]>([])
  const [attachmentMenuOpen, setAttachmentMenuOpen] = useState(false)
  const [rewinding, setRewinding] = useState(false)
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
    setAttachments([])
    setAttachmentMenuOpen(false)
    cancelEditing()
  }, [currentSessionId, cancelEditing])

  useEffect(() => {
    if (!editingMessage || editingMessage.sessionId !== currentSessionId) return
    const parsed = parseMessageAttachments(editingMessage.content)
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
    if ((!text && attachments.length === 0) || loading || rewinding || !currentSessionId || !activeModel) return
    const message = messageWithAttachments(text, attachments)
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
    if (textareaRef.current) textareaRef.current.value = ''
    setAttachments([])
    autoResize()
    void sendMessage(currentSessionId, message)
  }

  const handleSelectAttachments = async (kind: AttachmentKind) => {
    const currentProject = projects.find((project) => project.hash_id === currentProjectHashId)
    if (!currentProject || !window.electronAPI) return

    setAttachmentMenuOpen(false)
    const selected = await window.electronAPI.selectAttachments(kind, currentProject.path || undefined)
    if (selected.length === 0) return

    const selectedAttachments = await Promise.all(selected.map(async (path) => ({
      path,
      kind,
      preview: kind === 'image' ? await window.electronAPI!.readAttachmentPreview(path) || undefined : undefined,
    })))
    setAttachments((current) => {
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
    const imageItem = Array.from(event.clipboardData.items)
      .find((item) => item.kind === 'file' && item.type.startsWith('image/'))
    if (!imageItem) return
    event.preventDefault()
    const file = imageItem.getAsFile()
    if (!file || !window.electronAPI) return
    try {
      const path = await window.electronAPI.saveClipboardImage(await file.arrayBuffer(), file.type || 'image/png')
      const preview = await window.electronAPI.readAttachmentPreview(path)
      setAttachments((current) => current.some((item) => normalizePath(item.path) === normalizePath(path))
        ? current
        : [...current, { path, kind: 'image', preview: preview || undefined }])
    } catch (error) {
      showNotice(error instanceof Error ? error.message : '无法读取剪贴板图片', 'error')
    }
  }

  const handleStop = () => {
    if (currentSessionId) stopMessage(currentSessionId)
  }

  const handleCancelEditing = () => {
    cancelEditing()
    setAttachments([])
    if (textareaRef.current) textareaRef.current.value = ''
    autoResize()
  }

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      void handleSend()
    }
  }

  const handleSwitch = (providerId: string, modelId: string) => {
    clearNotice()
    void switchModel(providerId, modelId).catch((err) => showNotice(err instanceof Error ? err.message : '切换模型失败', 'error'))
    closeModelSelector()
  }

  const disabled = !activeModel || loading || rewinding
  const compacting = statusText === '上下文压缩中'
  const modelLabel = activeEntry?.name || activeModel?.model_id || status?.model_name || '无模型'
  const contextLabel = contextTokens === null
    ? ''
    : contextTokens >= 1000 ? `${(contextTokens / 1000).toFixed(1)}k` : String(contextTokens)
  const contextLimitLabel = contextLimit >= 1000 ? `${(contextLimit / 1000).toFixed(0)}k` : String(contextLimit)
  const contextPercent = contextTokens === null ? 0 : Math.min(100, Math.round((contextTokens / contextLimit) * 100))

  return (
    <div className="input-bar">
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
            {attachments.map((attachment, index) => (
              <div className="input-attachment" key={normalizePath(attachment.path)} title={attachment.path}>
                {attachment.kind === 'image'
                  ? (attachment.preview ? <img className="input-attachment__preview" src={attachment.preview} alt="" /> : <ImageIcon size={13} />)
                  : attachment.kind === 'file' ? <FileText size={13} /> : <FolderOpen size={13} />}
                <span>{displayAttachmentName(
                  attachment.path,
                  attachment.kind === 'image'
                    ? attachments.slice(0, index + 1).filter((item) => isPastedImagePath(item.path)).length
                    : 1,
                )}</span>
                <button
                  onClick={() => setAttachments((current) => current.filter((item) => item !== attachment))}
                  title="移除"
                  aria-label={`移除 ${attachment.path}`}
                >
                  <X size={12} />
                </button>
              </div>
            ))}
          </div>
        )}
        <textarea
          ref={textareaRef}
          className="input-bar__textarea"
          placeholder={disabled && !loading ? '请先配置模型...' : '输入你的问题... (Enter 发送, Shift+Enter 换行)'}
          rows={1}
          onInput={autoResize}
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

import { useRef, useCallback, useEffect, useState } from 'react'
import { FileText, FolderOpen, LoaderCircle, Plus, X } from 'lucide-react'
import { useChatStore } from '@/stores/chatStore'
import { useSessionStore } from '@/stores/sessionStore'
import { useAppStore } from '@/stores/appStore'
import { useUIStore } from '@/stores/uiStore'
import type { ModelConfig } from '@/types'
import {
  messageWithAttachments,
  normalizePath,
  parseMessageAttachments,
  type AttachmentKind,
  type PathAttachment,
} from '@/utils/messageAttachments'

export default function InputBar() {
  const { loading, statusText, editingMessage, sendMessage, stopMessage, rewindMessage, cancelEditing } = useChatStore()
  const currentSessionId = useSessionStore((s) => s.currentSessionId)
  const { models, activeModelId, status, projects, currentProjectHashId, switchModel } = useAppStore()
  const { modelSelectorOpen, toggleModelSelector, closeModelSelector, openSettings } = useUIStore()
  const textareaRef = useRef<HTMLTextAreaElement>(null)
  const menuRef = useRef<HTMLDivElement>(null)
  const [attachments, setAttachments] = useState<PathAttachment[]>([])
  const [attachmentMenuOpen, setAttachmentMenuOpen] = useState(false)
  const [attachmentError, setAttachmentError] = useState('')
  const [rewinding, setRewinding] = useState(false)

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
    setAttachmentError('')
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
    if ((!text && attachments.length === 0) || loading || rewinding || !currentSessionId || !activeModelId) return
    const message = messageWithAttachments(text, attachments)
    if (editingMessage) {
      setRewinding(true)
      try {
        await rewindMessage(editingMessage.sessionId, editingMessage.messageId)
      } catch (error) {
        setAttachmentError(error instanceof Error ? error.message : '无法重新编辑消息')
        return
      } finally {
        setRewinding(false)
      }
    }
    if (textareaRef.current) textareaRef.current.value = ''
    setAttachments([])
    setAttachmentError('')
    autoResize()
    void sendMessage(currentSessionId, message)
  }

  const handleSelectAttachments = async (kind: AttachmentKind) => {
    const currentProject = projects.find((project) => project.hash_id === currentProjectHashId)
    if (!currentProject || !window.electronAPI) return

    setAttachmentMenuOpen(false)
    setAttachmentError('')
    const selected = await window.electronAPI.selectAttachments(kind, currentProject.path || undefined)
    if (selected.length === 0) return

    setAttachments((current) => {
      const known = new Set(current.map((item) => normalizePath(item.path)))
      return [
        ...current,
        ...selected
          .filter((path) => !known.has(normalizePath(path)))
          .map((path) => ({ path, kind })),
      ]
    })
    textareaRef.current?.focus()
  }

  const handleStop = () => {
    if (currentSessionId) stopMessage(currentSessionId)
  }

  const handleCancelEditing = () => {
    cancelEditing()
    setAttachments([])
    setAttachmentError('')
    if (textareaRef.current) textareaRef.current.value = ''
    autoResize()
  }

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      void handleSend()
    }
  }

  const handleSwitch = (m: ModelConfig) => {
    switchModel(m.id)
    closeModelSelector()
  }

  const disabled = !activeModelId || loading || rewinding
  const compacting = statusText === '上下文压缩中'
  const activeModel = models.find((m) => m.id === activeModelId)
  const modelLabel = activeModel?.model || status?.model_name || '无模型'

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
            {attachments.map((attachment) => (
              <div className="input-attachment" key={normalizePath(attachment.path)} title={attachment.path}>
                {attachment.kind === 'file' ? <FileText size={13} /> : <FolderOpen size={13} />}
                <span>{attachment.path}</span>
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
        {compacting && (
          <div className="input-bar__compacting" role="status" aria-live="polite">
            <LoaderCircle className="input-bar__compacting-spinner" size={15} strokeWidth={2} />
            <span>上下文压缩中</span>
          </div>
        )}
        <textarea
          ref={textareaRef}
          className="input-bar__textarea"
          placeholder={disabled && !loading ? '请先配置模型...' : '输入你的问题... (Enter 发送, Shift+Enter 换行)'}
          rows={1}
          onInput={autoResize}
          onKeyDown={handleKeyDown}
          disabled={disabled}
        />

        {attachmentError && <div className="input-bar__attachment-error">{attachmentError}</div>}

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
                <button onClick={() => void handleSelectAttachments('directory')}>
                  <FolderOpen size={15} />
                  <span>选择目录</span>
                </button>
              </div>
            )}
          </div>

          <div className="input-bar__actions">
            <button className="input-bar__model-btn" onClick={() => { setAttachmentMenuOpen(false); toggleModelSelector() }} disabled={loading}>
              <span className="model-selector__btn-dot" />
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
                {models.length === 0 && (
                  <div style={{ padding: '8px 10px', fontSize: 'var(--font-sm)', color: 'var(--text-dim)' }}>
                    暂无模型
                  </div>
                )}
                {models.map((m) => (
                  <button
                    key={m.id}
                    className={`model-selector__item ${m.id === activeModelId ? 'model-selector__item--active' : ''}`}
                    onClick={() => handleSwitch(m)}
                  >
                    <span className="model-selector__item-dot" />
                    <span className="truncate">{m.model}</span>
                  </button>
                ))}
                <div className="model-selector__divider" />
                <button
                  className="model-selector__action"
                  onClick={() => { closeModelSelector(); openSettings('models') }}
                >
                  <span>⚙</span> 管理模型...
                </button>
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  )
}

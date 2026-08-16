import { useRef, useCallback, useEffect } from 'react'
import { useChatStore } from '@/stores/chatStore'
import { useSessionStore } from '@/stores/sessionStore'
import { useAppStore } from '@/stores/appStore'
import { useUIStore } from '@/stores/uiStore'
import type { ModelConfig } from '@/types'

export default function InputBar() {
  const { loading, statusText, sendMessage, stopMessage } = useChatStore()
  const currentSessionId = useSessionStore((s) => s.currentSessionId)
  const { models, activeModelId, status, switchModel } = useAppStore()
  const { modelSelectorOpen, toggleModelSelector, closeModelSelector, openSettings } = useUIStore()
  const textareaRef = useRef<HTMLTextAreaElement>(null)
  const menuRef = useRef<HTMLDivElement>(null)

  const autoResize = useCallback(() => {
    const el = textareaRef.current
    if (!el) return
    el.style.height = '76px'
    el.style.height = Math.min(el.scrollHeight, 200) + 'px'
  }, [])

  useEffect(() => { autoResize() }, [autoResize])

  // 模型选择下拉外部点击关闭
  useEffect(() => {
    if (!modelSelectorOpen) return
    const handler = (e: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) {
        closeModelSelector()
      }
    }
    document.addEventListener('mousedown', handler)
    return () => document.removeEventListener('mousedown', handler)
  }, [modelSelectorOpen, closeModelSelector])

  const handleSend = () => {
    const text = textareaRef.current?.value.trim()
    if (!text || loading || !currentSessionId || !activeModelId) return
    if (textareaRef.current) textareaRef.current.value = ''
    autoResize()
    sendMessage(currentSessionId, text)
  }

  const handleStop = () => {
    if (currentSessionId) stopMessage(currentSessionId)
  }

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      handleSend()
    }
  }

  const handleSwitch = (m: ModelConfig) => {
    switchModel(m.id)
    closeModelSelector()
  }

  const disabled = !activeModelId || loading
  const compacting = statusText === '上下文压缩中'
  const activeModel = models.find((m) => m.id === activeModelId)
  const modelLabel = activeModel?.model || status?.model_name || '无模型'

  return (
    <div className="input-bar">
      <div className="input-bar__container">
        {loading && <div className="input-bar__status">{statusText}</div>}
        <textarea
          ref={textareaRef}
          className={`input-bar__textarea ${loading ? 'input-bar__textarea--busy' : ''}`}
          placeholder={disabled && !loading ? '请先配置模型...' : '输入你的问题... (Enter 发送, Shift+Enter 换行)'}
          rows={1}
          onInput={autoResize}
          onKeyDown={handleKeyDown}
          disabled={disabled}
        />

        <div className="input-bar__actions" ref={menuRef}>
          <button className="input-bar__model-btn" onClick={toggleModelSelector} disabled={loading}>
            <span className="model-selector__btn-dot" />
            <span className="truncate">{modelLabel}</span>
            <span className="model-selector__btn-arrow">▾</span>
          </button>

          {loading ? (
            <button className="input-bar__send input-bar__send--stop" onClick={handleStop} disabled={compacting} title={compacting ? '上下文压缩中' : '停止'}>
              <svg width="10" height="10" viewBox="0 0 10 10"><rect width="10" height="10" fill="currentColor"/></svg>
            </button>
          ) : (
            <button
              className="input-bar__send"
              onClick={handleSend}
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
  )
}

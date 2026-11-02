import { useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { CornerDownLeft, Search, X } from 'lucide-react'
import * as api from '@/services/api'
import { useSessionStore } from '@/stores/sessionStore'
import { useUIStore } from '@/stores/uiStore'
import { activateSession } from '@/utils/openSession'
import { formatCompactTime } from '@/utils/timeLabel'

const KIND_LABEL: Record<string, string> = {
  user: '你',
  supplement: '补充',
  assistant: '回答',
  error: '出错',
  tool_result: '工具结果',
  tool_call: '工具调用',
}

/**
 * 全局搜索（Ctrl+K）：跨项目搜会话标题、对话内容与工具调用/结果。
 * 工具消息默认一起搜（常要按命令、报错原文找会话），嫌吵可切到“只搜对话”。
 */
export default function SearchDialog() {
  const open = useUIStore((state) => state.searchOpen)
  const closeSearch = useUIStore((state) => state.closeSearch)
  const setSearchTarget = useUIStore((state) => state.setSearchTarget)

  const [query, setQuery] = useState('')
  const [includeTools, setIncludeTools] = useState(true)
  const [result, setResult] = useState<api.SearchResult | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [expanded, setExpanded] = useState<Record<string, api.SearchHit[]>>({})
  const inputRef = useRef<HTMLInputElement>(null)
  // 输入变化就作废旧请求的结果，避免慢请求盖掉新结果。
  const requestId = useRef(0)

  useEffect(() => {
    if (!open) return
    setQuery('')
    setResult(null)
    setError('')
    setExpanded({})
    const timer = window.setTimeout(() => inputRef.current?.focus(), 0)
    return () => window.clearTimeout(timer)
  }, [open])

  useEffect(() => {
    if (!open) return
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault()
        event.stopPropagation()
        closeSearch()
      }
    }
    window.addEventListener('keydown', onKeyDown, true)
    return () => window.removeEventListener('keydown', onKeyDown, true)
  }, [open, closeSearch])

  // Ctrl+K 唤起：在输入框里打字时也生效，所以用捕获阶段。
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key.toLowerCase() !== 'k' || !event.ctrlKey || event.altKey || event.shiftKey || event.metaKey) return
      event.preventDefault()
      if (useUIStore.getState().searchOpen) closeSearch()
      else useUIStore.getState().openSearch()
    }
    window.addEventListener('keydown', onKeyDown, true)
    return () => window.removeEventListener('keydown', onKeyDown, true)
  }, [closeSearch])

  // 首次搜索前确保拿到后端地址与 token：它们由 initBackendUrl() 填，
  // 应用初始化未完成就按 Ctrl+K 会带着空 token 发请求，直接被后端 401。
  useEffect(() => {
    if (open) void api.initBackendUrl()
  }, [open])

  useEffect(() => {
    if (!open) return
    const text = query.trim()
    if (!text) {
      setResult(null)
      setError('')
      setBusy(false)
      return
    }
    const id = ++requestId.current
    setBusy(true)
    // 边输边搜：300ms 内的连续输入只发最后一次。
    const timer = window.setTimeout(() => {
      void api.searchMessages({ q: text, includeTools }).then((data) => {
        if (id !== requestId.current) return
        setResult(data)
        setError('')
      }).catch((reason: unknown) => {
        if (id !== requestId.current) return
        setResult(null)
        setError(reason instanceof Error ? reason.message : '搜索失败')
      }).finally(() => {
        if (id === requestId.current) setBusy(false)
      })
    }, 300)
    return () => window.clearTimeout(timer)
  }, [open, query, includeTools])

  if (!open) return null

  // 归档会话不在 /api/sessions 列表里，直接切会找不到；先取消归档再打开。
  // 隐藏项目由 activateSession 自己放开，不用重复处理。
  const ensureOpenable = async (entry: api.SearchSession) => {
    if (entry.archived) {
      await api.setSessionArchived(entry.session_id, false)
      await useSessionStore.getState().fetchSessions()
    }
    if (useSessionStore.getState().currentSessionId !== entry.session_id) {
      await activateSession(entry.session_id)
    }
  }

  const openHit = async (entry: api.SearchSession, hit: api.SearchHit) => {
    const terms = result?.terms || []
    closeSearch()
    await ensureOpenable(entry).catch(() => undefined)
    setSearchTarget({
      sessionId: entry.session_id,
      messageId: hit.turn_message_id || hit.message_id,
      terms,
      hits: [hit],
    })
  }

  const openSession = async (entry: api.SearchSession) => {
    closeSearch()
    await ensureOpenable(entry).catch(() => undefined)
  }

  const expand = async (entry: api.SearchSession) => {
    const text = query.trim()
    if (!text) return
    try {
      const page = await api.searchInSession({
        sessionId: entry.session_id, q: text, includeTools, offset: entry.hits.length,
      })
      setExpanded((current) => ({ ...current, [entry.session_id]: page.hits }))
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '展开失败')
    }
  }

  return createPortal(
    <div className="search-backdrop" onMouseDown={closeSearch}>
      <div className="search-dialog" role="dialog" aria-label="搜索会话" onMouseDown={(event) => event.stopPropagation()}>
        <div className="search-dialog__bar">
          <Search size={16} strokeWidth={1.8} aria-hidden="true" />
          <input
            ref={inputRef}
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="搜索会话标题和对话内容"
            aria-label="搜索"
            spellCheck={false}
          />
          {busy && <span className="search-dialog__busy" aria-label="搜索中" />}
          <button className="search-dialog__close" onClick={closeSearch} title="关闭（Esc）" aria-label="关闭搜索">
            <X size={15} strokeWidth={2} />
          </button>
        </div>

        <div className="search-dialog__body">
          {error && <div className="search-dialog__empty" role="status">{error}</div>}
          {!error && !result && (
            <div className="search-dialog__empty">输入关键词搜索全部会话，多个关键词用空格分隔</div>
          )}
          {!error && result && result.session_count === 0 && (
            <div className="search-dialog__empty">没有找到包含「{result.query}」的内容</div>
          )}
          {!error && result && result.sessions.map((entry) => {
            const extra = expanded[entry.session_id] || []
            // 展开过一次就不再给“还有 N 条”，避免重复点击只多出空行。
            const rest = expanded[entry.session_id] ? 0 : entry.hit_count - entry.hits.length
            return (
              <section className="search-result" key={entry.session_id}>
                <button className="search-result__head" onClick={() => void openSession(entry)} title="打开这个会话">
                  <span className="search-result__title">{entry.title || '新会话'}</span>
                  {entry.project_name && <span className="search-result__project">{entry.project_name}</span>}
                  {entry.archived && <span className="search-result__flag">已归档</span>}
                  {entry.project_hidden && <span className="search-result__flag">项目已隐藏</span>}
                  <span className="search-result__time">{formatCompactTime(entry.last_at)}</span>
                </button>
                {entry.title_match && entry.hits.length === 0 && (
                  <div className="search-result__hint">会话标题匹配</div>
                )}
                {[...entry.hits, ...extra].map((hit) => (
                  <button
                    className="search-result__hit"
                    key={hit.message_id}
                    onClick={() => void openHit(entry, hit)}
                    title="跳到这条消息"
                  >
                    <span className="search-result__kind">{KIND_LABEL[hit.kind] || hit.kind}</span>
                    <span className="search-result__snippet">{renderSnippet(hit.snippet, result.terms)}</span>
                  </button>
                ))}
                {rest > 0 && !extra.length && (
                  <button className="search-result__more" onClick={() => void expand(entry)}>
                    还有 {rest} 条
                  </button>
                )}
              </section>
            )
          })}
        </div>

        <div className="search-dialog__footer">
          <span className="search-dialog__count">
            {result ? `共 ${result.session_count} 个会话 · ${result.hit_total} 条命中` : ''}
            {result?.truncated ? ' · 只显示前 30 个会话' : ''}
          </span>
          <div className="search-dialog__options">
            <button
              className={`search-dialog__toggle ${includeTools ? 'search-dialog__toggle--on' : ''}`}
              onClick={() => setIncludeTools(!includeTools)}
              title="工具输出里有大量日志，嫌吵可以只搜对话"
            >
              {includeTools ? '含工具调用与结果' : '只搜对话'}
            </button>
            <span className="search-dialog__hint"><CornerDownLeft size={12} strokeWidth={2} aria-hidden="true" /> 点结果跳到该消息</span>
          </div>
        </div>
      </div>
    </div>,
    document.body,
  )
}

/** 片段里把命中的关键词标出来；长片段按首个命中位置截断由后端完成。 */
export function renderSnippet(snippet: string, terms: string[]) {
  if (!terms.length) return snippet
  const pattern = terms
    .map((term) => term.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'))
    .sort((a, b) => b.length - a.length)
    .join('|')
  if (!pattern) return snippet
  const split = new RegExp(`(${pattern})`, 'gi')
  return snippet.split(split).map((part, index) =>
    index % 2 === 1 ? <mark key={index}>{part}</mark> : part,
  )
}

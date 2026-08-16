import { useState } from 'react'
import { marked } from 'marked'
import type { ChatBubble as ChatBubbleType } from '@/types'

marked.setOptions({ breaks: false, gfm: true, async: false })

const PLAN_TOOL_NAMES = ['plan']

interface Props {
  bubble: ChatBubbleType
  showMeta?: boolean
}

function formatMessageTime(timestamp?: number): string {
  const date = timestamp ? new Date(timestamp * 1000) : new Date()
  return date.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', hour12: false })
}

function MessageMeta({ content, timestamp }: { content: string; timestamp?: number }) {
  const [copied, setCopied] = useState(false)

  const handleCopy = async () => {
    await navigator.clipboard.writeText(content)
    setCopied(true)
    window.setTimeout(() => setCopied(false), 1600)
  }

  return (
    <div className="message-meta">
      <time>{formatMessageTime(timestamp)}</time>
      <button className="message-meta__copy" onClick={handleCopy} title="复制内容" aria-label="复制内容">
        <span className="message-meta__copy-icon" aria-hidden="true" />
        <span>{copied ? '已复制' : '复制'}</span>
      </button>
    </div>
  )
}

export default function ChatBubble({ bubble, showMeta = true }: Props) {
  if (bubble.role === 'user') {
    return (
      <div className="bubble bubble--user">
        <div className="bubble__surface">
          <div className="bubble__text">{bubble.content}</div>
        </div>
        {showMeta && <MessageMeta content={bubble.content} timestamp={bubble.created_at} />}
      </div>
    )
  }

  if (bubble.role === 'assistant') {
    const content = bubble.content || (bubble.loading ? '正在生成...' : '')
    return (
      <div className="bubble bubble--assistant">
        <div
          className="bubble__text markdown-body"
          dangerouslySetInnerHTML={{ __html: marked.parse(content, { async: false }) as string }}
        />
        {showMeta && !bubble.loading && <MessageMeta content={bubble.content} timestamp={bubble.created_at} />}
      </div>
    )
  }

  if (bubble.role === 'thinking') return <ThinkingCard content={bubble.content} loading={bubble.loading} />
  if (bubble.role === 'tool' && bubble.tool_name && PLAN_TOOL_NAMES.includes(bubble.tool_name)) return <PlanCard bubble={bubble} />
  if (bubble.role === 'tool') return <ToolCard bubble={bubble} />
  if (bubble.role === 'sub_agent') return <SubAgentCard bubble={bubble} />
  return null
}

function DisclosureIcon({ expanded }: { expanded: boolean }) {
  return <span className={`disclosure-icon ${expanded ? 'disclosure-icon--open' : ''}`} aria-hidden="true" />
}

function ThinkingCard({ content, loading }: { content: string; loading?: boolean }) {
  const [expanded, setExpanded] = useState(false)
  return (
    <div className="process-item">
      <button className="process-item__header" onClick={() => setExpanded(!expanded)}>
        <DisclosureIcon expanded={expanded} />
        <span>{loading ? '正在思考' : '思考完成'}</span>
      </button>
      {expanded && content && <div className="process-item__body">{content}</div>}
    </div>
  )
}

function PlanCard({ bubble }: { bubble: ChatBubbleType }) {
  let action = ''
  let planName = ''
  let steps: Array<{ id?: string; name?: string; status?: string }> = []

  try {
    const args = JSON.parse(bubble.tool_args || '{}')
    action = args.action || ''
    planName = args.plan_name || ''
    if (args.steps) steps = args.steps
  } catch { /* ignore malformed tool arguments */ }

  const result = bubble.tool_result || ''
  if (!planName) {
    const nameMatch = result.match(/计划(?:已创建|已更新|已完成|已停止):\s*([^\n]+)/)
    if (nameMatch) planName = nameMatch[1].trim()
  }

  const [expanded, setExpanded] = useState(steps.length > 0)
  const completedCount = steps.filter((step) => step.status === 'completed').length
  const isError = result.startsWith('错误：') || result.startsWith('工具执行错误')
  const state = isError
    ? 'error'
    : action === 'finish'
      ? 'completed'
      : action === 'stop'
        ? 'stopped'
        : 'active'
  const stateLabels = {
    active: bubble.loading ? '正在创建' : '执行中',
    completed: '已完成',
    stopped: '已停止',
    error: '创建失败',
  }
  const fallbackTitles: Record<string, string> = {
    create: '新执行计划',
    update: '执行计划已更新',
    finish: '执行计划',
    stop: '执行计划',
  }
  const progress = steps.length > 0 ? Math.round((completedCount / steps.length) * 100) : 0
  const canExpand = steps.length > 0 || isError

  return (
    <section className={`plan-card plan-card--${state}`}>
      <button
        className="plan-card__header"
        onClick={() => canExpand && setExpanded(!expanded)}
        aria-expanded={canExpand ? expanded : undefined}
      >
        <span className="plan-card__icon" aria-hidden="true" />
        <span className="plan-card__heading">
          <span className="plan-card__eyebrow">执行计划</span>
          <span className="plan-card__title">{planName || fallbackTitles[action] || '执行计划'}</span>
        </span>
        <span className={`plan-card__state plan-card__state--${state}`}>{stateLabels[state]}</span>
        {steps.length > 0 && (
          <span className="plan-card__count">{completedCount}/{steps.length}</span>
        )}
        {canExpand && <DisclosureIcon expanded={expanded} />}
      </button>

      {steps.length > 0 && (
        <div className="plan-card__progress" aria-hidden="true">
          <span style={{ width: `${progress}%` }} />
        </div>
      )}

      {expanded && canExpand && (
        <div className="plan-card__body">
          {steps.length > 0 && <StepList steps={steps} />}
          {isError && <div className="plan-card__error">{result}</div>}
        </div>
      )}
    </section>
  )
}

function StepList({ steps }: { steps: Array<{ id?: string; name?: string; status?: string }> }) {
  return (
    <ul className="plan-steps">
      {steps.map((step, index) => (
        <li key={step.id || index} className={`plan-step plan-step--${step.status || 'pending'}`}>
          <span className="plan-step__icon" aria-hidden="true" />
          <span className="plan-step__name">{step.name}</span>
          {step.status === 'in_progress' && <span className="plan-step__label">进行中</span>}
        </li>
      ))}
    </ul>
  )
}

function ToolCard({ bubble }: { bubble: ChatBubbleType }) {
  const [expanded, setExpanded] = useState(false)
  const argsPreview = bubble.tool_args
    ? bubble.tool_args.length > 96 ? `${bubble.tool_args.slice(0, 96)}...` : bubble.tool_args
    : ''

  return (
    <div className="process-item">
      <button className="process-item__header" onClick={() => setExpanded(!expanded)}>
        <DisclosureIcon expanded={expanded} />
        <span className="process-item__name">{bubble.tool_name || '工具调用'}</span>
        <code className="process-item__preview">{argsPreview}</code>
      </button>
      {expanded && (bubble.tool_args || bubble.tool_result) && (
        <div className="process-item__body process-item__body--tool">
          {bubble.tool_args && <><span className="process-item__label">参数</span><pre>{bubble.tool_args}</pre></>}
          {bubble.tool_result && <><span className="process-item__label">结果</span><pre>{bubble.tool_result.slice(0, 3000)}{bubble.tool_result.length > 3000 ? '\n...(已截断)' : ''}</pre></>}
        </div>
      )}
    </div>
  )
}

function SubAgentCard({ bubble }: { bubble: ChatBubbleType }) {
  const [expanded, setExpanded] = useState(Boolean(bubble.loading))
  return (
    <div className="process-item process-item--agent">
      <button className="process-item__header" onClick={() => setExpanded(!expanded)}>
        <DisclosureIcon expanded={expanded} />
        <span className="process-item__name">探索任务</span>
        <span className="process-item__preview">{bubble.loading ? '运行中' : bubble.status === 'success' ? '已完成' : '执行失败'}</span>
      </button>
      {expanded && (
        <div className="process-item__body process-item__children">
          {bubble.children?.map((child, index) => <ChatBubble key={child.id || index} bubble={child} showMeta={false} />)}
          {bubble.final_text && (
            <div className="markdown-body" dangerouslySetInnerHTML={{ __html: marked.parse(bubble.final_text, { async: false }) as string }} />
          )}
        </div>
      )}
    </div>
  )
}

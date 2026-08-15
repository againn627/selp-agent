import { useState } from 'react'
import { marked } from 'marked'
import type { ChatBubble as ChatBubbleType } from '@/types'

marked.setOptions({ breaks: true, gfm: true, async: false })

const PLAN_TOOL_NAMES = ['plan']

interface Props {
  bubble: ChatBubbleType
}

export default function ChatBubble({ bubble }: Props) {
  const [expanded, setExpanded] = useState(false)

  if (bubble.role === 'user') {
    return (
      <div className="bubble bubble--user">
        <div className="bubble__text">{bubble.content}</div>
      </div>
    )
  }

  if (bubble.role === 'assistant') {
    return (
      <div className="bubble bubble--assistant">
        <div className="bubble__role">助手</div>
        {bubble.thinking_content && <ThinkingCard content={bubble.thinking_content} />}
        <div
          className="bubble__text"
          dangerouslySetInnerHTML={{ __html: marked.parse(bubble.content || (bubble.loading ? '...' : ''), { async: false }) as string }}
        />
      </div>
    )
  }

  if (bubble.role === 'thinking') {
    return (
      <div className="bubble bubble--thinking">
        <ThinkingCard content={bubble.content} loading={bubble.loading} />
      </div>
    )
  }

  // Plan 工具 → PlanCard
  if (bubble.role === 'tool' && bubble.tool_name && PLAN_TOOL_NAMES.includes(bubble.tool_name)) {
    return <PlanCard bubble={bubble} />
  }

  if (bubble.role === 'tool') {
    return <ToolCard bubble={bubble} />
  }

  // Sub Agent 容器
  if (bubble.role === 'sub_agent') {
    return <SubAgentCard bubble={bubble} />
  }

  return null
}

// ─── ThinkingCard ──────────────────────────────
function ThinkingCard({ content, loading }: { content: string; loading?: boolean }) {
  const [expanded, setExpanded] = useState(false)
  return (
    <div className="thinking-card">
      <div className="thinking-card__header" onClick={() => setExpanded(!expanded)}>
        <span className={`thinking-card__arrow ${expanded ? 'thinking-card__arrow--open' : ''}`}>▶</span>
        {loading ? (
          <>
            <span className="thinking-card__spinner">◐</span>
            <span>思考中...</span>
          </>
        ) : (
          <span>思考完成</span>
        )}
      </div>
      {expanded && content && (
        <div className="thinking-card__body">{content}</div>
      )}
    </div>
  )
}

// ─── PlanCard ──────────────────────────────────
function PlanCard({ bubble }: { bubble: ChatBubbleType }) {
  const [expanded, setExpanded] = useState(true)
  let action = ''
  let planName = ''
  let steps: Array<{ id?: string; name?: string; status?: string }> = []

  try {
    const args = JSON.parse(bubble.tool_args || '{}')
    action = args.action || ''
    planName = args.plan_name || ''
    if (args.steps) steps = args.steps
  } catch { /* ignore */ }

  const actionLabels: Record<string, string> = {
    create: '创建计划',
    update: '更新步骤',
    finish: '完成计划',
    stop: '停止计划',
  }
  const actionColors: Record<string, string> = {
    create: 'var(--green)',
    update: 'var(--peach)',
    finish: 'var(--mauve)',
    stop: 'var(--red)',
  }

  return (
    <div className="bubble bubble--tool">
      <div className="plan-card">
        <div className="plan-card__header" onClick={() => setExpanded(!expanded)}>
          <span className={`thinking-card__arrow ${expanded ? 'thinking-card__arrow--open' : ''}`}>▶</span>
          <span className="plan-card__icon">📋</span>
          <span className="plan-card__action" style={{ color: actionColors[action] || 'var(--text)' }}>
            {actionLabels[action] || action}
          </span>
          {planName && <span className="plan-card__name">{planName}</span>}
          {bubble.loading && <span className="tool-card__loading" />}
        </div>
        {expanded && steps.length > 0 && (
          <div className="plan-card__body">
            <StepList steps={steps} />
          </div>
        )}
        {expanded && bubble.tool_result && (
          <div className="plan-card__result">{bubble.tool_result.slice(0, 500)}</div>
        )}
      </div>
    </div>
  )
}

function StepList({ steps }: { steps: Array<{ id?: string; name?: string; status?: string }> }) {
  const icons: Record<string, string> = { pending: '○', in_progress: '▶', completed: '✓' }
  return (
    <ul className="plan-steps">
      {steps.map((s, i) => (
        <li key={s.id || i} className={`plan-step plan-step--${s.status || 'pending'}`}>
          <span className="plan-step__icon">{icons[s.status || 'pending']}</span>
          <span className="plan-step__name">{s.name}</span>
          {s.id && <code className="plan-step__id">{s.id}</code>}
        </li>
      ))}
    </ul>
  )
}

// ─── ToolCard（原有工具卡片，抽离为组件） ─────────
function ToolCard({ bubble }: { bubble: ChatBubbleType }) {
  const [expanded, setExpanded] = useState(false)
  const argsPreview = bubble.tool_args
    ? bubble.tool_args.length > 80
      ? bubble.tool_args.slice(0, 80) + '...'
      : bubble.tool_args
    : ''
  return (
    <div className="bubble bubble--tool">
      <div className="tool-card">
        <div className="tool-card__header" onClick={() => setExpanded(!expanded)}>
          <span className={`thinking-card__arrow ${expanded ? 'thinking-card__arrow--open' : ''}`}>▶</span>
          <span className="tool-card__icon">🔧</span>
          <span className="tool-card__name">{bubble.tool_name || '工具'}</span>
          <span className="tool-card__args">{argsPreview}</span>
          {bubble.loading && <span className="tool-card__loading" />}
        </div>
        {expanded && (bubble.tool_args || bubble.tool_result) && (
          <div className="tool-card__body">
            {bubble.tool_args && (
              <>
                <div style={{ color: 'var(--text-dim)', fontSize: 'var(--font-xs)' }}>参数:</div>
                <div style={{ marginBottom: '6px' }}>{bubble.tool_args}</div>
              </>
            )}
            {bubble.tool_args && bubble.tool_result && <div className="tool-card__divider" />}
            {bubble.tool_result && (
              <>
                <div style={{ color: 'var(--text-dim)', fontSize: 'var(--font-xs)' }}>结果:</div>
                <div>{bubble.tool_result.slice(0, 2000)}{bubble.tool_result.length > 2000 ? '\n...(截断)' : ''}</div>
              </>
            )}
          </div>
        )}
      </div>
    </div>
  )
}

// ─── SubAgentCard ──────────────────────────────
function SubAgentCard({ bubble }: { bubble: ChatBubbleType }) {
  const [collapsed, setCollapsed] = useState(false)
  const isExpanded = !collapsed || bubble.loading
  const agentType = bubble.agent_type || 'explore'
  const labels: Record<string, string> = { explore: '探索 Agent' }
  const label = labels[agentType] || agentType

  return (
    <div className="bubble bubble--sub-agent">
      <div className="sub-agent-card">
        <div className="sub-agent-card__header" onClick={() => setCollapsed(!collapsed)}>
          <span className={`thinking-card__arrow ${isExpanded ? 'thinking-card__arrow--open' : ''}`}>▶</span>
          <span className="sub-agent-card__icon">🔍</span>
          <span className="sub-agent-card__label">{label}</span>
          {bubble.loading ? (
            <span className="sub-agent-card__status sub-agent-card__status--running">运行中</span>
          ) : bubble.status === 'success' ? (
            <span className="sub-agent-card__status sub-agent-card__status--success">完成</span>
          ) : (
            <span className="sub-agent-card__status sub-agent-card__status--error">错误</span>
          )}
        </div>
        {isExpanded && bubble.children && bubble.children.length > 0 && (
          <div className="sub-agent-card__body">
            {bubble.children.map((child, i) => (
              <ChatBubble key={child.id || i} bubble={child} />
            ))}
          </div>
        )}
        {isExpanded && !bubble.loading && bubble.final_text && (
          <div className="sub-agent-card__result">
            <div style={{ color: 'var(--text-dim)', fontSize: 'var(--font-xs)', marginBottom: '4px' }}>结果:</div>
            <div
              dangerouslySetInnerHTML={{ __html: marked.parse(bubble.final_text || '', { async: false }) as string }}
            />
          </div>
        )}
      </div>
    </div>
  )
}

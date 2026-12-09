import { CompactionEvent as SharedCompactionEvent, formatCompactionResult, type CompactionStep, type CompactionViewProps } from '../../../shared/CompactionReview'
import { getCompaction } from '../api'
import { agentActionLabel } from '../../../shared/agentDisplay'
import { ToolDetails } from '../../../shared/ToolDetails'
import { Fragment, useEffect, useMemo, useRef, useState } from 'react'
import type { TimelineItem, RunInfo } from '../types'
import { argsPreview, exitCodeOf, isToolFailed, toolDisplay, toolStatus } from '../tools'
import { Icon, toolIcon } from '../icons'
import { MarkdownContent } from '../Markdown'
import { summarize } from '../useTask'
import { RETRYABLE_TOOLS } from '../tools'
import { onSpeakingChange, stopSpeaking, type SpeakState } from '../speech'
import { runPresentation } from '../../../shared/runPresentation'

const isProcess = (kind: TimelineItem['kind']) =>
  kind === 'thinking' || kind === 'tool' || kind === 'agent' || kind === 'error' || kind === 'status'

/** 取这一轮用户消息所属 run 的权威终态；尚未同步到 run 时返回 null，不推断失败。 */
function runStatusOf(runs: RunInfo[] | undefined, runId: string | null | undefined): RunInfo | null {
  if (!runId || !runs) return null
  return runs.find((r) => r.id === runId) ?? null
}

/**
 * 一轮 = 一条用户消息（或补充） + 其后直到下一条用户消息之间的过程项与助手回复。
 * 与桌面端 TurnSection 同口径：状态、用时、步骤数按整轮算，一轮只出一个状态头。
 * 首条用户消息之前若有过程项（历史截断），单列成一轮。
 */
interface Turn {
  key: string
  user?: TimelineItem
  body: TimelineItem[]
}

function groupTurns(items: TimelineItem[]): Turn[] {
  const turns: Turn[] = []
  const byRun = new Map<string, Turn>()
  for (const item of items) {
    const identity = item.runId || `pending:${item.key}`
    let turn = byRun.get(identity)
    if (!turn) { turn = { key: item.key, body: [] }; byRun.set(identity, turn); turns.push(turn) }
    if (item.kind === 'user' && !item.supplement) { turn.user = item; turn.key = item.key }
    else turn.body.push(item)
  }
  return turns
}

function formatTime(ts?: number): string {
  const d = ts ? new Date(ts * 1000) : new Date()
  return d.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', hour12: false })
}

function formatElapsed(seconds: number): string {
  const value = Math.max(0, Math.floor(seconds))
  if (value < 60) return `${value}秒`
  return `${Math.floor(value / 60)}分${value % 60}秒`
}

/** 消息气泡内的附件缩略条：普通消息与补充消息共用。 */
function MessageAttachments({ items }: { items?: import('../types').ChatAttachmentRef[] }) {
  if (!items || items.length === 0) return null
  return (
    <div className="bubble__attachments">
      {items.map((att, index) => (
        <span className="msg-attach" key={`${att.path}-${index}`} title={att.path}>
          <Icon name={att.type === 'image' ? 'eye' : att.type === 'directory' ? 'folder' : 'file'} size={13} />
          <span className="msg-attach__name">{att.name || att.path.split(/[\\/]/).pop() || att.path}</span>
        </span>
      ))}
    </div>
  )
}

/**
 * 消息下方的操作栏：时间、复制，分支挂在本轮的答案上（与桌面端 message-meta 一致）。
 * minimal：过渡回复只留分支按钮，不显示时间/复制（两端都不是给人看的两行字）。
 * editBlocked：本轮已执行命令/改文件，编辑按钮置灰保留，点击给出提示。
 */
function MessageMeta({ item, canEdit, onEdit, canFork, onFork, minimal, speechEnabled, onSpeak }: {
  item: TimelineItem
  canEdit: boolean
  onEdit: (id: number, text: string) => void
  canFork?: boolean
  onFork?: (id: number) => void
  minimal?: boolean
  speechEnabled?: boolean
  onSpeak?: (text: string, key: string) => void
}) {
  const [copied, setCopied] = useState(false)
  const [speakState, setSpeakState] = useState<SpeakState>('idle')
  // 用消息 id（没有则退回文本）做 key：同一条消息只响应自己那条播报的状态。
  const speakKey = useMemo(() => `speak-${item.messageId ?? item.text}`, [item.messageId, item.text])
  useEffect(() => onSpeakingChange((key, state) => {
    if (key === speakKey) setSpeakState(state)
  }), [speakKey])
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(item.text)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1600)
    } catch { /* 剪贴板不可用时忽略 */ }
  }
  const speakBusy = speakState === 'loading' || speakState === 'speaking'
  return (
    <div className="message-meta">
      {!minimal && <time>{formatTime(item.createdAt)}</time>}
      {!minimal && (
        <button className="message-meta__btn" onClick={() => void copy()} title="复制内容" aria-label="复制内容">
          <Icon name={copied ? 'check' : 'copy'} size={13} />
          {copied && <span>已复制</span>}
        </button>
      )}
      {!minimal && speechEnabled && onSpeak && item.text && (
        <button
          className={`message-meta__btn message-meta__btn--speak ${speakBusy ? 'message-meta__btn--speak-active' : ''}`}
          onClick={() => { if (speakBusy) stopSpeaking(); else onSpeak(item.text, speakKey) }}
          title={speakBusy ? '停止播报' : '播报这条回复'}
          aria-label={speakBusy ? '停止播报' : '播报这条回复'}
        >
          <Icon name={speakBusy ? 'x' : 'volume'} size={13} />
          {speakState === 'loading' && <span>合成中…</span>}
          {speakState === 'speaking' && <span>停止</span>}
        </button>
      )}
      {canFork && item.messageId != null && (
        <button className="message-meta__btn" onClick={() => onFork?.(item.messageId!)} title="在新会话中分支" aria-label="在新会话中分支">
          <Icon name="fork" size={13} />
        </button>
      )}
      {canEdit && item.messageId != null && !item.supplement && (
        <button className="message-meta__btn" onClick={() => onEdit(item.messageId!, item.text)} title="编辑并重新发送" aria-label="编辑并重新发送">
          <Icon name="edit" size={13} />
        </button>
      )}
    </div>
  )
}

/** 单个工具步骤：展开后两端共用参数摘要和结果卡片。 */
function ToolStep({ item, rawResult }: { item: TimelineItem; rawResult?: string }) {
  const [open, setOpen] = useState(false)
  const display = toolDisplay(item.toolName)
  const failed = isToolFailed(item.code)
  const exitCode = exitCodeOf(item.result)
  const commandFailed = item.code === 'COMMAND_FAILED'
  const preview = argsPreview(item.toolName || '', item.args) || item.text
  const hasBody = Boolean(item.args || item.result)
  const status = toolStatus(item.code)

  return (
    <li className="step">
      <button className="step__head" onClick={() => hasBody && setOpen((v) => !v)} aria-expanded={open}>
        <span className={`step__icon ${failed ? 'step__icon--fail' : ''}`}>
          <Icon name={toolIcon(display.icon)} size={14} />
        </span>
        <span className={`step__name ${failed ? 'step__name--fail' : ''}`}>{display.label}</span>
        {item.loading && <span className="step__badge">执行中</span>}
        {status === 'cancelled' && <span className="step__badge step__badge--muted">已取消</span>}
        {commandFailed && (
          <span className="step__badge step__badge--warn">
            {exitCode !== null ? `退出码 ${exitCode}` : '退出码非零'}
          </span>
        )}
        {preview && <span className="step__preview">{preview}</span>}
        {hasBody && (
          <Icon name={open ? 'chevron-down' : 'chevron-right'} size={13} className="step__chevron" />
        )}
      </button>
      {open && hasBody && (
        <div className="step__body step__body--tool">
          <ToolDetails args={item.args} result={item.result} resultChars={item.resultChars} failed={failed} />
          {rawResult && <details className="compact-review__raw"><summary>原始返回</summary><pre>{rawResult}</pre></details>}
        </div>
      )}
    </li>
  )
}

function ThinkingStep({ item }: { item: TimelineItem }) {
  const [open, setOpen] = useState(false)
  return (
    <li className="step">
      <button className="step__head" onClick={() => setOpen((v) => !v)} aria-expanded={open}>
        <span className="step__icon"><Icon name="atom" size={14} /></span>
        <span className="step__name">{item.loading ? '正在思考' : '思考完成'}</span>
        <Icon name={open ? 'chevron-down' : 'chevron-right'} size={13} className="step__chevron" />
      </button>
      {open && item.text && <div className="step__body step__body--thinking"><pre className="step__pre step__pre--think">{item.text}</pre></div>}
    </li>
  )
}

/**
 * 连续过程折叠组（对齐桌面端 ProcessStepGroup）：一连串工具/思考合成一行
 * 「浏览网页 · 4 次操作」，点开才看每条步骤；遇到助手正文就断开另起一段。
 */
function StepGroup({ items }: { items: TimelineItem[] }) {
  const [open, setOpen] = useState(false)
  const stats = useMemo(() => summarize(items), [items])
  const inFlight = items.filter((it) => it.loading && it.kind === 'tool').length
  const activeThinking = items.some((it) => it.loading && it.kind === 'thinking')
  const activeAgent = [...items].reverse().find((it) => it.loading && it.kind === 'agent')
  const label = inFlight > 1
    ? `正在执行 ${inFlight} 个操作`
    : activeThinking ? '正在分析' : activeAgent ? agentActionLabel(activeAgent.agentType) : stats.summary || '已完成分析'
  const failures = stats.failures
  // 图标规则照桌面端 ProcessStepGroup：思考中 → Atom；否则看最后一个工具：
  // 命令 → Terminal，文件名含 file → FileText，其它工具 → Wrench，没有工具 → Atom。
  const groupIcon = (() => {
    if (activeThinking) return 'atom'
    const tool = [...items].reverse().find((it) => it.kind === 'tool')?.toolName
    if (!tool) return 'atom'
    if (tool === 'run_shell' || tool === 'manage_background_process') return 'terminal'
    return tool.includes('file') ? 'file' : 'wrench'
  })()

  return (
    <li className="step-group">
      <button className="step-group__head" onClick={() => setOpen((v) => !v)} aria-expanded={open}>
        <Icon name={groupIcon} size={14} className="step-group__icon" />
        <span className="step-group__label" title={label}>{label}</span>
        {failures > 0 && <span className="step-group__fail">{failures} 个失败</span>}
        <Icon name={open ? 'chevron-down' : 'chevron-right'} size={13} className="step__chevron" />
      </button>
      {open && (
        <ul className="process-group__steps">
          {items.map((step) => {
            if (step.kind === 'thinking') return <ThinkingStep key={step.key} item={step} />
            if (step.kind === 'agent') return <AgentStep key={step.key} item={step} />
            if (step.kind === 'error') return <li key={step.key} className="step step--error">{step.text}</li>
            if (step.kind === 'status') return <li key={step.key} className="step step--status">{step.text}</li>
            return <ToolStep key={step.key} item={step} />
          })}
        </ul>
      )}
    </li>
  )
}

/** 一轮 body 按补充切成段：连续普通项一段、补充单独一段（桌面端 segmentTurn）。 */
interface BodySegment {
  key: string
  supplement?: TimelineItem
  items?: TimelineItem[]
}
function segmentTurnBody(items: TimelineItem[]): BodySegment[] {
  const segments: BodySegment[] = []
  let pending: TimelineItem[] = []
  for (const item of items) {
    if (item.kind === 'user' && item.supplement) {
      if (pending.length) { segments.push({ key: pending[0].key, items: pending }); pending = [] }
      segments.push({ key: item.key, supplement: item })
    } else {
      pending.push(item)
    }
  }
  if (pending.length) segments.push({ key: pending[0].key, items: pending })
  return segments
}

interface Unit {
  key: string
  supplement?: TimelineItem
  process?: TimelineItem[]
  answer?: TimelineItem
  afterSupplement: boolean
}
/** 段末条 assistant 抽为答案、其余为过程（桌面端 buildTurnUnits）。 */
function buildUnits(segments: BodySegment[]): Unit[] {
  const units: Unit[] = []
  let seen = false
  segments.forEach((seg) => {
    if (seg.supplement) {
      units.push({ key: seg.key, supplement: seg.supplement, afterSupplement: false })
      seen = true
      return
    }
    const items = (seg.items || []).filter((it) => it.kind !== 'error')
    const last = items[items.length - 1]
    const answer = last?.kind === 'assistant' ? last : undefined
    units.push({
      key: seg.key,
      process: answer ? items.slice(0, -1) : items,
      answer,
      afterSupplement: seen,
    })
  })
  return units
}

/** 把过程按 assistant 切成段：连续步骤成一段、assistant 过渡消息单独（桌面端 groupTimeline）。 */
function groupTimeline(items: TimelineItem[]): Array<{ key: string; message?: TimelineItem; steps?: TimelineItem[] }> {
  const segments: Array<{ key: string; message?: TimelineItem; steps?: TimelineItem[] }> = []
  let pending: TimelineItem[] = []
  const flush = () => { if (pending.length) { segments.push({ key: pending[0].key, steps: pending }); pending = [] } }
  for (const item of items) {
    if (item.kind === 'assistant' || item.kind === 'compaction') { flush(); segments.push({ key: item.key, message: item }) }
    else pending.push(item)
  }
  flush()
  return segments
}

function renderCompactionStep(step: CompactionStep) {
  if (step.kind === 'tool') {
    const formatted = step.result ? formatCompactionResult(step.result.content) : undefined
    return <ul className="compact-review__native-steps"><ToolStep item={{
      key: String(step.message.id), kind: 'tool', label: '', text: '', toolName: step.message.tool_name,
      args: step.message.tool_args == null ? undefined : JSON.stringify(step.message.tool_args),
      result: formatted?.text, code: step.result?.code, loading: step.message.loading,
    }} rawResult={formatted?.raw} /></ul>
  }
  if (step.kind === 'thinking') return <ul className="compact-review__native-steps"><ThinkingStep item={{ key: String(step.message.id), kind: 'thinking', label: '', text: step.message.content, loading: step.message.loading }} /></ul>
  return <div className="timeline-message"><MarkdownContent content={step.message.content} /></div>
}

function CompactionEvent(props: CompactionViewProps) {
  return <SharedCompactionEvent {...props} renderStep={renderCompactionStep} isToolFailed={isToolFailed} />
}

/** 子 agent 状态点与文案，与桌面端 SubAgentCard 一致。 */
function agentState(status?: string, loading?: boolean): { label: string; cls: string } {
  if (loading || status === 'active') return { label: '运行中', cls: 'active' }
  if (status === 'success' || status === 'completed') return { label: '已完成', cls: 'completed' }
  if (status === 'stopped') return { label: '已停止', cls: 'stopped' }
  return { label: '执行失败', cls: 'error' }
}

/** 子 agent 卡片：折叠成一行（图标 + 名字 + 状态点 + 任务两行截取），展开看子步骤与结论。 */
function AgentStep({ item }: { item: TimelineItem }) {
  const [open, setOpen] = useState(false)
  const state = agentState(item.agentStatus, item.loading)
  const children = item.agentChildren || []
  const hasDetails = children.length > 0 || Boolean(item.agentFinalText)
  const failures = summarize(children).failures

  return (
    <li className={`agent-card agent-card--${state.cls} ${open ? 'agent-card--open' : ''}`}>
      <button className="agent-card__head" onClick={() => hasDetails && setOpen((v) => !v)} aria-expanded={open}>
        <span className="agent-card__icon"><Icon name="agent" size={14} /></span>
        <span className="agent-card__main">
          <span className="agent-card__heading">
            <span className="agent-card__name">{item.label}</span>
            <span className={`agent-card__status agent-card__status--${state.cls}`}>{state.label}</span>
            {failures > 0 && <span className="agent-card__fail">{failures} 个工具失败</span>}
          </span>
          {item.agentTask && <span className="agent-card__task">{item.agentTask}</span>}
        </span>
        {hasDetails && <Icon name={open ? 'chevron-down' : 'chevron-right'} size={14} className="agent-card__chevron" />}
      </button>
      {open && hasDetails && (
        <div className="agent-card__body">
          {children.map((child) => {
            if (child.kind === 'compaction') return <CompactionEvent key={child.key} compaction={child.compaction!} load={getCompaction} />
            if (child.kind === 'agent') return <AgentStep key={child.key} item={child} />
            if (child.kind === 'thinking') return <ThinkingStep key={child.key} item={child} />
            if (child.kind === 'assistant') {
              return <div key={child.key} className="agent-card__final"><MarkdownContent content={child.text} /></div>
            }
            return <ToolStep key={child.key} item={child} />
          })}
          {item.agentFinalText && <div className="agent-card__final"><MarkdownContent content={item.agentFinalText} /></div>}
        </div>
      )}
    </li>
  )
}

/** 一轮过程：顶部一个状态头（状态 → 用时 → N 个步骤 → 摘要），下面按时间线列步骤。 */
function TurnBlock({ turn, phase, canEdit, onEdit, isLast, onFork, onRetry, runs, hasPendingInput, speechEnabled, onSpeak }: {
  turn: Turn; phase: string; canEdit: boolean; onEdit: (id: number, text: string) => void
  isLast: boolean; onFork: (id: number) => void; onRetry: () => void
  /** 会话下所有 run 的权威终态；轮次状态据此渲染（与桌面端同一套口径）。 */
  runs?: RunInfo[]
  /** 当前会话有等待填写的表单：任务正常暂停在 request_user_input，不是异常中断。 */
  hasPendingInput?: boolean
  speechEnabled?: boolean; onSpeak?: (text: string, key: string) => void
}) {
  // Execution state comes exclusively from the server run.
  const runStatus = runStatusOf(runs, turn.user?.runId)
  const running = runStatus?.status === 'running'
  const settled = ['completed', 'cancelled', 'error'].includes(runStatus?.status || '')

  const segments = useMemo(() => segmentTurnBody(turn.body), [turn.body])
  const units = useMemo(() => buildUnits(segments), [segments, running])
  const compactions = useMemo(() => units.flatMap(unit => unit.process || []).flatMap(item => item.compaction ? [item.compaction] : []), [units])
  const processItems = units.flatMap((u) => u.process || []).filter((it) => isProcess(it.kind))
  const steps = processItems.filter((it) => it.kind !== 'error' && it.kind !== 'status')
  const totalSteps = steps.length
  const failures = summarize(steps).failures
  const supplementCount = units.filter((u) => u.supplement).length
  const errorText = turn.body.filter((it) => it.kind === 'error').map((it) => it.text).join('\n').trim()

  // 是否以最终答复结尾：末尾是有内容、非错误的助手正文。停在工具调用/结果、
  // 失败、停止或半截文本的轮次都算未正常结束（与桌面端 endsWithAnswer 同一口径）。
  const bodyLast = turn.body[turn.body.length - 1]
  const endsWithAnswer = Boolean(bodyLast && bodyLast.kind === 'assistant' && !bodyLast.loading && bodyLast.text?.trim())
  // Form waiting and missing run data must never imply a failed execution.
  const waitingInput = Boolean(hasPendingInput) && isLast && !endsWithAnswer
  const presentation = runPresentation(runStatus)
  const canRetry = !running && isLast && !waitingInput && presentation.canRetry
  const state = presentation.label
  // 编辑条件与桌面端 ChatPanel 完全一致：最后一轮、非运行中、且整轮工具都在只读白名单内。
  // 否则“编辑重发”会把写文件/执行命令等已产生的副作用再跑一遍。
  const turnTools = turn.body.filter((it) => it.kind === 'tool')
  const hasSideEffect = turnTools.some((it) => !RETRYABLE_TOOLS.has(it.toolName || ''))
  const editable = canEdit && !running && isLast && !!turn.user?.messageId && !hasSideEffect
  // 分支只受本轮是否在运行影响：历史轮照常可分支（与桌面端 canFork=!active 一致）。
  const forkable = !running
  // 与桌面端 TurnProcess 一致：只有 run 权威终态为 completed 才默认收起；
  // 运行中、停止、失败都保持展开，让用户一眼看到发生了什么，用户仍可手动切换。
  const [expanded, setExpanded] = useState(() => runStatus?.status !== 'completed')
  // run 状态可能异步落定（挂载时 running/null，之后 completed）：只在刚变成 completed 时自动收起一次，
  // 之后用户手动展开不再被强制收回。
  const prevRunStatus = useRef(runStatus?.status)
  useEffect(() => {
    if (runStatus?.status === 'completed' && prevRunStatus.current !== 'completed') setExpanded(false)
    prevRunStatus.current = runStatus?.status
  }, [runStatus?.status])

  // 用时：本轮用户消息时间 → 最后一个有时间的项；运行中算到当前秒。
  const [now, setNow] = useState(() => Date.now() / 1000)
  useEffect(() => {
    if (!running || !turn.user?.createdAt) return
    const timer = window.setInterval(() => setNow(Date.now() / 1000), 1000)
    return () => window.clearInterval(timer)
  }, [running, turn.user?.createdAt])
  const start = turn.user?.createdAt
  const withTime = [...turn.body].reverse().find((it) => it.createdAt)
  const end = running ? now : withTime?.createdAt ?? start
  const elapsed = start && end ? formatElapsed(end - start) : ''

  return (
    <div className="chat-turn">
      {turn.user && (
        <div className="bubble bubble--user">
          <div className="bubble__surface">
            {turn.user.text && <div className="bubble__text">{turn.user.text}</div>}
            <MessageAttachments items={turn.user.attachments} />
          </div>
          <MessageMeta item={turn.user} canEdit={editable} onEdit={onEdit} />
        </div>
      )}

      {/* 一个轮次一个状态头：状态 → 用时 → 总步骤数（含补充后）→ 补充数。 */}
      {(totalSteps > 0 || errorText || compactions.length > 0) && (
        <div className="process-group">
          <div className="compact-process-heading">
          <button className="process-group__summary" onClick={() => setExpanded((v) => !v)} aria-expanded={expanded}>
            {(state || compactions.length > 0) && <span className="process-group__state">{!runStatus && totalSteps === 0 && compactions.length > 0 ? '上下文整理' : state}</span>}
            {elapsed && <span className="process-group__meta">用时 {elapsed}</span>}
            {totalSteps > 0 && <span className="process-group__meta">{totalSteps} 个步骤</span>}
            {supplementCount > 0 && <span className="process-group__meta">{supplementCount} 条补充</span>}
            {failures > 0 && <span className="process-group__fail">{failures} 个失败</span>}
            <Icon name="chevron-down" size={15}
              className={`process-group__chevron ${expanded ? 'process-group__chevron--open' : ''}`} />
          </button>
          {compactions.length > 0 && <CompactionEvent compaction={compactions[compactions.length - 1]} history={compactions} variant="trigger" load={getCompaction} />}
          </div>
        </div>
      )}

      {/* 过程与补充跟随折叠；最终答复常驻显示（与桌面端一致：折叠只收起过程，不收起答复）。 */}
      {units.map((unit, unitIdx) => {
        if (unit.supplement) {
          if (!expanded) return null
          return (
            <div key={unit.key} className="turn-supplement">
              <div className="bubble bubble--user bubble--supplement">
                <span className="bubble__tag">补充</span>
                <div className="bubble__surface">
                  {unit.supplement.text && <div className="bubble__text">{unit.supplement.text}</div>}
                  <MessageAttachments items={unit.supplement.attachments} />
                </div>
              </div>
            </div>
          )
        }
        const timeline = groupTimeline(unit.process || [])
        return (
          <Fragment key={unit.key}>
            {expanded && unit.afterSupplement && (unit.process || []).length > 0 && (
              <div className="process-group__caption">补充后 · {unit.process!.filter((it) => isProcess(it.kind) && it.kind !== 'error' && it.kind !== 'status').length} 个步骤</div>
            )}
            {expanded && timeline.map((seg) => seg.message
              ? seg.message.kind === 'compaction'
                ? <CompactionEvent key={seg.message.key} compaction={seg.message.compaction!} load={getCompaction} />
                : <div key={seg.message.key} className="timeline-message"><MarkdownContent content={seg.message.text} /></div>
              : <StepGroup key={seg.key} items={seg.steps!} />)}
            {unit.answer && (
              <div className="bubble bubble--assistant">
                {unit.answer.text ? <MarkdownContent content={unit.answer.text} /> : phase === 'streaming' ? <span className="typing-dot">正在生成…</span> : null}
                {settled && !unit.answer.loading && unit.answer.text && (
                  <MessageMeta
                    item={unit.answer}
                    canEdit={false}
                    onEdit={onEdit}
                    speechEnabled={speechEnabled}
                    onSpeak={onSpeak}
                    // 分支挂在模型回复下面（与桌面端 TurnProcess 把 canFork 传给 answer 一致）。
                    canFork={forkable}
                    onFork={onFork}
                    // 中间过渡回复只留分支，时间/复制只给本轮最终回答。
                    minimal={unitIdx !== units.length - 1}
                  />
                )}
              </div>
            )}
          </Fragment>
        )
      })}

      {/* 未正常结束的最后一轮：重试放在本轮末尾（步骤与答复之后）。
          等待填写是正常态，只给信息提示；不再显示“会话正在电脑端运行”。 */}
      {(canRetry || (waitingInput && !endsWithAnswer)) && (
        <div className={`turn-error ${waitingInput ? 'turn-error--info' : ''}`} role="status">
          <span className="turn-error__text">
            {waitingInput
              ? '等待填写表单，完成后任务会继续'
              : errorText || (runStatus?.status === 'cancelled' ? '任务已停止，可以继续。' : '这一轮没有正常结束，可以重试继续。')}
          </span>
          {canRetry && (
            <button type="button" className="turn-error__retry" onClick={onRetry}>{runStatus?.status === 'cancelled' ? '继续' : '重试'}</button>
          )}
        </div>
      )}
    </div>
  )
}

interface TimelineProps {
  items: TimelineItem[]
  phase: string
  busy: boolean
  /** 会话下所有 run 的权威终态，轮次状态据此渲染。 */
  runs?: RunInfo[]
  /** 当前会话有等待填写的表单：正常暂停，不是失败。 */
  hasPendingInput?: boolean
  onEdit?: (messageId: number, text: string) => void
  onFork?: (messageId: number) => void
  onRetry?: () => void
  speechEnabled?: boolean
  onSpeak?: (text: string, key: string) => void
}

export function Timeline({ items, phase, busy, runs, hasPendingInput, onEdit, onFork, onRetry, speechEnabled, onSpeak }: TimelineProps) {
  const turns = useMemo(() => groupTurns(items), [items])
  // 只有最后一轮的助手答复才带复制/时间，中间过渡正文只在展开区域按正文渲染。
  const canEdit = !busy && Boolean(onEdit)
  return <>{turns.map((turn, idx) => (
    <TurnBlock key={turn.key} turn={turn} phase={phase} canEdit={canEdit} onEdit={onEdit!}
      isLast={idx === turns.length - 1} onFork={onFork!} onRetry={onRetry || (() => {})}
      runs={runs} hasPendingInput={hasPendingInput}
      speechEnabled={speechEnabled} onSpeak={onSpeak} />
  ))}</>
}


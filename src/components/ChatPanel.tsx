import { Fragment, memo, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { ArrowDown, Atom, ChevronDown, FileText, LoaderCircle, MessagesSquare, Terminal, Wrench } from 'lucide-react'
import { useChatStore } from '@/stores/chatStore'
import { useSessionStore } from '@/stores/sessionStore'
import { useUIStore } from '@/stores/uiStore'
import { useNewSessionDraftStore } from '@/stores/newSessionDraftStore'
import type { ChatBubble as ChatBubbleType } from '@/types'
import ChatBubble, { CompactionEvent, ToolActionLabel, countToolFailures, extensionOperation } from './ChatBubble'
import ChangeReview from './ChangeReview'
import InteractionForms from './InteractionForms'
import InputBar from './InputBar'
import BrowserControlNotice from './BrowserControlNotice'
import TaskNotice from './TaskNotice'
import * as api from '@/services/api'
import { runStatusForMessage, type RunInfo } from '@/stores/chatStore'
import { runPresentation } from '../../shared/runPresentation'
import { agentActionLabel } from '../../shared/agentDisplay'
import type { SyncCompaction } from '../../shared/sessionSync'
import { formatTurnTime, formatFullTime } from '@/utils/timeLabel'

// 已有会话内的上下文整理过程，暂时隐藏旧的底部提示。
const SHOW_LEGACY_COMPACTION_STATUS = false

const RETRYABLE_TOOLS = new Set([
  'read_file',
  'read_image',
  'list_files',
  'glob_files',
  'grep_files',
  'web_fetch',
  'read_memory',
  'read_skill',
  'read_builtin_doc', 'read_context_docs',
  'call_agent',
  'list_agents',
  'history_search',
  'read_conversation_turns',
  'read_call_records',
])

interface ChatTurn {
  id: number
  user?: ChatBubbleType
  items: ChatBubbleType[]
}

function groupIntoTurns(bubbles: ChatBubbleType[], previous: ChatTurn[] = []): ChatTurn[] {
  const turns: ChatTurn[] = []
  const byRun = new Map<string, ChatTurn>()
  for (const bubble of bubbles) {
    const identity = bubble.run_id || `pending:${bubble.client_request_id || bubble.id}`
    let turn = byRun.get(identity)
    if (!turn) {
      turn = { id: bubble.id, items: [] }
      byRun.set(identity, turn)
      turns.push(turn)
    }
    if (bubble.role === 'user' && !bubble.supplement) { turn.user = bubble; turn.id = bubble.id }
    else turn.items.push(bubble)
  }

  // 补页和状态同步不应让所有历史轮次的 memo 失效。
  // 仅复用用户气泡、过程气泡都未变的轮次；被补全或流式更新的轮次仍正常更新。
  const previousById = new Map(previous.map((turn) => [turn.id, turn]))
  return turns.map((turn) => {
    const existing = previousById.get(turn.id)
    return existing
      && existing.user === turn.user
      && existing.items.length === turn.items.length
      && existing.items.every((item, index) => item === turn.items[index])
      ? existing : turn
  })
}

interface TurnSegment {
  id: number
  items?: ChatBubbleType[]
  supplement?: ChatBubbleType
}

/** 把一轮拆成过程段与补充气泡：补充始终独立可见，不被收进可折叠的执行过程里。 */
function segmentTurn(items: ChatBubbleType[]): TurnSegment[] {
  const segments: TurnSegment[] = []
  let pending: ChatBubbleType[] = []
  for (const item of items) {
    if (item.supplement) {
      if (pending.length) {
        segments.push({ id: pending[0].id, items: pending })
        pending = []
      }
      segments.push({ id: item.id, supplement: item })
      continue
    }
    pending.push(item)
  }
  if (pending.length) segments.push({ id: pending[0].id, items: pending })
  return segments
}

const TOOL_SUMMARIES: Record<string, string> = {
  run_shell: '执行命令',
  manage_background_process: '执行命令',
  read_file: '读取文件',
  read_image: '读取文件',
  write_file: '修改文件',
  edit_file: '修改文件',
  list_files: '检索文件',
  glob_files: '检索文件',
  grep_files: '检索文件',
  web_fetch: '浏览网页',
  call_agent: '调用子 Agent',
  list_agents: '查询子 Agent',
  install_skill: '管理技能',
  save_as_skill: '管理技能',
  read_skill: '读取技能',
  read_builtin_doc: '读取内置文档',
  read_context_docs: '读取交接资料',
  read_memory: '读取记忆',
  save_memory: '保存记忆',
  history_search: '检索历史',
  read_conversation_turns: '读取历史轮次',
  read_call_records: '读取调用记录',
  plan: '管理计划',
  extension_tools: '查询工具',
  wait: '等待',
  request_user_input: '请求用户填写',
  credentials: '管理密码',
}

function summarizeProcessSteps(items: ChatBubbleType[]) {
  const actions = new Map<string, number>()
  let total = 0
  for (const item of items) {
    if (item.role !== 'tool' && item.role !== 'sub_agent') continue
    const name = extensionOperation(item).name
    const label = item.role === 'sub_agent' ? agentActionLabel(item.content)
      : name.startsWith('browser.') ? '浏览网页'
      : TOOL_SUMMARIES[name] || '使用扩展工具'
    actions.set(label, (actions.get(label) || 0) + 1)
    total += 1
  }
  if (!total) return { summary: '已完成分析', detail: '已完成分析' }

  const labels = [...actions.keys()]
  const mainActions = labels.filter((label) => label !== '查询工具' && label !== '等待')
  const visible = mainActions.length ? mainActions : labels
  return {
    summary: `${visible.slice(0, 5).join('、')}${visible.length > 5 ? '等' : ''} · ${total} 次操作`,
    detail: [...actions].map(([label, count]) => `${label} ${count} 次`).join('、'),
  }
}

function formatElapsed(seconds: number): string {
  const value = Math.max(0, Math.floor(seconds))
  if (value < 60) return `${value}秒`
  const minutes = Math.floor(value / 60)
  return `${minutes}分${value % 60}秒`
}

function ProcessStepGroup({ items }: { items: ChatBubbleType[] }) {
  const [expanded, setExpanded] = useState(false)
  const current = [...items].reverse().find((item) => item.loading)
  const failures = countToolFailures(items)
  const completed = summarizeProcessSteps(items)
  // 同一轮模型请求下发的多个工具是一批：整批先建气泡再顺序执行，
  // 这里把“还剩几个没跑完”当成整批的状态，不让用户以为在陆续冒新工具。
  const inFlight = items.filter((item) => item.loading && item.role === 'tool')
  const batch = inFlight.length > 1
    ? `正在执行 ${inFlight.length} 个操作` : null
  const batchDetail = inFlight.map((item) => TOOL_SUMMARIES[extensionOperation(item).name] || extensionOperation(item).name)
  const activeItem = current?.role === 'sub_agent'
    ? [...(current.children || [])].reverse().find((item) => item.loading && (item.role === 'tool' || item.role === 'thinking')) || current
    : current
  const summary = batch || (activeItem
    ? activeItem.role === 'thinking' ? '正在分析'
      : current?.role === 'sub_agent' ? agentActionLabel(current.content)
      : TOOL_SUMMARIES[extensionOperation(activeItem).name] || '执行操作'
    : completed.summary)
  const tool = [...items].reverse().find((item) => item.role === 'tool')?.tool_name
  const Icon = activeItem?.role === 'thinking' ? Atom : activeItem?.role === 'sub_agent' ? Wrench
    : tool === 'run_shell' || tool === 'manage_background_process'
    ? Terminal : tool?.includes('file') ? FileText : tool ? Wrench : Atom

  return (
    <div className="process-step-group">
      <button className="process-step-group__summary" onClick={() => setExpanded(!expanded)} aria-expanded={expanded}>
        {activeItem?.role === 'tool' && !batch
          ? <ToolActionLabel bubble={activeItem} />
          : <><Icon size={15} strokeWidth={1.8} aria-hidden="true" /><span title={batch ? batchDetail.join('、') : activeItem ? summary : completed.detail}>{summary}</span></>}
        {failures > 0 && <span className="process-item__tool-status process-item__tool-failure">{failures} 个工具失败</span>}
        <ChevronDown className={`process-group__chevron ${expanded ? 'process-group__chevron--open' : ''}`} size={14} aria-hidden="true" />
      </button>
      {expanded && <div className="process-step-group__details">
        {items.map((item) => <ChatBubble key={item.id} bubble={item} showMeta={false} />)}
      </div>}
    </div>
  )
}

/** 子 agent 卡片已代表 call_agent 这次调用，时间线里不再重复它的工具项。 */
function withoutAgentCalls(items: ChatBubbleType[]): ChatBubbleType[] {
  const agentCallIds = new Set(items
    .filter((item) => item.role === 'sub_agent' && item.tool_call_id)
    .map((item) => item.tool_call_id))
  return items.filter((item) => !(
    item.role === 'tool' && item.tool_name === 'call_agent' &&
    item.tool_call_id && agentCallIds.has(item.tool_call_id)
  ))
}

/** 步骤数只算过程项，助手正文不算一步。 */
function countSteps(items: ChatBubbleType[]): number {
  return items.filter((item) => item.role !== 'assistant' && item.role !== 'compaction').length
}

/** 把一段过程按“连续步骤 / 单条消息”切开，时间线里消息单独成行。 */
function groupTimeline(items: ChatBubbleType[]) {
  const segments: Array<{ id: number; message?: ChatBubbleType; steps?: ChatBubbleType[] }> = []
  let pending: ChatBubbleType[] = []
  for (const item of items) {
    if (item.role === 'assistant' || item.role === 'compaction') {
      if (pending.length) {
        segments.push({ id: pending[0].id, steps: pending })
        pending = []
      }
      segments.push({ id: item.id, message: item })
    } else {
      pending.push(item)
    }
  }
  if (pending.length) segments.push({ id: pending[0].id, steps: pending })
  return segments
}

interface TurnUnit {
  id: number
  supplement?: ChatBubbleType
  process?: ChatBubbleType[]
  answer?: ChatBubbleType
  /** 这一轮执行失败的原因（已落库的 kind='error' 消息）。 */
  errorText?: string
  /** 这一段发生在补充之后，用小字标一句，避免误读成新的一轮。 */
  afterSupplement: boolean
}

function buildTurnUnits(segments: TurnSegment[]): TurnUnit[] {
  const units: TurnUnit[] = []
  let seenSupplement = false
  segments.forEach((segment) => {
    if (segment.supplement) {
      units.push({ id: segment.id, supplement: segment.supplement, afterSupplement: false })
      seenSupplement = true
      return
    }
    // 失败原因不是助手答复：单独作为错误提示，也不计步骤、不参与“最后一段是否答案”。
    const raw = withoutAgentCalls(segment.items || [])
    const errorText = raw.filter((item) => item.error).map((item) => item.content).join('\n').trim()
    const items = raw.filter((item) => !item.error)
    const last = items[items.length - 1]
    // 补充前的助手正文已经是完整回应，照常当答案显示；
    // 只有正在运行的最后一段默认把末条当流式输出处理。
    const answer = last?.role === 'assistant' ? last : undefined
    units.push({
      id: segment.id,
      process: answer ? items.slice(0, -1) : items,
      answer,
      errorText: errorText || undefined,
      afterSupplement: seenSupplement,
    })
  })
  return units
}

/**
 * 一轮对话只有一个状态标题：状态、用时、总步骤都按整轮算，
 * 补充只把这一轮切成几段过程，不再各自冒出第二个“已完成”。
 */
function TurnProcess({ segments, active, paused, runStatus, usage, startedAt, completedAt, canFork, onFork, canRetry, onRetry, showBrowserNotice }: {
  segments: TurnSegment[]
  active: boolean
  paused: boolean
  /** 该轮 run 的权威状态；尚未到达时展示同步中。 */
  runStatus: RunInfo | null
  usage?: import('@/types').UsageRecord
  startedAt?: number
  completedAt?: number
  canFork: boolean
  onFork: (messageId: number) => void
  canRetry: boolean
  showBrowserNotice: boolean
  onRetry: () => void
}) {
  // 过程默认收起，但只有后端 run 权威终态为 completed 才收：运行中、停止、失败都保持展开，
  // 让用户一眼看到发生了什么；用户仍可手动展开/收起。
  const [expanded, setExpanded] = useState(() => runStatus?.status !== 'completed')
  // run 状态可能是异步加载的（挂载时还是 running/null，之后才落定 completed）。
  // 只有「刚变成 completed」这一次自动收起；之后用户手动展开不再被强制收回。
  const prevRunStatus = useRef(runStatus?.status)
  useEffect(() => {
    if (runStatus?.status === 'completed' && prevRunStatus.current !== 'completed') setExpanded(false)
    prevRunStatus.current = runStatus?.status
  }, [runStatus?.status])
  const [now, setNow] = useState(() => Date.now() / 1000)

  // 只有 run 权威地仍在跑（或本端正在推流）时才每秒刷新用时；
  // 一旦 run 落定终态就定格，杜绝"已结束却一直按 now 累加"的假耗时。
  const runIsRunning = runStatus?.status === 'running'
  const ticking = active || runIsRunning
  useEffect(() => {
    if (!ticking) return
    const timer = window.setInterval(() => setNow(Date.now() / 1000), 1000)
    return () => window.clearInterval(timer)
  }, [ticking])

  // 这几个派生值原来是渲染期现算：整条时间线每次重渲染都要重新分组建轮、数步骤，
  // 滚一下导航高亮就全量算一遍。segments 来自 memo 化的轮次组件，引用稳定，可以直接缓住。
  const units = useMemo(() => buildTurnUnits(segments), [segments, active])
  const compactions = useMemo(() => units.flatMap(unit => unit.process || []).flatMap(item => item.compaction ? [item.compaction] : []), [units])
  const { steps, failures, errorText, supplements, hiddenMessages } = useMemo(() => {
    const processItems = units.flatMap((unit) => unit.process || [])
    return {
      hiddenMessages: units.flatMap(unit => unit.supplement ? [unit.supplement] : unit.process || [])
        .filter(item => item.role === 'assistant' || item.supplement)
        .map(item => item.message_id).join(' '),
      steps: countSteps(processItems),
      failures: countToolFailures(processItems),
      // 失败原因已落库，重载会话后也照样能标出“执行失败”。
      errorText: units.map((unit) => unit.errorText || '').filter(Boolean).join('\n'),
      // 补充属于这一轮的过程：折叠时跟步骤一起收起，标题上只留条数。
      supplements: units.filter((unit) => unit.supplement).length,
    }
  }, [units])
  // 用时严格取 run 权威时间戳（历史教训：绝不能用本地时间线拼用时，
  // 否则本端流残留/僵尸 run 会把“昨晚那条消息到现在”算成 693 分钟这种假耗时）。
  // - run running：started_at → now，动态刷新；
  // - run 有终态：started_at → finished_at，恒定；
  // - 历史数据无 run：回退到用户消息时间与末尾项时间。
  let elapsed: string | null = null
  if (runStatus) {
    // 有权威 run：只在开始时间有效时算；running 用 now，终态必须有 finished_at，
    // 否则宁可不显示，也绝不用本地时间拼出假耗时。
    if (runStatus.started_at) {
      const end = runIsRunning ? now : runStatus.finished_at
      if (end && end >= runStatus.started_at) {
        const duration = end - runStatus.started_at
        // 失活 run 兜底：内存里任务早已不在、库里却卡着 running 时，now-started_at
        // 会一路涨成几百分钟。超过一天视为失活，不再显示假耗时（后端终态才是权威）。
        if (!(runIsRunning && duration > 86400)) elapsed = formatElapsed(duration)
      }
    }
  } else if (startedAt && (active || completedAt)) {
    // 历史数据无 run：回退旧口径，仅本端推流中或未落定才用本地时间。
    const end = active ? now : completedAt
    if (end && end >= startedAt) elapsed = formatElapsed(end - startedAt)
  }
  const stateLabel = runPresentation(runStatus, paused).label
  const terminalNotice = !active && (canRetry || (runStatus?.status === 'error' && errorText)) ? (
    <TaskNotice text={errorText || (runStatus?.status === 'cancelled' ? '任务已停止，可以继续。' : '这一轮没有正常结束，可以重试继续。')}
      action={canRetry ? {
        label: runStatus?.status === 'cancelled' ? '继续' : '重试',
        onClick: onRetry,
        title: '沿本轮上下文继续执行未完成的任务',
      } : undefined} />
  ) : null

  return (
    <>
      {(steps > 0 || hiddenMessages || errorText || compactions.length > 0) && (
        <div className="process-group">
          <div className="compact-process-heading">
          <button className="process-group__summary" data-hidden-messages={expanded ? undefined : hiddenMessages}
            onClick={() => setExpanded(!expanded)} aria-expanded={expanded}>
            <span className="process-group__state">{!runStatus && steps === 0 && compactions.length > 0 ? '上下文整理' : stateLabel}</span>
            {elapsed && <span className="process-group__meta">用时 {elapsed}</span>}
            {steps > 0 && <span className="process-group__meta">{steps} 个步骤</span>}
            {supplements > 0 && <span className="process-group__meta">{supplements} 条补充</span>}
            {failures > 0 && <span className="process-item__tool-status process-item__tool-failure">{failures} 个工具失败</span>}
            <ChevronDown className={`process-group__chevron ${expanded ? 'process-group__chevron--open' : ''}`} size={14} aria-hidden="true" />
          </button>
          {compactions.length > 0 && <CompactionEvent compaction={compactions[compactions.length - 1]} history={compactions} variant="trigger" load={api.getCompaction} />}
          </div>
        </div>
      )}
      {units.map((unit) => {
        if (unit.supplement) {
          if (!expanded) return null
          return (
            <div className="turn-supplement" key={unit.id}>
              <ChatBubble bubble={unit.supplement} showMeta={false} />
            </div>
          )
        }
        return (
          <Fragment key={unit.id}>
            {expanded && (unit.process?.length || 0) > 0 && (
              <div className="process-group__timeline">
                {unit.afterSupplement && (
                  <div className="process-group__caption">补充后 · {countSteps(unit.process!)} 个步骤</div>
                )}
                {groupTimeline(unit.process!).map((segment) => segment.message
                  ? <ChatBubble key={segment.id} bubble={segment.message} showMeta={false} />
                  : <ProcessStepGroup
                      key={segment.id}
                      items={segment.steps!}
                    />)}
              </div>
            )}
            {unit.answer && (
              <ChatBubble
                bubble={unit.answer}
                usage={usage}
                canFork={canFork && Boolean(unit.answer.message_id)}
                onFork={() => unit.answer?.message_id && onFork(unit.answer.message_id)}
              />
            )}
          </Fragment>
        )
      })}
      {showBrowserNotice ? <BrowserControlNotice fallback={terminalNotice} /> : terminalNotice}
    </>
  )
}

interface TurnSectionProps {
  turn: ChatTurn
  active: boolean
  paused: boolean
  /** 该轮 run 的权威状态；尚未同步到时为空。 */
  runStatus: RunInfo | null
  /** 该轮的 token 用量（按用户消息 run_id 查得）。 */
  usage?: import('@/types').UsageRecord
  canEdit: boolean
  flash: boolean
  /** 最后一轮：只有它才能重试（接着本轮上下文继续请求）。 */
  isLastTurn: boolean
  change?: api.ChangeSummary
  sessionId: string
  registerTurn: (id: number, node: HTMLElement | null) => void
  onFork: (messageId: number) => void
  onEdit: (messageId: number, content: string) => void
  onRetry: () => void
}

/**
 * 单轮对话。memo 化后滚一下只重渲染导航/滚动按钮，
 * 不去重建几百个轮次的 DOM 与派生数据。
 */
const TurnSection = memo(function TurnSection({
  turn, active, paused, runStatus, usage, canEdit, flash, isLastTurn, change, sessionId, registerTurn, onFork, onEdit, onRetry,
}: TurnSectionProps) {
  const segments = useMemo(() => segmentTurn(turn.items), [turn.items])
  const lastItem = turn.items[turn.items.length - 1]
  const lastAnswer = useMemo(
    () => [...turn.items].reverse().find((item) => item.role === 'assistant' && !item.error && item.content.trim()),
    [turn.items],
  )
  // A pending message can precede its run event. Absence is not a failure.
  const canRetry = !active && isLastTurn && runPresentation(runStatus).canRetry

  return (
    <section
      className={`chat-turn ${flash ? 'chat-turn--flash' : ''}`}
      data-turn-id={turn.id}
      ref={(node) => registerTurn(turn.id, node)}
    >
      {turn.user && (
        <ChatBubble
          bubble={turn.user}
          canEdit={canEdit}
          onEdit={() => turn.user?.message_id && onEdit(turn.user.message_id, turn.user.content)}
        />
      )}
      <TurnProcess
        segments={segments}
        active={active}
        paused={paused && active}
        runStatus={runStatus}
        usage={usage}
        startedAt={turn.user?.created_at}
        completedAt={lastAnswer?.created_at || lastItem?.created_at}
        // 分支只受这一轮是否还在跑影响：历史轮次即使整会话仍在运行也照常给按钮。
        canFork={!active}
        onFork={onFork}
        canRetry={canRetry}
        showBrowserNotice={isLastTurn}
        onRetry={onRetry}
      />
      {turn.user?.message_id && change && <ChangeReview sessionId={sessionId} summary={change} />}
    </section>
  )
})

export default function ChatPanel() {
  const bubbles = useChatStore((state) => state.bubbles)
  const runs = useChatStore((state) => state.runs)
  const changesVersion = useChatStore((state) => state.changesVersion)
  const loading = useChatStore((state) => state.loading)
  const statusText = useChatStore((state) => state.statusText)
  const paused = useChatStore((state) => state.paused)
  const loadingOlderMessages = useChatStore((state) => state.loadingOlderMessages)
  const olderMessagesError = useChatStore((state) => state.olderMessagesError)
  const hasMoreMessages = useChatStore((state) => state.hasMoreMessages)
  const oldestMessageId = useChatStore((state) => state.oldestMessageId)
  const loadOlderMessages = useChatStore((state) => state.loadOlderMessages)
  const loadMessages = useChatStore((state) => state.loadMessages)
  const loadUntilMessage = useChatStore((state) => state.loadUntilMessage)
  const turnSummaries = useChatStore((state) => state.turnSummaries)
  const usageByRun = useChatStore((state) => state.usageByRun)
  const startEditing = useChatStore((state) => state.startEditing)
  const retryMessage = useChatStore((state) => state.retryMessage)
  const messageSessionId = useChatStore((state) => state.messageSessionId)
  const currentSessionId = useSessionStore((state) => state.currentSessionId)
  const draftActive = useNewSessionDraftStore((state) => state.active)
  const memorySourceTarget = useSessionStore((state) => state.memorySourceTarget)
  const clearMemorySourceTarget = useSessionStore((state) => state.clearMemorySourceTarget)
  const searchTarget = useUIStore((state) => state.searchTarget)
  const clearSearchTarget = useUIStore((state) => state.clearSearchTarget)
  const sessions = useSessionStore((state) => state.sessions)
  const switchSession = useSessionStore((state) => state.switchSession)
  const fetchSessions = useSessionStore((state) => state.fetchSessions)
  const showConfirm = useUIStore((state) => state.showConfirm)
  const showNotice = useUIStore((state) => state.showNotice)
  const scrollRef = useRef<HTMLDivElement>(null)
  const atBottomRef = useRef(true)
  const prependScrollRef = useRef<{ height: number; top: number; anchorId: number | null; anchorMessageId: number | null; anchorTop: number } | null>(null)
  const turnRefs = useRef(new Map<number, HTMLElement>())
  const turnNavRef = useRef<HTMLElement>(null)
  const [showScrollToBottom, setShowScrollToBottom] = useState(false)
  const [activeTurnId, setActiveTurnId] = useState<number | null>(null)
  // 跳转后闪一下目标轮次，否则列表很长时光靠滚到位看不出落在哪。
  const [flashTurnId, setFlashTurnId] = useState<number | null>(null)
  const flashTimer = useRef(0)
  const [changes, setChanges] = useState<Record<number, api.ChangeSummary>>({})
  const [hoveredTurn, setHoveredTurn] = useState<{
    text: string; top: number; left: number; timestamp?: number; content?: string
    compaction?: SyncCompaction; sessionId?: string
  } | null>(null)
  // 鼠标移到 tooltip 上时暂缓关闭，好让用户点“查看摘要”。
  const tooltipCloseTimer = useRef(0)
  const openTurnTooltip = (data: NonNullable<typeof hoveredTurn>) => {
    window.clearTimeout(tooltipCloseTimer.current)
    setHoveredTurn(data)
  }
  const closeTurnTooltip = () => {
    window.clearTimeout(tooltipCloseTimer.current)
    tooltipCloseTimer.current = window.setTimeout(() => setHoveredTurn(null), 260)
  }
  const previousTurns = useRef<ChatTurn[]>([])
  const turns = useMemo(() => groupIntoTurns(bubbles, previousTurns.current), [bubbles])
  useEffect(() => { previousTurns.current = turns }, [turns])
  // 每条压缩记录标记到 anchor_message_id 所在的那一轮。anchor 是压缩完成时的最新消息
  // （通常就是触发压缩那轮的用户消息），压缩气泡也正是插在 anchor+0.5 处，两者一致。
  // 注意不能用 source_until_message_id：那是被压缩覆盖的历史边界，落在更早的轮次上。
  // summary.id 与 anchor 都是后端 message_id，可直接比较；有取整容差以兼容边界落在
  // assistant 消息（其 id 略大于 user message_id）的情况。
  const compactionByTurn = useMemo(() => {
    const map = new Map<number, SyncCompaction>()
    const records = bubbles
      .filter((b) => b.role === 'compaction' && b.compaction)
      .map((b) => b.compaction!)
    if (records.length === 0 || turnSummaries.length === 0) return map
    const ordered = [...turnSummaries].sort((a, b) => a.id - b.id)
    for (const c of records) {
      // 优先精确匹配 anchor 所在轮；否则取 message_id <= anchor 的最近一轮。
      let target = ordered.find(s => s.id === c.anchor_message_id)?.id ?? null
      if (target == null) {
        for (const summary of ordered) {
          if (summary.id <= c.anchor_message_id) target = summary.id
          else break
        }
      }
      if (target != null && !map.has(target)) map.set(target, c)
    }
    return map
  }, [bubbles, turnSummaries])
  // 轮次集合的签名：流式输出时 bubbles 每帧都变，但轮次并没有增减，
  // 用它当依赖，重建观察器才不会跟着每个文字增量跑一遍。
  const turnKey = useMemo(() => turns.map((turn) => turn.id).join(','), [turns])
  // 每次 scroll 都全量 getBoundingClientRect 会强制同步布局，滚动直接掉帧；
  // 改成 rAF 内最多算一次，状态没变就不 setState，避免整个 ChatPanel 重渲染。
  const scrollFrame = useRef(0)
  const lastScrollMetrics = useRef({ bottom: true })

  useEffect(() => {
    setChanges({})
    if (!currentSessionId) return
    let current = true
    void api.loadChanges(currentSessionId).then(({ changes: reports }) => {
      if (current) setChanges(Object.fromEntries(reports.map((report) => [report.user_message_id, report])))
    }).catch(() => undefined)
    return () => { current = false }
  }, [currentSessionId, changesVersion])

  const scrollToBottom = (behavior: ScrollBehavior = 'smooth') => {
    const element = scrollRef.current
    if (!element) return
    atBottomRef.current = true
    setShowScrollToBottom(false)
    element.scrollTo({ top: element.scrollHeight, behavior })
  }

  // 切会话/跳转后高亮目标轮次几秒：滚动到位以后靠这个确认落在哪一轮。
  const flashTurn = (id: number) => {
    window.clearTimeout(flashTimer.current)
    setFlashTurnId(id)
    flashTimer.current = window.setTimeout(() => setFlashTurnId(null), 1600)
  }

  // 当前轮次改用 IntersectionObserver 维护：只在轮次跳进/跳出观察区时回调，
  // 不再在 scroll 里逐帧量全部轮次的布局（那样会强制同步布局）。
  useEffect(() => {
    const panel = scrollRef.current
    if (!panel || turns.length === 0) return
    // 观察区 = 面板顶部往下 100px 到底部。取最后一个与观察区相交的轮次：
    // 它上面的轮次已经整段滑出上边界，它下面的是还没读到的，和原来“最后一个跨过顶部线的轮次”一致。
    const intersecting = new Map<number, boolean>()
    const recompute = () => {
      let visible: number | null = null
      for (const turn of turns) {
        if (intersecting.get(turn.id)) visible = turn.user?.message_id ?? visible
      }
      // 全都滑到上方了（还没开始观察或已看完全部）：高亮落到最后一轮。
      if (visible === null) visible = turns[turns.length - 1].user?.message_id ?? null
      setActiveTurnId((current) => current === visible ? current : visible)
    }
    const observer = new IntersectionObserver((entries) => {
      for (const entry of entries) {
        const id = Number((entry.target as HTMLElement).dataset.turnId)
        if (!Number.isFinite(id)) continue
        intersecting.set(id, entry.isIntersecting)
      }
      recompute()
    }, { root: panel, rootMargin: '-100px 0px 0px 0px', threshold: 0 })
    for (const node of turnRefs.current.values()) observer.observe(node)
    return () => observer.disconnect()
  }, [turnKey])

  // 导航条高不过 60%，轮次一多内部就滚动，默认停在最前面（第 1 轮）。
  // 打开会话时正文停在最新一轮，导航也应该跟着露出高亮那一根，否则看起来像从头开始。
  useEffect(() => {
    const nav = turnNavRef.current
    if (!nav || activeTurnId === null) return
    const item = nav.querySelector<HTMLElement>(`[data-turn-id="${activeTurnId}"]`)
    if (!item) return
    const top = item.offsetTop
    const bottom = top + item.offsetHeight
    // 已经在可见范围里就不动，避免正文滚动时导航条自己抖。
    if (top >= nav.scrollTop && bottom <= nav.scrollTop + nav.clientHeight) return
    nav.scrollTop = Math.max(0, top - (nav.clientHeight - item.offsetHeight) / 2)
  }, [activeTurnId, turnSummaries])

  useEffect(() => {
    if (atBottomRef.current && scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight
    }
  }, [bubbles])

  // 发送新消息时无论之前停留在哪一轮，都回到底部查看最新回复。
  useEffect(() => {
    if (loading) scrollToBottom()
  }, [loading])

  // 切换会话并完成消息加载后，从底部开始浏览最新内容。
  useEffect(() => {
    if (!messageSessionId || messageSessionId !== currentSessionId) return
    if (memorySourceTarget?.sessionId === currentSessionId) return
    atBottomRef.current = true
    setShowScrollToBottom(false)
    requestAnimationFrame(() => scrollToBottom('auto'))
  }, [messageSessionId, currentSessionId, memorySourceTarget])

  useEffect(() => {
    if (!memorySourceTarget || memorySourceTarget.sessionId !== currentSessionId || messageSessionId !== currentSessionId) return
    let disposed = false
    void loadUntilMessage(currentSessionId, memorySourceTarget.messageId).then(() => {
      requestAnimationFrame(() => requestAnimationFrame(() => {
        if (disposed) return
        const loadedTurns = groupIntoTurns(useChatStore.getState().bubbles)
        const target = loadedTurns.find((turn) => [turn.user, ...turn.items].some((item) => item?.message_id === memorySourceTarget.messageId))
          || [...loadedTurns].reverse().find((turn) => (turn.user?.message_id || 0) <= memorySourceTarget.messageId)
        const node = target && turnRefs.current.get(target.id)
        if (node) {
          atBottomRef.current = false
          node.scrollIntoView({ behavior: 'smooth', block: 'start' })
          setActiveTurnId(target!.id)
        }
        clearMemorySourceTarget()
      }))
    }).catch(() => clearMemorySourceTarget())
    return () => { disposed = true }
  }, [memorySourceTarget, currentSessionId, messageSessionId, loadUntilMessage, clearMemorySourceTarget])

  // 搜索跳转：会话已由激活入口载入，这里只需翻到目标轮次并定位。
  useEffect(() => {
    if (!searchTarget || searchTarget.sessionId !== currentSessionId || messageSessionId !== currentSessionId) return
    let disposed = false
    const loadedTurns = () => groupIntoTurns(useChatStore.getState().bubbles)
    // 后端给的是命中消息所属轮次的用户消息 id，与 turnSummaries 同口径，能直接对上轮次。
    const targetId = searchTarget.messageId
    const run = async () => {
      let turn = loadedTurns().find((item) => item.user?.message_id === targetId)
      if (!turn) {
        await loadUntilMessage(currentSessionId, targetId)
        await new Promise<void>((resolve) => requestAnimationFrame(() => resolve()))
        if (disposed) return
        turn = loadedTurns().find((item) => item.user?.message_id === targetId)
      }
      const node = turn ? turnRefs.current.get(turn.id) : undefined
      if (turn && node) {
        atBottomRef.current = false
        // 命中那条消息可能在轮次中间，居中显示比贴顶更容易看到。
        node.scrollIntoView({ behavior: 'smooth', block: 'center' })
        setActiveTurnId(targetId)
        flashTurn(turn.id)
      }
      clearSearchTarget()
    }
    void run()
    return () => { disposed = true }
  }, [searchTarget, currentSessionId, messageSessionId, loadUntilMessage, clearSearchTarget])

  const requestOlderMessages = () => {
    if (!currentSessionId) return
    const element = scrollRef.current
    // pending 存在即表示上一页还没落定，避免重复发起把补偿基准覆盖掉。
    if (!element || prependScrollRef.current) return
    const panelTop = element.getBoundingClientRect().top
    let anchorId: number | null = null
    let anchorMessageId: number | null = null
    let anchorTop = 0
    for (const turn of turns) {
      const node = turnRefs.current.get(turn.id)
      if (!node) continue
      const rect = node.getBoundingClientRect()
      if (rect.bottom > panelTop) {
        anchorId = turn.id
        anchorMessageId = turn.user?.message_id ?? null
        anchorTop = rect.top
        break
      }
    }
    const pending = { height: element.scrollHeight, top: element.scrollTop, anchorId, anchorMessageId, anchorTop }
    prependScrollRef.current = pending
    const restore = () => {
      if (prependScrollRef.current !== pending) return
      prependScrollRef.current = null
      const panel = scrollRef.current
      if (!panel) return
      let anchor = pending.anchorId === null ? undefined : turnRefs.current.get(pending.anchorId)
      if (!anchor && pending.anchorMessageId !== null) {
        // 运行中的恢复轮询会重建气泡，id 可能变，按 message_id 重新找锚点。
        const match = groupIntoTurns(useChatStore.getState().bubbles)
          .find((turn) => turn.user?.message_id === pending.anchorMessageId)
        if (match) anchor = turnRefs.current.get(match.id)
      }
      if (anchor) {
        // 按锚点元素在视口里的位移补偿，插入多少就往下推多少。
        panel.scrollTop += anchor.getBoundingClientRect().top - pending.anchorTop
      } else {
        panel.scrollTop = pending.top + (panel.scrollHeight - pending.height)
      }
    }
    void loadOlderMessages(currentSessionId)
      .then((loaded) => {
        if (!loaded) {
          if (prependScrollRef.current === pending) prependScrollRef.current = null
          return
        }
        // 连续两帧等 React 把新历史提交到 DOM，再补偿位置；后台窗口 rAF 会暂停，用定时器兜底。
        requestAnimationFrame(() => requestAnimationFrame(restore))
        window.setTimeout(restore, 300)
      })
      .catch(() => {
        if (prependScrollRef.current === pending) prependScrollRef.current = null
      })
  }

  // 一页只有几轮，碰上短问答时内容可能还填不满视口：没有滚动条就没有 scroll 事件，
  // 用户上滑也加载不到更早消息。这里在每页渲染后量一次高度，填不满就接着补一页。
  // fillCursor 记下“这个位置已经补过”，补不出新消息就不再重试，避免空转拉同一个 before_id。
  const fillCursor = useRef('')
  useEffect(() => {
    const element = scrollRef.current
    if (!element || !currentSessionId) return
    // 面板还没布局（隐藏或切换中）时高度是 0，不能当成“填不满”而把全部历史拉下来。
    if (element.clientHeight === 0) return
    if (!hasMoreMessages || loadingOlderMessages || olderMessagesError) return
    if (prependScrollRef.current) return
    if (element.scrollHeight - element.clientHeight > 40) {
      fillCursor.current = ''
      return
    }
    const cursor = `${currentSessionId}:${oldestMessageId}`
    if (fillCursor.current === cursor) return
    // 等本轮 DOM 落定再量，避免读到上一页的高度。
    const frame = window.requestAnimationFrame(() => {
      const panel = scrollRef.current
      if (!panel || prependScrollRef.current) return
      if (panel.scrollHeight - panel.clientHeight > 40) return
      fillCursor.current = cursor
      requestOlderMessages()
    })
    return () => window.cancelAnimationFrame(frame)
  }, [turnKey, currentSessionId, hasMoreMessages, loadingOlderMessages, olderMessagesError, oldestMessageId])

  const handleScroll = () => {
    // scroll 事件一帧内可能触发多次，全部挤到下一帧算一次。
    if (scrollFrame.current) return
    scrollFrame.current = requestAnimationFrame(() => {
      scrollFrame.current = 0
      const element = scrollRef.current
      if (!element) return
      const bottom = element.scrollHeight - element.scrollTop - element.clientHeight < 30
      const previous = lastScrollMetrics.current
      lastScrollMetrics.current = { bottom }
      // 值没变就不 setState：向下滚时 bottom 始终为 false，不该每帧触发重渲染。
      if (bottom !== previous.bottom) setShowScrollToBottom(!bottom)
      atBottomRef.current = bottom
      if (
        element.scrollTop < 80
        && hasMoreMessages
        && !loadingOlderMessages
        && !olderMessagesError
        && currentSessionId
      ) {
        requestOlderMessages()
      }
    })
  }

  useEffect(() => () => {
    if (scrollFrame.current) cancelAnimationFrame(scrollFrame.current)
  }, [])

  const currentSession = sessions.find((session) => session.id === currentSessionId)

  const showTurnTooltip = (
    event: { currentTarget: HTMLButtonElement },
    label: string,
    timestamp?: number,
    compaction?: SyncCompaction,
    content?: string,
  ) => {
    const shell = event.currentTarget.closest('.chat-scroll-shell')
    if (!shell) return
    const buttonRect = event.currentTarget.getBoundingClientRect()
    const shellRect = shell.getBoundingClientRect()
    openTurnTooltip({
      text: label,
      top: buttonRect.top - shellRect.top + buttonRect.height / 2,
      left: buttonRect.right - shellRect.left + 10,
      timestamp,
      content,
      compaction,
      sessionId: currentSessionId || undefined,
    })
  }

  const requestFork = useCallback((messageId: number) => {
    if (!currentSessionId) return
    showConfirm({
      message: '请确认是否从这里创建新会话？',
      confirmText: '新建分支',
      onConfirm: () => {
        void (async () => {
          try {
            const created = await api.forkSession(currentSessionId, messageId)
            await fetchSessions()
            switchSession(created.id)
            await loadMessages(created.id)
          } catch (error) {
            showNotice(error instanceof Error && error.message ? error.message : '新建分支会话失败', 'error')
          }
        })()
      },
    })
  }, [currentSessionId, showConfirm, fetchSessions, switchSession, loadMessages, showNotice])

  // 轮次节点注册函数必须引用稳定：它是 TurnSection 的 props，换新引用会让 memo 失效。
  const registerTurn = useCallback((id: number, node: HTMLElement | null) => {
    if (node) turnRefs.current.set(id, node)
    else turnRefs.current.delete(id)
  }, [])

  // 同理：startEditing 要拼会话 id，不能把原函数直接透给 memo 化的轮次。
  const editTurn = useCallback((messageId: number, content: string) => {
    if (currentSessionId) startEditing(currentSessionId, messageId, content)
  }, [currentSessionId, startEditing])

  // 重试也包一层保住引用稳定：它会直接透传给 memo 化的每一轮。
  const retryLastTurn = useCallback(() => {
    if (currentSessionId) void retryMessage(currentSessionId).catch(() => undefined)
  }, [currentSessionId, retryMessage])

  const jumpToTurn = async (messageId: number) => {
    if (!currentSessionId) return
    // 导航条上的 id 是用户消息的 message_id，而 turnRefs 用气泡内部 id 作键，
    // 必须先按 message_id 找到对应轮次，再用它的内部 id 取节点。
    const findTurn = () => groupIntoTurns(useChatStore.getState().bubbles)
      .find((turn) => turn.user?.message_id === messageId)
    let turn = findTurn()
    if (!turn) {
      await loadUntilMessage(currentSessionId, messageId)
      await new Promise<void>((resolve) => requestAnimationFrame(() => resolve()))
      turn = findTurn()
    }
    const node = turn ? turnRefs.current.get(turn.id) : undefined
    if (!node) return
    atBottomRef.current = false
    node.scrollIntoView({ behavior: 'smooth', block: 'start' })
    setActiveTurnId(messageId)
    flashTurn(turn!.id)
  }

  return (
    <div className="chat-area">
      <div className="chat-header">
        <MessagesSquare className="chat-header__icon" size={16} strokeWidth={1.8} aria-hidden="true" />
        <span className="chat-header__title" title={draftActive ? '新会话' : currentSession?.title || 'Selp Agent'}>
          {draftActive ? '新会话' : currentSession?.title || 'Selp Agent'}
        </span>
      </div>

      <div className="chat-scroll-shell">
        {turnSummaries.length > 1 && (
          <nav className="chat-turn-nav" aria-label="会话轮次导航" ref={turnNavRef}>
            {turnSummaries.map((summary, index) => {
              const compaction = compactionByTurn.get(summary.id)
              const label = `第 ${index + 1} 轮`
              return (
                <button
                  key={summary.id}
                  data-turn-id={summary.id}
                  className={`chat-turn-nav__item ${activeTurnId === summary.id ? 'chat-turn-nav__item--active' : ''} ${compaction ? 'chat-turn-nav__item--compacted' : ''}`}
                  onClick={() => void jumpToTurn(summary.id)}
                  onMouseEnter={(event) => showTurnTooltip(event, label, summary.created_at, compaction, summary.content)}
                  onFocus={(event) => showTurnTooltip(event, label, summary.created_at, compaction, summary.content)}
                  onMouseLeave={closeTurnTooltip}
                  onBlur={closeTurnTooltip}
                  aria-label={`${label}${summary.content ? `：${summary.content}` : ''}${compaction ? '（本轮有上下文整理）' : ''}`}
                >
                  <span aria-hidden="true" />
                </button>
              )
            })}
          </nav>
        )}

        {hoveredTurn && (
          <div
            className="chat-turn-tooltip"
            style={{ top: hoveredTurn.top, left: hoveredTurn.left }}
            role="status"
            onMouseEnter={() => window.clearTimeout(tooltipCloseTimer.current)}
            onMouseLeave={closeTurnTooltip}
          >
            <div className="chat-turn-tooltip__head">
              <span className="chat-turn-tooltip__text">{hoveredTurn.text}</span>
              {hoveredTurn.timestamp != null && (
                <span
                  className="chat-turn-tooltip__time"
                  title={formatFullTime(hoveredTurn.timestamp)}
                >{formatTurnTime(hoveredTurn.timestamp)}</span>
              )}
            </div>
            {hoveredTurn.content && (
              <div className="chat-turn-tooltip__content" title={hoveredTurn.content}>{hoveredTurn.content}</div>
            )}
            {hoveredTurn.compaction && hoveredTurn.sessionId && (
              <CompactionEvent
                compaction={hoveredTurn.compaction}
                history={[hoveredTurn.compaction]}
                variant="trigger"
                load={api.getCompaction}
              />
            )}
          </div>
        )}

        <div className="chat-panel" ref={scrollRef} onScroll={handleScroll}>
          {turns.length === 0 && !loading && <div className="chat-empty">
            <div className="chat-empty__mark"><MessagesSquare size={25} strokeWidth={1.7} /></div>
            <h2>开始一段新对话</h2>
            <p>{draftActive ? '选择项目并发送第一条消息后，才会创建会话。' : '在下方输入问题，或添加文件与图片。'}</p>
          </div>}
          {loadingOlderMessages && <div className="chat-history-loading">正在加载更早消息...</div>}
          {!loadingOlderMessages && olderMessagesError && hasMoreMessages && (
            <div className="chat-history-error" role="status">
              <span>更早消息加载失败</span>
              <button type="button" onClick={requestOlderMessages}>重试</button>
            </div>
          )}
          <div className="chat-thread">
            {turns.map((turn, index) => {
              const active = runStatusForMessage(runs, turn.user?.run_id)?.status === 'running'
              const canEdit = Boolean(
                turn.user?.message_id
                && !loading
                && index === turns.length - 1
                && turn.items.every((item) => (
                  item.role !== 'tool' || RETRYABLE_TOOLS.has(item.tool_name || '')
                )),
              )

              const lastTurn = index === turns.length - 1
              // 只使用本轮 run 的状态；尚未同步到时不推断失败。
              const runStatus = runStatusForMessage(runs, turn.user?.run_id)
              return (
                <TurnSection
                  key={turn.id}
                  turn={turn}
                  active={active}
                  paused={paused}
                  runStatus={runStatus}
                  usage={turn.user?.run_id ? usageByRun[turn.user.run_id] : undefined}
                  canEdit={canEdit}
                  flash={flashTurnId === turn.id}
                  isLastTurn={lastTurn}
                  change={turn.user?.message_id ? changes[turn.user.message_id] : undefined}
                  sessionId={currentSessionId}
                  registerTurn={registerTurn}
                  onFork={requestFork}
                  onEdit={editTurn}
                  onRetry={retryLastTurn}
                />
              )
            })}
          </div>
        </div>

        {showScrollToBottom && (
          <button
            className="chat-scroll-bottom"
            onClick={() => scrollToBottom()}
            title="回到底部"
            aria-label="回到底部"
          >
            <ArrowDown size={18} strokeWidth={1.8} />
          </button>
        )}
      </div>

      {SHOW_LEGACY_COMPACTION_STATUS && statusText === '上下文压缩中' && (
        <div className="chat-compression-status" role="status" aria-live="polite">
          <LoaderCircle className="chat-compression-status__spinner" size={15} strokeWidth={2} />
          <span>上下文压缩中</span>
        </div>
      )}
      <InteractionForms />
      <InputBar />
    </div>
  )
}

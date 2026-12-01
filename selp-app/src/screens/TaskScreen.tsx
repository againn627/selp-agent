import { useEffect, useRef, useState } from 'react'
import type { ActiveModel, Project, Provider, Session } from '../types'
import type { useTask } from '../useTask'
import { Icon } from '../icons'
import { Timeline } from '../components/Timeline'
import { ModelChip, ModelSheet } from '../components/ModelPicker'
import { ActionSheet, ConfirmSheet, Sheet, type ActionItem } from '../components/Sheet'
import InteractionForm from '../components/InteractionForm'
import { useAttachmentTools } from '../components/AttachmentBar'
import type { ChatAttachment } from '../attachments'
import { speakText as playSpeech } from '../speech'
import { loadDraft, saveDraft, clearDraft } from '../sessionCache'

export type TaskSessionAction = 'rename' | 'archive' | 'delete'

/** 思考档位文案与顺序完全照桌面端 ReasoningControl / InputBar。 */
const EFFORT_LABELS: Record<string, string> = {
  minimal: '极低', low: '低', medium: '中', high: '高', xhigh: '极高', max: '最高',
}
const EFFORT_ORDER = ['minimal', 'low', 'medium', 'high', 'xhigh', 'max']

/** 当前模型可选的思考档位：CodeBuddy 用目录里的 supportedEfforts，DeepSeek 三档，其它全档。 */
function offeredEfforts(
  providers: Provider[], activeModel: ActiveModel | null, effort: string,
): string[] {
  const provider = providers.find((p) => p.id === activeModel?.provider_id)
  const model = provider?.models?.find((m) => m.id === activeModel?.model_id)
  const isDeepSeek = provider?.type === 'openai'
    && /deepseek/i.test(`${provider?.base_url ?? ''} ${activeModel?.model_id ?? ''}`)
  const offered = provider?.type === 'codebuddy'
    ? model?.reasoning?.supportedEfforts || ['high']
    : isDeepSeek ? ['low', 'high', 'max'] : EFFORT_ORDER
  return [...new Set([...offered, effort])]
    .filter((level) => !['default', 'none', 'off'].includes(level))
    .sort((a, b) => (EFFORT_ORDER.indexOf(a) < 0 ? 99 : EFFORT_ORDER.indexOf(a))
      - (EFFORT_ORDER.indexOf(b) < 0 ? 99 : EFFORT_ORDER.indexOf(b)))
}

/** 会话统计栏：与桌面端 ComposerStats 同一口径（轮数 / tokens / 缓存命中 / 上下文占用）。 */
function ComposerStats({ turns, tokens, limit, estimated, cacheHitRate }: {
  turns: number; tokens: number | null; limit: number; estimated: boolean; cacheHitRate: number | null
}) {
  const empty = turns === 0 && tokens === null && cacheHitRate === null
  if (empty) return null
  const formatTokens = (n: number) => n >= 1_000_000 ? `${(n / 1_000_000).toFixed(1)}M`
    : n >= 1_000 ? `${(n / 1_000).toFixed(1)}k` : String(n)
  const percent = tokens !== null && limit > 0 ? Math.min(100, Math.round(tokens / limit * 100)) : null
  return (
    <div className="composer-stats">
      {turns > 0 && <span><Icon name="gauge" size={13} />{turns} 轮</span>}
      {tokens !== null && <span><Icon name="database" size={13} />{estimated ? '≈ ' : ''}{formatTokens(tokens)} tok</span>}
      {cacheHitRate !== null && <span>缓存命中 {Math.round(cacheHitRate * 100)}%</span>}
      {percent !== null && (
        <span className={percent >= 90 ? 'composer-stats__warn' : undefined} title="上下文占用">
          <svg width="13" height="13" viewBox="0 0 16 16" aria-hidden="true">
            <circle cx="8" cy="8" r="6" fill="none" stroke="currentColor" strokeOpacity=".25" strokeWidth="2" />
            <circle cx="8" cy="8" r="6" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"
              pathLength="100" strokeDasharray={`${percent} 100`} transform="rotate(-90 8 8)" />
          </svg>
          {percent}%
        </span>
      )}
    </div>
  )
}

interface Props {
  /** 连接的是测试版（开发模式）时，标题旁显示「开发版」徽章。 */
  isDev: boolean
  session: Session
  /** 草稿会话：尚未落库，可以换项目、新建项目。 */
  draft: boolean
  projects: Project[]
  providers: Provider[]
  activeModel: ActiveModel | null
  modelSaving: boolean
  draftProjectLabel?: string
  /** 语音模块总开关：关闭时隐藏麦克风与播报按钮。 */
  speechEnabled: boolean
  task: ReturnType<typeof useTask>
  onBack: () => void
  onPickProject: (projectId: string) => void
  onCreateProject: () => void
  onSessionAction?: (session: Session, action: TaskSessionAction) => void
  onSwitchModel: (providerId: string, modelId: string) => void
  onSwitchEffort: (effort: string) => void
  onFork: (messageId: number) => void
}

export default function TaskScreen({
  isDev, session, draft, projects, providers, activeModel, modelSaving, draftProjectLabel, speechEnabled, task,
  onBack, onPickProject, onCreateProject, onSessionAction, onSwitchModel, onSwitchEffort, onFork,
}: Props) {
  // 草稿缓存 key：已存在会话按 id，新会话按当前项目，切会话/切项目互不串。
  const composerKey = draft ? `draft:${session.project_id || 'default'}` : session.id
  const [text, setText] = useState('')
  const [supplement, setSupplement] = useState('')
  const [attachments, setAttachments] = useState<ChatAttachment[]>([])
  const [attachNotice, setAttachNotice] = useState('')
  const [showSupplement, setShowSupplement] = useState(false)
  const [projectOpen, setProjectOpen] = useState(false)
  const [modelOpen, setModelOpen] = useState(false)
  const [menuOpen, setMenuOpen] = useState(false)
  const [effortOpen, setEffortOpen] = useState(false)
  /** 正在编辑的消息 id：点「编辑」后原文回填输入框，发送时走 rewind。 */
  const [editingId, setEditingId] = useState<number | null>(null)
  /** 分支前先确认（与桌面端 requestFork 的确认弹窗一致）。 */
  const [forkTarget, setForkTarget] = useState<number | null>(null)
  /** 当前会话有等待填写的表单：正常暂停，不是异常中断，时间线据此不显示重试。 */
  const [hasPendingInput, setHasPendingInput] = useState(false)
  const bottomRef = useRef<HTMLDivElement>(null)
  const timelineRef = useRef<HTMLDivElement>(null)
  /** 用户是否贴在底部：只有贴底时新步骤才自动跟随，往上翻看时不被拽下去。 */
  const atBottomRef = useRef(true)
  const textareaRef = useRef<HTMLTextAreaElement>(null)
  const supplementRef = useRef<HTMLTextAreaElement>(null)
  /** 保存 effect 上次处理的 key：key 变化当轮跳过保存，避免用上一个会话的旧值覆盖新 key 的草稿。 */
  const savedKeyRef = useRef<string | null>(null)

  // 切换会话/项目时恢复对应草稿；附件只恢复路径，blob 预览已失效，需要重新添加。
  useEffect(() => {
    if (!composerKey) return
    const cached = loadDraft(composerKey)
    setText(cached?.text || '')
    setAttachments((cached?.attachments || []).map((a) => ({ ...a, name: a.name || a.path.split(/[\\/]/).pop() || a.path })))
    setEditingId(null)
    setAttachNotice('')
  }, [composerKey])

  // 输入即存：文本和附件变化都落到本地草稿。
  // key 刚变化那一轮：先把当前内容存到旧 key（切项目/会话不丢），新 key 等恢复值生效后再写。
  useEffect(() => {
    const prevKey = savedKeyRef.current
    const toRef = (a: ChatAttachment) => ({ type: a.type, path: a.path, name: a.name })
    if (prevKey && prevKey !== composerKey) saveDraft(prevKey, text, attachments.map(toRef))
    savedKeyRef.current = composerKey
    if (!composerKey || prevKey !== composerKey) return
    saveDraft(composerKey, text, attachments.map(toRef))
  }, [composerKey, text, attachments])

  // 左边缘右滑返回：记录起点，跟手平移整个页面，松手超过阈值就返回。
  const swipeRef = useRef<{ x: number; y: number; active: boolean } | null>(null)
  const screenRef = useRef<HTMLDivElement>(null)
  const onTouchStart = (e: React.TouchEvent) => {
    const t = e.touches[0]
    // 只从屏幕左边缘起手，避免在输入框/消息区横向滑动误触。
    swipeRef.current = t.clientX <= 40 ? { x: t.clientX, y: t.clientY, active: true } : null
  }
  const onTouchMove = (e: React.TouchEvent) => {
    const start = swipeRef.current
    const screen = screenRef.current
    if (!start?.active || !screen) return
    const t = e.touches[0]
    const dx = t.clientX - start.x
    const dy = t.clientY - start.y
    // 一旦判定为纵向滑动（如下拉滚动消息），放弃本次手势。
    if (dy > Math.abs(dx) && dy > 10) {
      swipeRef.current = null
      screen.classList.remove('is-swiping')
      screen.style.transform = ''
      return
    }
    if (dx > 0) {
      screen.classList.add('is-swiping')
      screen.style.transform = `translateX(${dx}px)`
    }
  }
  const onTouchEnd = (e: React.TouchEvent) => {
    const start = swipeRef.current
    const screen = screenRef.current
    swipeRef.current = null
    if (screen) {
      screen.classList.remove('is-swiping')
      screen.style.transform = ''
    }
    if (!start?.active) return
    const t = e.changedTouches[0]
    if (t.clientX - start.x > 80) onBack()
  }

  // 处理中判据与 Timeline 统一：本地 phase 为主，后端权威 run 终态兜底。
  // 重进会话时 phase 回到 idle，但 run 仍 running（后端还在跑），此时必须保持
  // 补充输入/停止按钮，否则出现「时间线处理中、输入区却是普通框」的分叉。
  const busy = task.phase === 'streaming' || task.phase === 'reconnecting' || task.runRunning

  // 思考程度：档位与桌面端同一套，切换走通用 /api/providers/active。
  const currentEffort = !activeModel?.reasoning_effort || ['default', 'none', 'off'].includes(activeModel.reasoning_effort)
    ? 'high' : activeModel.reasoning_effort
  const effortLevels = offeredEfforts(providers, activeModel, currentEffort)

  const projectName = draftProjectLabel
    || projects.find((p) => p.id === session.project_id)?.name
    || '默认工作区'

  const menuItems: ActionItem[] = draft
    ? [
        { key: 'pick-project', label: '切换项目', icon: 'folder' },
        { key: 'new-project', label: '新建项目', icon: 'plus' },
      ]
    : [
        { key: 'rename', label: '重命名会话', icon: 'chat' },
        {
          key: 'archive', label: '归档会话', icon: 'archive',
          disabled: Boolean(session.running),
          hint: session.running ? '运行中' : undefined,
        },
        { key: 'delete', label: '删除会话', icon: 'trash', danger: true },
      ]
  /** 会话所属项目：不在输入区占一行，放到“…”弹窗的标题下方（与桌面端一致）。 */
  const projectLine = (
    <span className="sheet__project"><Icon name="folder" size={13} />{projectName}</span>
  )

  // 只有用户本来就贴在底部时才随新步骤滚动；往上翻看历史时保持当前位置。
  useEffect(() => {
    if (atBottomRef.current) {
      bottomRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' })
    }
  }, [task.items.length, task.phase])

  // 实时跟踪用户是否在底部附近（80px 容差），作为上面自动跟随的依据。
  const onTimelineScroll = () => {
    const el = timelineRef.current
    if (!el) return
    atBottomRef.current = el.scrollHeight - el.scrollTop - el.clientHeight <= 80
  }

  // 任务结束后收起补充输入区，避免留着一个不会再用的输入框。
  useEffect(() => { if (!busy) setShowSupplement(false) }, [busy])

  // 编辑态输入框聚焦并自适应高度。
  useEffect(() => {
    const el = textareaRef.current
    if (editingId != null && el) el.focus()
  }, [editingId])

  useEffect(() => {
    const el = textareaRef.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = `${Math.min(el.scrollHeight, 140)}px`
  }, [text])

  useEffect(() => {
    const el = supplementRef.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = `${Math.min(el.scrollHeight, 140)}px`
  }, [supplement, showSupplement])

  const send = () => {
    if (modelSaving || !activeModel) return
    const value = text.trim()
    const files = attachments.filter((a) => !a.uploading && a.path)
    if ((!value && files.length === 0) || busy) return
    setText('')
    setAttachments([])
    setAttachNotice('')
    if (editingId != null) {
      const id = editingId
      setEditingId(null)
      void task.editMessage(id, value).then((ok) => { if (!ok) { setText(value); setEditingId(id) } })
      return
    }
    // 发不出去（建会话/建项目失败）时把文字与附件退回输入框，不让用户重来一遍。
    const sentKey = composerKey
    void task.send(value, files).then((ok) => { if (ok) clearDraft(sentKey); else { setText(value); setAttachments(files) } })
  }

  const startEdit = (messageId: number, content: string) => {
    setEditingId(messageId)
    setText(content)
  }

  const cancelEdit = () => { setEditingId(null); setText('') }

  const openSupplement = () => {
    setShowSupplement(true)
    // 与桌面端一致：点补充先暂停发起新工具，让任务停住等补充。
    void task.pause()
  }

  const closeSupplement = (resume = true) => {
    setSupplement('')
    setShowSupplement(false)
    if (resume) void task.resume()
  }

  const submitSupplement = () => {
    const value = supplement.trim()
    const files = attachments.filter((a) => !a.uploading && a.path)
    if (!value && files.length === 0) return
    // 提交补充会自动解除暂停（后端行为），不用再 resume。
    setSupplement('')
    setAttachments([])
    setShowSupplement(false)
    clearDraft(composerKey)
    void task.sendSupplement(value, files)
  }

  const onTranscribe = (spoken: string) => {
    // 运行中补充面板打开时转写进补充框，否则进主输入框。
    if (busy && showSupplement) setSupplement((prev) => (prev ? `${prev}\n${spoken}` : spoken))
    else setText((prev) => (prev ? `${prev}\n${spoken}` : spoken))
  }

  const showAttachNotice = (message: string) => {
    setAttachNotice(message)
    window.setTimeout(() => setAttachNotice(''), 3000)
  }

  const { chips: attachmentChips, attachButton, micButton, overlays: attachmentOverlays } = useAttachmentTools({
    attachments, onChange: setAttachments, onTranscribe, onNotice: showAttachNotice,
    disabled: busy && !showSupplement, speechEnabled,
  })

  const handleSpeak = (text: string, key: string) => {
    void playSpeech(text, key).catch((error) => {
      showAttachNotice(error instanceof Error ? error.message : '语音播报失败')
    })
  }

  return (
    <div
      className="screen task-screen"
      ref={screenRef}
      onTouchStart={onTouchStart}
      onTouchMove={onTouchMove}
      onTouchEnd={onTouchEnd}
      onTouchCancel={onTouchEnd}
    >
      <header className="topbar">
        <button className="topbar-icon-btn" onClick={onBack} aria-label="返回会话列表">
          <Icon name="chevron-left" size={23} />
        </button>
        <div className="topbar-title">
          <h1>{draft ? '新会话' : session.title || '会话'}{isDev && <span className="dev-badge">开发版</span>}</h1>
        </div>
        <button className="topbar-icon-btn" onClick={() => setMenuOpen(true)} aria-label="会话操作">
          <Icon name="more" size={21} />
        </button>
      </header>

      <div className="timeline" ref={timelineRef} onScroll={onTimelineScroll}>
        {draft && task.items.length === 0 && (
          <div className="draft-hint">
            <p className="draft-hint__title">描述任务，selp-agent 会在电脑上执行</p>
            <p className="draft-hint__text">发送第一条消息后才会创建会话，标题会自动生成。</p>
          </div>
        )}
        {!draft && task.items.length === 0 && (
          <p className="empty-hint">在下面描述任务，selp-agent 会在电脑上执行。</p>
        )}
        <Timeline items={task.items} phase={task.phase} busy={busy}
          runs={task.runs} hasPendingInput={hasPendingInput}
          onEdit={startEdit}
          onFork={(messageId) => setForkTarget(messageId)}
          onRetry={() => void task.retry()}
          speechEnabled={speechEnabled} onSpeak={handleSpeak} />
        <div ref={bottomRef} />
      </div>

      {task.error && (
        <p
          className={`form-error task-error ${/^(重连中|连接中断)/.test(task.error) ? 'task-error--info' : ''}`}
          role={/^(重连中|连接中断)/.test(task.error) ? 'status' : 'alert'}
        >
          {/^(重连中|连接中断)/.test(task.error) && <Icon name="refresh" size={14} className="task-error__spin" />}
          {task.error}
        </p>
      )}

      {task.compacting && (
        <div className="compact-status" role="status">
          <Icon name="refresh" size={14} className="task-error__spin" />
          <span>上下文压缩中…</span>
        </div>
      )}

      {/* Agent 请求用户填写时，在输入框上方显示待处理卡片（与桌面端一致）。 */}
      <InteractionForm sessionId={session.id} enabled={!draft} onPendingChange={setHasPendingInput} />

      <div className="composer-wrap">
        {/* 新会话才需要选项目；会话开始后项目名收进顶部“…”弹窗，输入区不再占一行。 */}
        {draft && (
          <div className="composer-project">
            <button onClick={() => setProjectOpen(true)}>
              <Icon name="folder" size={14} />
              {projectName}
              <Icon name="chevron-down" size={14} />
            </button>
          </div>
        )}
        <div className="composer">
          {/* 附件放文字上方：选中后先看到附件，再看到输入内容。 */}
          {attachmentChips}
          {busy ? (
            showSupplement ? (
              // 运行中：输入框原地变成「补充」，与桌面端一致，不再弹独立输入框。
              <>
                <div className="composer__supplement-tip">补充说明 · 当前步骤结束后生效</div>
                <textarea
                  ref={supplementRef}
                  className="composer__supplement-input"
                  value={supplement}
                  onChange={(e) => setSupplement(e.target.value)}
                  placeholder="比如：方向偏了、只看某个文件、换种做法…"
                  rows={1}
                  autoFocus
                />
              </>
            ) : (
              <button className="composer__supplement-entry" onClick={openSupplement}>
                <span className="composer__supplement-entry-label"><Icon name="plus" size={16} />补充说明</span>
                <span className="composer__supplement-entry-hint">追加要求、调整方向</span>
              </button>
            )
          ) : (
            <textarea
              ref={textareaRef}
              value={text}
              onChange={(e) => setText(e.target.value)}
              onKeyDown={(e) => {
                // 桌面浏览器下 Enter 发送、Shift+Enter 换行；触屏键盘 Enter 保持换行。
                if (e.key === 'Enter' && !e.shiftKey && window.matchMedia('(pointer: fine)').matches) {
                  e.preventDefault()
                  send()
                }
              }}
              placeholder={editingId != null ? '编辑消息，发送后重新执行…' : '给 selp-agent 下达任务…'}
              rows={1}
            />
          )}
          {attachNotice && <p className="attach-notice">{attachNotice}</p>}
          <div className={`composer__bar ${showSupplement ? 'composer__bar--supplement' : ''}`}>
            {/* 附件：参考桌面端放最左；补充时也能带图片，所以补充模式保留。 */}
            {attachButton}
            {/* 思考程度：与桌面端 ReasoningControl 一样是「闪电 + 档位 + 小箭头」的胶囊按钮。
                档位跟模型的 supportedEfforts 走，与桌面端同一套档位。
                补充模式下隐藏模型和思考，把空间让给「取消 / 确认补充」，避免挤成竖排。 */}
            {!showSupplement && editingId == null && (
              <button
                className="effort-chip"
                onClick={() => setEffortOpen(true)}
                disabled={busy || modelSaving}
                title="调整思考程度"
                aria-label={`思考程度：${EFFORT_LABELS[currentEffort] || currentEffort}`}
              >
                <Icon name="zap" size={13} />
                <span>{EFFORT_LABELS[currentEffort] || currentEffort}</span>
                <Icon name="chevron-down" size={12} className="effort-chip__chevron" />
              </button>
            )}
            {!showSupplement && editingId == null && <ModelChip providers={providers} active={activeModel} onClick={() => { if (!busy && !modelSaving) setModelOpen(true) }} />}
            {busy ? (
              // 运行中：右侧操作组（取消/确认补充 + 语音 + 停止）整体靠右，附件留在最左。
              <div className="composer__bar-actions">
                {showSupplement && (
                  <>
                    <button className="composer__ghost" onClick={() => closeSupplement(true)}>取消</button>
                    <button className="composer__ghost composer__ghost--primary" onClick={submitSupplement} disabled={!supplement.trim() && !attachments.some((a) => !a.uploading && a.path)}>确认</button>
                  </>
                )}
                {micButton}
                <button className="composer__send composer__send--stop" onClick={() => void task.cancel()} aria-label="停止任务">
                  <span className="stop-square" />
                </button>
              </div>
            ) : (
              <div className="composer__bar-actions">
                {editingId != null && (
                  <button className="composer__ghost" onClick={cancelEdit}>取消编辑</button>
                )}
                {micButton}
                <button className="composer__send" onClick={send} disabled={modelSaving || !activeModel || (!text.trim() && !attachments.some((a) => !a.uploading && a.path))} aria-label="发送">
                  <Icon name="send" size={19} />
                </button>
              </div>
            )}
          </div>
          {attachmentOverlays}
        </div>
        {!draft && <ComposerStats {...task.context} />}
      </div>

      <ActionSheet
        open={menuOpen}
        title={draft ? '新会话' : session.title || '会话'}
        description={projectLine}
        items={menuItems}
        onClose={() => setMenuOpen(false)}
        onPick={(key: string) => {
          setMenuOpen(false)
          if (draft) {
            if (key === 'pick-project') setProjectOpen(true)
            else if (key === 'new-project') onCreateProject()
            return
          }
          onSessionAction?.(session, key as TaskSessionAction)
        }}
      />

      <Sheet open={effortOpen} title="思考程度" onClose={() => setEffortOpen(false)}>
        <ul className="action-list">
          {effortLevels.map((level) => (
            <li key={level}>
              <button
                className={`action-item ${level === currentEffort ? 'action-item--active' : ''}`}
                onClick={() => { onSwitchEffort(level); setEffortOpen(false) }}
              >
                <span className="action-item__label">{EFFORT_LABELS[level] || level}</span>
                {level === currentEffort && <Icon name="check" size={17} />}
              </button>
            </li>
          ))}
        </ul>
      </Sheet>

      <ModelSheet
        open={modelOpen}
        providers={providers}
        active={activeModel}
        busy={false}
        onPick={(providerId, modelId) => { onSwitchModel(providerId, modelId); setModelOpen(false) }}
        onClose={() => setModelOpen(false)}
      />

      <ConfirmSheet
        open={forkTarget != null}
        title="新建分支"
        message="请确认是否从这里创建新会话？"
        confirmText="新建分支"
        onCancel={() => setForkTarget(null)}
        onConfirm={() => {
          const target = forkTarget
          setForkTarget(null)
          if (target != null) onFork(target)
        }}
      />

      <Sheet open={projectOpen} title="选择项目" onClose={() => setProjectOpen(false)}>
        <ul className="action-list">
          {projects.filter((p) => p.enabled !== false).map((project) => (
            <li key={project.id}>
              <button
                className={`action-item ${project.id === session.project_id ? 'action-item--active' : ''}`}
                onClick={() => { onPickProject(project.id); setProjectOpen(false) }}
              >
                <span className="action-item__icon"><Icon name="folder" size={18} /></span>
                <span className="action-item__label">{project.name}</span>
                {project.id === session.project_id && <Icon name="check" size={17} />}
              </button>
            </li>
          ))}
          <li>
            <button className="action-item" onClick={() => { setProjectOpen(false); onCreateProject() }}>
              <span className="action-item__icon"><Icon name="plus" size={18} /></span>
              <span className="action-item__label">新建项目</span>
            </button>
          </li>
        </ul>
      </Sheet>
    </div>
  )
}

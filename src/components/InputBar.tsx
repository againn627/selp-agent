import { useRef, useCallback, useEffect, useState, useMemo } from 'react'
import { FileText, FolderOpen, Image as ImageIcon, LoaderCircle, MessageSquarePlus, Mic, Plus, X } from 'lucide-react'
import { useChatStore, type PendingSupplement } from '@/stores/chatStore'
import { useSessionStore } from '@/stores/sessionStore'
import { useAppStore } from '@/stores/appStore'
import { useUIStore } from '@/stores/uiStore'
import { useWorkspaceStore } from '@/stores/workspaceStore'
import { useNewSessionDraftStore } from '@/stores/newSessionDraftStore'
import {
  displayAttachmentName,
  isPastedImagePath,
  normalizePath,
  parseMessageAttachments,
  type AttachmentKind,
  type PathAttachment,
} from '@/utils/messageAttachments'
import { useComposerDraftStore } from '@/stores/composerDraftStore'
import ImagePreview from './ImagePreview'
import ProjectSelector from './ProjectSelector'
import ReasoningControl from './ReasoningControl'
import ComposerStats from './ComposerStats'
import ModelSelectorItem from './ModelSelectorItem'
import { startRecording, transcribeAudio, type Recorder } from '@/services/recorder'
import { getServiceConfig, getServiceStatus, releaseService, startService, warmupService } from '@/services/api'
import type { ServiceConfig, ContentPart } from '@/types'
import { useAnnotationStore } from '@/stores/annotationStore'
import { focusAnnotation } from '@/utils/annotationDom'
import { annotationNumberMap } from '@/utils/annotationPayload'
import RichComposer, { type RichComposerHandle } from './RichComposer'

/** 截图或图片文件能直接读预览的扩展名。 */
const PASTED_IMAGE_EXTENSION = /\.(png|jpe?g|webp|gif)$/i
const PASTED_IMAGE_MIME = new Set(['image/png', 'image/jpeg', 'image/webp', 'image/gif'])
/** 纯文本粘贴超过这个字符数就转附件，避免长文本常驻上下文。 */
const LONG_PASTE_CHAR_THRESHOLD = 500
/** 离开应用多久后释放语音模型；避开切窗口、弹文件框这类短暂失焦。 */
const BACKGROUND_RELEASE_DELAY = 60_000
/**
 * 预热重试：服务刚拉起来时接口可能还没监听，前几次失败要重试而不是放弃。
 * 服务可达已由 start 确认，这里只覆盖极短的监听延迟（2 秒窗口足够）。
 * 重试到底还失败就把真实原因抛出去：用户需要知道是令牌不对还是服务没响应，
 * 而不是先转圈 6 秒、再换一句“服务未启动”。
 */
async function warmupWithRetry(): Promise<void> {
  let lastError = ''
  for (let attempt = 0; attempt < 8; attempt += 1) {
    try {
      const result = await warmupService('asr')
      if (result.ok) return
      // 服务没实现预热接口：不是故障，不需要重试也不影响转写
      if (result.error?.includes('未提供该接口')) return
      lastError = result.error || ''
    } catch (error) {
      lastError = error instanceof Error ? error.message : ''
    }
    await new Promise((resolve) => { setTimeout(resolve, 250) })
  }
  if (lastError) throw new Error(lastError)
}

export default function InputBar() {
  const { loading, statusText, contextTokens, contextLimit, contextEstimated, cacheHitRate, usageSummary, turnSummaries, messageSessionId, editingMessage, sendMessage, sendSupplement, withdrawSupplement, pauseSupplements, resumeSupplements, stopMessage, rewindMessage, cancelEditing, pendingSupplements, rejectedSupplement, consumeRejectedSupplement } = useChatStore()
  const currentSessionId = useSessionStore((s) => s.currentSessionId)
  const createSession = useSessionStore((s) => s.createSession)
  const draftActive = useNewSessionDraftStore((s) => s.active)
  const draftProjectId = useNewSessionDraftStore((s) => s.projectId)
  const { providers, activeModel: defaultModel, sessionModels, fetchSessionModel, codeBuddyModels, status, projects, currentProjectHashId, switchModel, fetchCodeBuddyModels, config } = useAppStore()
  const modelSessionId = draftActive ? undefined : currentSessionId || undefined
  const activeModel = modelSessionId ? sessionModels[modelSessionId] ?? null : defaultModel
  useEffect(() => {
    if (modelSessionId) void fetchSessionModel(modelSessionId).catch(() => undefined)
  }, [modelSessionId, fetchSessionModel])
  const speechEnabled = config?.ui?.speech_enabled !== false
  const { modelSelectorOpen, toggleModelSelector, closeModelSelector, openSettings, openProjectDialog, showNotice, clearNotice } = useUIStore()
  const composerKey = draftActive ? `draft:${draftProjectId}` : currentSessionId
  const cachedDraft = useComposerDraftStore(s => s.drafts[composerKey])
  const pendingInsert = useAnnotationStore((s) => s.pendingInsert)
  const annotationFocusId = useAnnotationStore((s) => s.focusId)
  // 正文角标与输入框引用卡共用的全局编号，保证同一引用两处序号一致。
  const allAnnotations = useAnnotationStore((s) => s.annotations)
  const annotationsLoaded = useAnnotationStore((s) => s.loadedSession)
  const annotationNumbers = useMemo(() => annotationNumberMap(allAnnotations), [allAnnotations])

  // 会话备注加载完成后，清掉草稿里后端已不存在的孤儿引用块（历史残留，页面点×清不干净的根因）。
  useEffect(() => {
    if (!annotationsLoaded) return
    const valid = new Set(allAnnotations.map((a) => a.id))
    composerRef.current?.pruneOrphans(valid)
  }, [annotationsLoaded, allAnnotations])
  const composerRef = useRef<RichComposerHandle>(null)
  // 兼容原 textarea 读取：返回序列化后的发送文本。
  const readComposerText = () => composerRef.current?.getText() || ''

  // 点输入框引用块：定位到原文并选中。
  const handleQuoteClick = (id: string) => {
    const ann = useAnnotationStore.getState().annotations.find((item) => item.id === id)
    if (ann) void focusAnnotation(ann)
  }
  // 删输入框引用块：同步删除后端备注，正文角标随之消失。
  const handleQuoteRemove = (id: string) => {
    void useAnnotationStore.getState().remove(id)
  }
  const menuRef = useRef<HTMLDivElement>(null)
  const [attachments, setAttachments] = useState<PathAttachment[]>([])
  const [selectedImage, setSelectedImage] = useState<{ path: string; name: string; preview?: string } | null>(null)
  const [attachmentMenuOpen, setAttachmentMenuOpen] = useState(false)
  const [rewinding, setRewinding] = useState(false)
  const [creating, setCreating] = useState(false)
  const [savingModel, setSavingModel] = useState(false)
  const [savingReasoning, setSavingReasoning] = useState(false)
  const [reasoningOpen, setReasoningOpen] = useState(false)
  const [pendingAttachments, setPendingAttachments] = useState(0)
  const [hasText, setHasText] = useState(false)
  // 语音输入：点击开始，再次点击结束并转写到输入框。
  const [recording, setRecording] = useState(false)
  const [startingRecording, setStartingRecording] = useState(false)
  const [transcribing, setTranscribing] = useState(false)
  const recorderRef = useRef<Recorder | null>(null)
  const speechStartingRef = useRef(false)
  const speechConfigRef = useRef<ServiceConfig | null>(null)
  // 本窗口用过语音服务（成功就绪过）才在切后台时发释放请求
  const speechUsedRef = useRef(false)
  // 开始录音时发起预热请求；停止后等它就绪再转写。
  const warmupRef = useRef<Promise<void> | null>(null)
  // 转写结果先存这里：任务运行中补充面板刚展开，textarea 还没挂载时先收着，挂载后再补进去。
  const pendingSpeechRef = useRef<string | null>(null)
  // 任务运行中不直接用主输入框发消息：点「补充」才展开补充输入区。
  const [supplementOpen, setSupplementOpen] = useState(false)
  // textarea 重挂或需要重新回填草稿时自增，触发下面的回填 effect。
  const [textareaRevision, setTextareaRevision] = useState(0)
  // 展开补充输入区时发出的暂停请求：提交补充前必须等它落地，
  // 否则补充可能先到后端，旧批次被放行后暂停标志才生效，任务白等一轮。
  const pausePendingRef = useRef<Promise<boolean> | null>(null)
  const creatingRef = useRef(false)
  const visibleProjects = projects.filter((project) => project.enabled)
  const activeProvider = providers.find((provider) => provider.id === activeModel?.provider_id)
  const activeEntry = activeProvider?.type === 'openai'
    ? activeProvider.models.find((model) => model.id === activeModel?.model_id)
    : (codeBuddyModels[activeProvider?.id || ''] || []).find((model) => model.id === activeModel?.model_id)
  const modelGroups = providers.map((provider) => ({
    provider,
    models: provider.type === 'openai' ? provider.models : codeBuddyModels[provider.id] || [],
  }))
  const buddyModel = activeProvider?.type === 'codebuddy'
    ? (codeBuddyModels[activeProvider?.id || ''] || []).find((model) => model.id === activeModel?.model_id) : undefined
  const isDeepSeek = activeProvider?.type === 'openai'
    && /deepseek/i.test(`${activeProvider.base_url} ${activeModel?.model_id}`)
  const reasoningEffort = !activeModel?.reasoning_effort || ['default', 'none', 'off'].includes(activeModel.reasoning_effort)
    ? 'high' : activeModel.reasoning_effort
  const effortOrder = ['minimal', 'low', 'medium', 'high', 'xhigh', 'max']
  const offeredLevels = activeProvider?.type === 'codebuddy'
    ? buddyModel?.reasoning?.supportedEfforts || ['high']
    : isDeepSeek ? ['low', 'high', 'max'] : effortOrder
  const reasoningLevels = [...new Set([...offeredLevels, reasoningEffort])]
    .filter((level) => !['default', 'none', 'off'].includes(level))
    .sort((a, b) => (effortOrder.indexOf(a) < 0 ? 99 : effortOrder.indexOf(a)) - (effortOrder.indexOf(b) < 0 ? 99 : effortOrder.indexOf(b)))

  useEffect(() => { setReasoningOpen(false) }, [activeModel?.provider_id, activeModel?.model_id, loading])

  useEffect(() => {
    if (activeProvider?.type === 'codebuddy') void fetchCodeBuddyModels(activeProvider.id).catch(() => undefined)
  }, [activeProvider?.id, activeProvider?.type, fetchCodeBuddyModels])

  useEffect(() => {
    if (modelSelectorOpen && providers.some((provider) => provider.type === 'codebuddy')) {
      for (const provider of providers.filter(p => p.type === 'codebuddy')) {
        void fetchCodeBuddyModels(provider.id).catch(() => undefined)
      }
    }
  }, [modelSelectorOpen, providers, fetchCodeBuddyModels])

  // 富文本输入区用 CSS max-height 自适应，无需手动改高度。
  const autoResize = useCallback(() => {}, [])

  useEffect(() => { autoResize() }, [autoResize])

  // 选中文字点"引用"后，把引用块插入富文本输入框光标处。
  useEffect(() => {
    if (!pendingInsert) return
    composerRef.current?.insertQuote(pendingInsert)
    useAnnotationStore.getState().consumeInsert()
    setHasText(true)
    useComposerDraftStore.getState().save(composerKey, {
      text: readComposerText(), attachments,
      html: composerRef.current?.getHtml(), quotes: composerRef.current?.getQuotes(),
    })
  }, [pendingInsert, composerKey, attachments])

  // 点正文角标：跳到输入框里对应引用块并高亮。
  useEffect(() => {
    if (annotationFocusId) composerRef.current?.highlightQuote(annotationFocusId)
  }, [annotationFocusId])

  useEffect(() => {
    const saved = useComposerDraftStore.getState().drafts[composerKey]
    if (composerRef.current) {
      if (saved?.html) composerRef.current.restore(saved.html)
      else composerRef.current.setPlainText(saved?.text || '')
    }
    setHasText(Boolean(saved?.text?.trim()))
    setAttachments(saved?.attachments || [])
    let disposed = false
    if (saved && window.electronAPI) void Promise.all(saved.attachments.map(async item => ({ ...item,
      preview: item.kind === 'image' ? await window.electronAPI!.readAttachmentPreview(item.path).catch(() => null) || undefined : undefined,
    }))).then(items => { if (!disposed) setAttachments(current => current.map(item => ({ ...item, preview: items.find(loaded => loaded.path === item.path)?.preview || item.preview }))) })
    setSelectedImage(null)
    setAttachmentMenuOpen(false)
    setReasoningOpen(false)
    cancelEditing()
    autoResize()
    return () => { disposed = true }
  }, [composerKey, cancelEditing, autoResize])

  useEffect(() => {
    if (!cachedDraft && !editingMessage) {
      composerRef.current?.clear()
      setHasText(false)
      setAttachments([])
      autoResize()
    }
  }, [cachedDraft, editingMessage, autoResize])

  const updateAttachments = (updater: (current: PathAttachment[]) => PathAttachment[]) => {
    const next = updater(attachments)
    setAttachments(next)
    if (!editingMessage) useComposerDraftStore.getState().save(composerKey, { text: readComposerText(), attachments: next, html: composerRef.current?.getHtml(), quotes: composerRef.current?.getQuotes() })
  }

  const composerIsCurrent = () => {
    const draft = useNewSessionDraftStore.getState()
    return useSessionStore.getState().currentSessionId === currentSessionId
      && draft.active === draftActive
      && (!draftActive || draft.projectId === draftProjectId)
  }

  useEffect(() => {
    if (!editingMessage || editingMessage.sessionId !== currentSessionId) return
    const parsed = parseMessageAttachments(editingMessage.content, editingMessage.attachments)
    setAttachments(parsed.attachments)
    if (composerRef.current) {
      composerRef.current.setPlainText(parsed.text)
      setHasText(Boolean(parsed.text.trim()))
      autoResize()
      composerRef.current.focus()
    }
  }, [editingMessage, currentSessionId, autoResize])

  // 模型选择下拉外部点击关闭
  useEffect(() => {
    if (!modelSelectorOpen && !attachmentMenuOpen && !reasoningOpen) return
    const handler = (e: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) {
        closeModelSelector()
        setAttachmentMenuOpen(false)
        setReasoningOpen(false)
      }
    }
    document.addEventListener('mousedown', handler)
    return () => document.removeEventListener('mousedown', handler)
  }, [modelSelectorOpen, attachmentMenuOpen, reasoningOpen, closeModelSelector])

  const handleSend = async () => {
    const text = readComposerText()
    if ((!text && attachments.length === 0) || loading || savingModel || savingReasoning || rewinding || pendingAttachments > 0 || creatingRef.current || !activeModel) return
    if (draftActive && !draftProjectId) return
    if (!draftActive && !currentSessionId) return
    let message = text
    const parts: ContentPart[] = attachments.map(({kind, path, name}) => ({type: kind, path, name}))
    // 引用块已在 composer 里按序序列化进 message；标记为已发送避免重复。
    const quoteIds = (composerRef.current?.getQuotes() || []).map((q) => q.id)
    if (quoteIds.length) useAnnotationStore.getState().markSent(quoteIds)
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
        sessionId = await createSession(draftProjectId, activeModel)
        useComposerDraftStore.getState().clear(composerKey)
      } catch (error) {
        showNotice(error instanceof Error ? error.message : '创建会话失败', 'error')
        return
      } finally {
        creatingRef.current = false
        setCreating(false)
      }
    }
    cancelEditing()
    // 发送成功后清空输入框与草稿缓存（含附件），否则图片/文字会残留在输入框。
    // 与 handleSupplement 保持一致。createSession 会把 currentSessionId 切到新会话，
    // 故两个 key 都清：草稿态的旧 key 与切换后的新会话 key。
    composerRef.current?.clear()
    setHasText(false)
    setAttachments([])
    useComposerDraftStore.getState().clear(composerKey)
    // Keep a durable draft until the idempotent command is acknowledged.
    useComposerDraftStore.getState().save(sessionId, { text: message, attachments })
    autoResize()
    void sendMessage(sessionId, message, parts).catch(() => {
      useComposerDraftStore.getState().save(sessionId, { text: message, attachments })
      if (useSessionStore.getState().currentSessionId !== sessionId) return
      composerRef.current?.setPlainText(message)
      setHasText(Boolean(message))
      setAttachments(attachments)
      setTextareaRevision(value => value + 1)
      autoResize()
    })
  }

  // 任务结束、切换会话或退出补充模式时收起补充输入区。
  useEffect(() => { if (!loading) setSupplementOpen(false) }, [loading])
  // 暂停属于上一个会话的 run：切走时必须放开，否则那个任务会卡在边界上。
  const pausedSessionRef = useRef<string | null>(null)
  useEffect(() => {
    setSupplementOpen(false)
    const previous = pausedSessionRef.current
    if (previous && previous !== currentSessionId) {
      pausedSessionRef.current = null
      void useChatStore.getState().resumeSupplements(previous)
    }
  }, [composerKey, currentSessionId])
  // 放开暂停：必须等展开时那个暂停请求落地再恢复，否则恢复可能先到后端，
  // 暂停标志随后被重新置位，任务会一直卡到超时。
  const releasePause = async (sessionId: string) => {
    const pending = pausePendingRef.current
    pausePendingRef.current = null
    if (pending) await pending.catch(() => false)
    await useChatStore.getState().resumeSupplements(sessionId)
  }
  // 暂停只作用于“下一批工具”：已下发的那批会执行完，模型再请求新的工具前等用户。
  const openSupplement = () => {
    setSupplementOpen(true)
    if (currentSessionId) {
      pausedSessionRef.current = currentSessionId
      pausePendingRef.current = pauseSupplements(currentSessionId)
    }
    window.setTimeout(() => composerRef.current?.focus(), 0)
  }
  const closeSupplement = () => {
    setSupplementOpen(false)
    if (currentSessionId) {
      pausedSessionRef.current = null
      void releasePause(currentSessionId)
    }
  }
  // 任务结束或切会话时，服务端暂停已自动解除，这里只同步本地状态，避免悬挂。
  useEffect(() => {
    if (loading) return
    pausedSessionRef.current = null
    if (currentSessionId && useChatStore.getState().paused) void resumeSupplements(currentSessionId)
  }, [loading, currentSessionId, resumeSupplements])
  useEffect(() => () => {
    // 组件卸载（关窗口）也要放开暂停，不能让任务卡在边界上。
    const sessionId = pausedSessionRef.current
    pausedSessionRef.current = null
    if (sessionId) void useChatStore.getState().resumeSupplements(sessionId)
  }, [])
  // 补充面板与主输入框切换时富文本区会重挂：重新把草稿写回去。
  useEffect(() => {
    const composer = composerRef.current
    if (!composer) return
    const saved = useComposerDraftStore.getState().drafts[composerKey]
    let text = saved?.text || ''
    // 刚才在任务中点了麦克风：把转写结果接在已有文字后面。
    if (pendingSpeechRef.current) {
      text += pendingSpeechRef.current
      pendingSpeechRef.current = null
      const base = useComposerDraftStore.getState().drafts[composerKey]
      useComposerDraftStore.getState().save(composerKey, { text, attachments: base?.attachments || [] })
    }
    if (pendingSpeechRef.current === null && text !== saved?.text) composer.setPlainText(text)
    else if (saved?.html) composer.restore(saved.html)
    else composer.setPlainText(saved?.text || '')
    setHasText(Boolean(text.trim()))
    autoResize()
  }, [supplementOpen, loading, composerKey, textareaRevision, autoResize])

  // 点已提交的补充：撤回并退回补充框重新填写，不用重新打一遍。
  const handleEditPendingSupplement = async (item: PendingSupplement) => {
    if (!currentSessionId || !item.confirmed) return
    if (!(await withdrawSupplement(currentSessionId, item.id))) {
      // 已经生效的补充没法再改，聊天流里已有对应气泡。
      showNotice('这条补充已生效，无法再修改', 'info')
      return
    }
    // 后端返回的是 ContentPart（type 字段），本地附件用 kind，需要转换。
    const restored = (item.attachments || []).map(({ type, path, name }) => ({ path, name, kind: type }))
    // 面板里可能已经写了一半：保留原有内容，不覆盖。
    const existing = (readComposerText() || useComposerDraftStore.getState().drafts[composerKey]?.text || '').trim()
    const text = existing && item.text ? `${existing}\n${item.text}` : existing || item.text
    const known = new Set(attachments.map((entry) => normalizePath(entry.path)))
    const nextAttachments = [...attachments, ...restored.filter((entry) => !known.has(normalizePath(entry.path)))]
    useComposerDraftStore.getState().save(composerKey, { text, attachments: nextAttachments })
    setAttachments(nextAttachments)
    openSupplement()
    setTextareaRevision(value => value + 1)
  }
  // 任务运行中回车发送补充：不新建轮次，只向当前 run 投递约束变更。
  const handleSupplement = async () => {
    const text = readComposerText()
    if ((!text && attachments.length === 0) || !currentSessionId || savingModel || savingReasoning || rewinding || pendingAttachments > 0 || !activeModel) return
    if (pausePendingRef.current) {
      const pending = pausePendingRef.current
      pausePendingRef.current = null
      await pending
    }
    const parts: ContentPart[] = attachments.map(({kind, path, name}) => ({type: kind, path, name}))
    const quoteIds = (composerRef.current?.getQuotes() || []).map((q) => q.id)
    const ok = await sendSupplement(currentSessionId, text, parts)
    if (!ok) return
    if (quoteIds.length) useAnnotationStore.getState().markSent(quoteIds)
    pausedSessionRef.current = null
    composerRef.current?.clear()
    setHasText(false)
    setAttachments([])
    setSupplementOpen(false)
    useComposerDraftStore.getState().clear(composerKey)
    autoResize()
  }
  // 任务已结束时后端会丢弃未生效的补充：把文字和附件退回，不让用户白输。
  useEffect(() => {
    if (!rejectedSupplement) return
    // 正在编辑历史消息时先不落，否则会把编辑中的文本覆盖掉；退出编辑后再退回。
    if (editingMessage) return
    consumeRejectedSupplement(currentSessionId, rejectedSupplement.id)
    const current = readComposerText()
    const text = current.trim() ? current : rejectedSupplement.text
    // 后端返回的是 ContentPart（type 字段），本地附件用 kind，需要转换。
    const restored = (rejectedSupplement.attachments || []).map(({ type, path, name }) => ({ path, name, kind: type }))
    const nextAttachments = attachments.length ? attachments : restored
    const canStillSupplement = useChatStore.getState().loading
    if (nextAttachments !== attachments) setAttachments(nextAttachments)
    useComposerDraftStore.getState().save(composerKey, { text, attachments: nextAttachments })
    // 任务还在跑：退回补充面板，可以直接重发；否则退回主输入框当普通消息。
    if (canStillSupplement) openSupplement()
    setTextareaRevision(value => value + 1)
    showNotice(
      rejectedSupplement.reason === 'completed' ? '任务已完成，补充未生效，内容已退回' : '补充未发送，内容已退回',
      'error',
    )
    // attachments 只读最新值用不触发，避免自我循环。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rejectedSupplement, currentSessionId, consumeRejectedSupplement, editingMessage, autoResize, showNotice, composerKey])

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
    composerRef.current?.focus()
  }

  const handlePaste = async (event: React.ClipboardEvent<HTMLElement>) => {
    const api = window.electronAPI
    if (!api) return
    // 只处理文件类条目；纯文本、富文本走浏览器默认的粘贴行为。
    const items = Array.from(event.clipboardData.items).filter((item) => item.kind === 'file')
    const fromItems = items.map((item) => item.getAsFile()).filter((file): file is File => !!file)
    // 个别应用只把文件放在 files 里，items 里没有。
    const files = fromItems.length ? fromItems : Array.from(event.clipboardData.files || [])
    // 先同步滤出一批真正能当附件处理的，都不行就交给浏览器默认粘贴（否则会把文本吞掉）。
    const candidates = files.map((file) => ({
      file,
      path: api.getPathForFile(file),
      image: PASTED_IMAGE_MIME.has(file.type),
    })).filter(({ file, path, image }) => path || image || (file.name && /\.[a-z0-9]{1,8}$/i.test(file.name)))
    if (!candidates.length) {
      // 纯文本粘贴：超过阈值就落盘成附件，避免长文本常驻上下文。
      // 手动逐字输入走 onInput，不经过这里，因此不会被转成文件。
      const text = event.clipboardData.getData('text/plain')
      if (!text || text.length <= LONG_PASTE_CHAR_THRESHOLD) return
      event.preventDefault()
      setPendingAttachments(count => count + 1)
      try {
        const encoded = new TextEncoder().encode(text)
        const buffer = encoded.buffer.slice(encoded.byteOffset, encoded.byteOffset + encoded.byteLength) as ArrayBuffer
        const path = await api.saveClipboardFile(buffer, '粘贴文本.txt')
        if (!composerIsCurrent()) return
        updateAttachments(current => {
          const known = new Set(current.map(item => normalizePath(item.path)))
          if (known.has(normalizePath(path))) return current
          return [...current, { path, kind: 'file', name: '粘贴文本.txt' }]
        })
        composerRef.current?.focus()
        showNotice('长文本已保存为附件，避免占用上下文', 'info')
      } catch (error) {
        showNotice(error instanceof Error ? error.message : '长文本转附件失败', 'error')
      } finally { setPendingAttachments(count => count - 1) }
      return
    }
    event.preventDefault()
    setPendingAttachments(count => count + 1)
    const added: PathAttachment[] = []
    let failed = ''
    try {
      for (const { file, path: clipboardPath, image } of candidates) {
        try {
          // 从资源管理器复制的文件在磁盘上有真实路径，直接用，不必复制一份；
          // 邮箱附件、压缩包里的文件虽然报得出路径，但实际打不开，需要落盘。
          const diskKind = clipboardPath ? await api.pathKind(clipboardPath).catch(() => null) : null
          if (clipboardPath && diskKind) {
            const isImage = image || PASTED_IMAGE_EXTENSION.test(clipboardPath)
            added.push({
              path: clipboardPath,
              kind: isImage ? 'image' : diskKind,
              preview: isImage ? await api.readAttachmentPreview(clipboardPath).catch(() => null) || undefined : undefined,
            })
            continue
          }
          // 剪贴板里只有内容没有路径（截图、远程、压缩包里的文件）：把内容落盘成附件。
          const buffer = await file.arrayBuffer()
          if (!buffer.byteLength) continue
          const path = image
            ? await api.saveClipboardImage(buffer, file.type)
            : await api.saveClipboardFile(buffer, file.name || '粘贴文件')
          const preview = image ? await api.readAttachmentPreview(path).catch(() => null) : null
          added.push({
            path,
            kind: image ? 'image' : 'file',
            // 落盘后的文件名带时间戳前缀，展示时用原始文件名。
            name: image ? undefined : file.name || '粘贴文件',
            preview: preview || undefined,
          })
        } catch (error) {
          // 单个文件失败不影响其他文件，最后统一提示。
          failed = error instanceof Error ? error.message : '无法读取剪贴板内容'
        }
      }
      if (!composerIsCurrent()) return
      if (added.length) {
        updateAttachments((current) => {
          const known = new Set(current.map((item) => normalizePath(item.path)))
          return [
            ...current,
            ...added.filter((item) => {
              const key = normalizePath(item.path)
              if (known.has(key)) return false
              known.add(key)
              return true
            }),
          ]
        })
      }
      if (failed) showNotice(failed, 'error')
    } finally { setPendingAttachments(count => count - 1) }
  }

  const handleStop = () => {
    if (currentSessionId) void stopMessage(currentSessionId).catch(error => showNotice(error instanceof Error ? error.message : '停止失败', 'error'))
  }

  // ─── 语音输入 ───────────────────────────
  const appendTranscribedText = useCallback((text: string) => {
    if (!composerRef.current) {
      // 任务运行中主输入框是「补充说明」按钮，没有可写的输入区：
      // 先暂存，等补充面板的富文本区挂载后由回填 effect 补进去。
      pendingSpeechRef.current = text
      return
    }
    composerRef.current.insertText(text)
  }, [])

  const finishRecording = useCallback(async (cancelled: boolean) => {
    const recorder = recorderRef.current
    const pendingReady = warmupRef.current
    if (!recorder) return
    recorderRef.current = null
    warmupRef.current = null
    setRecording(false)
    if (cancelled) { recorder.cancel(); return }
    setTranscribing(true)
    // 录音已结束但服务/模型可能还没就绪：等这条链落地再转写，
    // 否则请求会阻塞在加载上（界面反而看不到进度）；链上失败说明服务起不来，别再发转写。
    let blob: Blob | null = null
    try {
      blob = await recorder.stop()
    } catch {
      setTranscribing(false)
      showNotice('录音失败，请重试', 'error')
      return
    }
    if (!blob) { setTranscribing(false); showNotice('录音太短，请重新录音', 'info'); return }
    try {
      // 服务/模型可能还在准备：等这条链落地。链上失败（服务起不来、端口没人监听）
      // 说明确实没法转写，直接报真实原因，不要再发一条注定失败的请求。
      if (pendingReady) await pendingReady
      const config = speechConfigRef.current
      if (!config) throw new Error('语音服务未配置')
      const text = await transcribeAudio(blob, {
        baseUrl: config.base_url, token: config.token, timeout: config.timeout,
      })
      if (text) appendTranscribedText(text)
      else showNotice('没有识别到内容', 'info')
    } catch (error) {
      showNotice((error as Error)?.message || '转写失败', 'error')
    } finally {
      setTranscribing(false)
    }
  }, [appendTranscribedText, showNotice])

  /**
   * 语音服务就绪链：确认服务在跑 + 拿最新连接配置。
   *
   * 每次按麦克风都走一遍，不信任前端缓存的状态：设置里刚点过「停止」时，
   * 端口已经没人监听，缓存里的「可用」只会换来一轮注定失败的预热。
   * start 本身是幂等的，服务已在运行时后端直接回「服务已在运行」。
   */
  const ensureSpeechReady = useCallback(async () => {
    try {
      await startService('asr')
    } catch (error) {
      // 线上 API 没有本机启动命令：地址可用就继续，不因为没有启停脚本而报错
      const status = await getServiceStatus('asr').catch(() => null)
      if (!status?.healthy) throw error
    }
    const config = await getServiceConfig('asr')
    speechConfigRef.current = config
    speechUsedRef.current = true
    return config
  }, [])

  const handleSpeechToggle = useCallback(async () => {
    if (recorderRef.current) {
      await finishRecording(false)
      return
    }
    if (speechStartingRef.current || transcribing) return
    speechStartingRef.current = true
    setStartingRecording(true)
    try {
      // 任务运行中先展开补充面板，说完就有地方显示。
      if (loading && !supplementOpen) openSupplement()
      closeModelSelector(); setReasoningOpen(false); setAttachmentMenuOpen(false)

      // 启动、预热与录音并行；取消或开麦失败时也要处理预热的拒绝。
      const ready = (async () => {
        await ensureSpeechReady()
        await warmupWithRetry()
      })()
      ready.catch(() => undefined)
      warmupRef.current = ready

      recorderRef.current = await startRecording({ minSeconds: 0.3 })
      setRecording(true)
    } catch (error) {
      warmupRef.current = null
      showNotice((error as Error)?.message || '无法开始录音', 'error')
    } finally {
      speechStartingRef.current = false
      setStartingRecording(false)
    }
  }, [transcribing, loading, supplementOpen, openSupplement, ensureSpeechReady, closeModelSelector, showNotice, finishRecording])
  // Esc 放弃录音；鼠标松开、移出按钮均不结束录音。
  useEffect(() => {
    if (!recording) return
    const cancel = (event: KeyboardEvent) => { if (event.key === 'Escape') void finishRecording(true) }
    document.addEventListener('keydown', cancel)
    return () => {
      document.removeEventListener('keydown', cancel)
    }
  }, [recording, finishRecording])

  // 离开应用一段时间就释放语音模型（1.1GB → 87MB）；回到应用时按麦克风会重新加载。
  // 不做“说完就卸”，因为短句往往盖不住 3 秒的加载；这里用一段宽限避开切窗口、
  // 弹文件选择框这类短暂失焦。
  useEffect(() => {
    let timer: number | null = null
    const release = () => {
      if (recorderRef.current || !speechUsedRef.current) return
      void releaseService('asr').catch(() => undefined)
    }
    const schedule = () => {
      if (timer !== null) return
      timer = window.setTimeout(() => { timer = null; release() }, BACKGROUND_RELEASE_DELAY)
    }
    const cancel = () => {
      if (timer !== null) { window.clearTimeout(timer); timer = null }
    }
    const onVisibility = () => { if (document.hidden) schedule(); else cancel() }
    window.addEventListener('blur', schedule)
    window.addEventListener('focus', cancel)
    document.addEventListener('visibilitychange', onVisibility)
    return () => {
      cancel()
      window.removeEventListener('blur', schedule)
      window.removeEventListener('focus', cancel)
      document.removeEventListener('visibilitychange', onVisibility)
    }
  }, [])

  const handleCancelEditing = () => {
    cancelEditing()
    const saved = useComposerDraftStore.getState().drafts[composerKey]
    setAttachments(saved?.attachments || [])
    if (composerRef.current) {
      if (saved?.html) composerRef.current.restore(saved.html)
      else composerRef.current.setPlainText(saved?.text || '')
    }
    autoResize()
  }

  const handleCancelSupplement = () => {
    closeSupplement()
    // 主动取消等于放弃这条补充：草稿一并清掉，不要在任务结束后落到主输入框里。
    composerRef.current?.clear()
    setHasText(false)
    setAttachments([])
    useComposerDraftStore.getState().clear(composerKey)
    autoResize()
  }

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Escape' && loading) {
      e.preventDefault()
      handleCancelSupplement()
      return
    }
    if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault()
      if (loading) void handleSupplement()
      else void handleSend()
    }
  }

  const handleSwitch = (providerId: string, modelId: string) => {
    clearNotice()
    setSavingModel(true)
    void switchModel(providerId, modelId, 'high', modelSessionId)
      .catch((err) => showNotice(err instanceof Error ? err.message : '切换模型失败', 'error'))
      .finally(() => setSavingModel(false))
    closeModelSelector()
  }

  const busy = loading
  const blocked = !activeModel || savingModel || rewinding || creating || pendingAttachments > 0 || (draftActive ? !draftProjectId : !currentSessionId)
  const disabled = blocked
  const compacting = statusText === '上下文压缩中'
  const modelLabel = activeEntry?.name || activeModel?.model_id || '请选择模型'
  const modelTooltip = activeModel ? [
    `提供商：${activeProvider?.name || '提供商已移除'}`,
    ...(activeProvider ? [`类型：${activeProvider.type === 'codebuddy' ? 'CodeBuddy' : 'OpenAI 兼容'}`] : []),
    `模型：${modelLabel}`,
    `模型 ID：${activeModel.model_id}`,
  ].join('\n') : '请选择模型'
  const showSessionStats = !draftActive && Boolean(currentSessionId) && messageSessionId === currentSessionId
  const canSubmit = hasText || attachments.length > 0
  return (
    <div className="input-bar">
      {draftActive && (
        <div className="input-bar__project-row">
          <div className="input-bar__project-control">
            <ProjectSelector projects={visibleProjects} value={draftProjectId} onChange={(projectId) => {
              useNewSessionDraftStore.getState().setProject(projectId)
              useAppStore.getState().selectProject(projectId)
            }} />
            <span className="input-bar__project-divider" aria-hidden="true" />
            <button type="button" className="input-bar__add-project" onClick={() => openProjectDialog()} title="新建项目" aria-label="新建项目">
              <Plus size={15} strokeWidth={1.8} aria-hidden="true" />
            </button>
          </div>
        </div>
      )}
      <div className={`input-bar__container${busy ? ' input-bar__container--running' : ''}`}>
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
              const name = attachment.name || displayAttachmentName(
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
                </button> : <button
                  type="button"
                  className="input-attachment__open"
                  title={`打开 ${name}`}
                  onClick={() => useWorkspaceStore.getState().open(attachment.path)}
                >
                  {attachment.kind === 'file' ? <FileText size={13} /> : <FolderOpen size={13} />}
                  <span>{name}</span>
                </button>}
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
        {busy && pendingSupplements.length > 0 && (<div className="input-bar__pending">
            {pendingSupplements.map((item) => (
              <span className="input-bar__pending-chip" key={item.id}>
                <span className="input-bar__pending-dot" aria-hidden="true" />
                <button
                  type="button"
                  className="input-bar__pending-edit"
                  onClick={() => void handleEditPendingSupplement(item)}
                  disabled={!item.confirmed}
                  title="回到补充框重新填写"
                >
                  <span className="input-bar__pending-text">{item.text || `附件 ${item.attachments?.length || 0} 个`}</span>
                  <span className="input-bar__pending-hint">{item.confirmed ? '当前步骤结束后生效' : '发送中…'}</span>
                </button>
                <button
                  type="button"
                  className="input-bar__pending-withdraw"
                  onClick={() => currentSessionId && void withdrawSupplement(currentSessionId, item.id)}
                  title="撤回补充"
                  aria-label="撤回补充"
                >
                  <X size={11} />
                </button>
              </span>
            ))}
          </div>
        )}
        {busy ? (
          supplementOpen ? (
            <div className="input-bar__supplement">
              <div className="input-bar__supplement-head">
                <span className="input-bar__supplement-title">补充说明</span>
                <span className="input-bar__supplement-note">已暂停发起新工具，当前步骤跑完即按补充调整</span>
              </div>
              <RichComposer
                ref={composerRef}
                className="input-bar__textarea input-bar__textarea--supplement"
                annotationNumbers={annotationNumbers}
                placeholder="比如：方向偏了、只看某个文件、换种做法…"
                onChange={() => {
                  setHasText(!composerRef.current?.isEmpty())
                  useComposerDraftStore.getState().save(composerKey, {
                    text: readComposerText(), attachments,
                    html: composerRef.current?.getHtml(), quotes: composerRef.current?.getQuotes(),
                  })
                }}
                onKeyDown={handleKeyDown}
                onPaste={(event) => void handlePaste(event)}
                onQuoteClick={handleQuoteClick}
                onQuoteRemove={handleQuoteRemove}
              />
              <div className="input-bar__supplement-actions">
                <button type="button" className="input-bar__supplement-cancel" onClick={handleCancelSupplement}>取消</button>
                <button type="button" className="btn btn--primary input-bar__supplement-submit" onClick={() => void handleSupplement()} disabled={!canSubmit || savingReasoning}>
                  确认补充
                </button>
              </div>
            </div>
          ) : (
            <button
              type="button"
              className="input-bar__supplement-trigger"
              onClick={openSupplement}
            >
              <MessageSquarePlus size={15} />
              <span>补充说明</span>
              <span className="input-bar__supplement-trigger-hint">追加要求、调整方向</span>
            </button>
          )
        ) : (
          <RichComposer
            ref={composerRef}
            className="input-bar__textarea"
            annotationNumbers={annotationNumbers}
            placeholder={!activeModel ? '请先配置模型...'
              : draftActive && !draftProjectId ? '请先选择项目...'
              : '输入你的问题... (Enter 发送, Shift+Enter 换行)'}
            disabled={disabled}
            onChange={() => {
              setHasText(!composerRef.current?.isEmpty())
              if (!editingMessage) useComposerDraftStore.getState().save(composerKey, {
                text: readComposerText(), attachments,
                html: composerRef.current?.getHtml(), quotes: composerRef.current?.getQuotes(),
              })
            }}
            onKeyDown={handleKeyDown}
            onPaste={(event) => void handlePaste(event)}
            onQuoteClick={handleQuoteClick}
            onQuoteRemove={handleQuoteRemove}
          />
        )}

        <div className="input-bar__footer" ref={menuRef}>
          <div className="input-bar__attachment-control">
            <button
              className="input-bar__attachment-btn"
              onClick={() => { closeModelSelector(); setReasoningOpen(false); setAttachmentMenuOpen((open) => !open) }}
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
            <ReasoningControl
              key={`${modelSessionId || 'draft'}:${activeModel?.provider_id}:${activeModel?.model_id}`}
              model={modelLabel}
              effort={reasoningEffort}
              levels={reasoningLevels}
              open={reasoningOpen}
              disabled={!activeModel || loading || savingModel}
              onToggle={() => { closeModelSelector(); setAttachmentMenuOpen(false); setReasoningOpen((open) => !open) }}
              onClose={() => setReasoningOpen(false)}
              onSave={async (effort) => {
                if (!activeModel) return
                setSavingReasoning(true)
                clearNotice()
                try {
                  await switchModel(activeModel.provider_id, activeModel.model_id, effort, modelSessionId)
                } catch (err) {
                  showNotice(err instanceof Error ? err.message : '设置思考程度失败', 'error')
                  throw err
                } finally {
                  setSavingReasoning(false)
                }
              }}
            />
            <button className="input-bar__model-btn" title={modelTooltip} onClick={() => { setAttachmentMenuOpen(false); setReasoningOpen(false); toggleModelSelector() }} disabled={loading || savingModel || savingReasoning}>
              <span className="truncate">{modelLabel}</span>
              <span className="model-selector__btn-arrow">▾</span>
            </button>

            {speechEnabled && (
              <button
                type="button"
                className={`input-bar__speech-btn${recording ? ' is-recording' : ''}`}
                onClick={() => void handleSpeechToggle()}
                disabled={(!recording && disabled) || startingRecording || transcribing}
                title={startingRecording ? '正在打开麦克风' : transcribing ? '正在识别' : recording ? '点击停止录音并转写' : '点击开始录音'}
                aria-label={startingRecording ? '正在打开麦克风' : transcribing ? '正在识别' : recording ? '点击停止录音并转写' : '点击开始录音'}
                aria-pressed={recording}
              >
                {startingRecording || transcribing ? (
                  <LoaderCircle size={17} className="input-bar__speech-spin" />
                ) : (
                  <Mic size={17} />
                )}
              </button>
            )}

            {loading ? (
              <button className="input-bar__send input-bar__send--stop" onClick={handleStop} disabled={statusText === '正在停止…'} title={statusText === '正在停止…' ? '正在停止…' : '停止'} aria-label={statusText === '正在停止…' ? '正在停止…' : '停止'}>
                <svg width="10" height="10" viewBox="0 0 10 10"><rect width="10" height="10" fill="currentColor"/></svg>
              </button>
            ) : (
              <button
                className="input-bar__send"
                onClick={() => void handleSend()}
                disabled={disabled || savingReasoning}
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
                  {models.map((model) => <ModelSelectorItem key={model.id}
                    model={model}
                    showMetadata={provider.type === 'codebuddy'}
                    active={activeModel?.provider_id === provider.id && activeModel.model_id === model.id}
                    onSelect={() => handleSwitch(provider.id, model.id)}
                  />)}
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
      <ComposerStats
        turns={showSessionStats ? turnSummaries.length : 0}
        tokens={showSessionStats ? contextTokens : null}
        limit={contextLimit}
        estimated={contextEstimated}
        cacheHitRate={showSessionStats ? cacheHitRate : null}
        summary={showSessionStats ? usageSummary : null}
      />
    </div>
  )
}

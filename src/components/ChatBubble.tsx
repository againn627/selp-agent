import { getCompaction } from '@/services/api'
import { CompactionEvent as SharedCompactionEvent, formatCompactionResult, type CompactionStep, type CompactionViewProps } from '../../shared/CompactionReview'
import ContentImages from './ContentImages'
import { agentDisplayName } from '../../shared/agentDisplay'
import { memoryEditsSummary } from '../../shared/memoryEdits'
import { ToolDetails } from '../../shared/ToolDetails'
import { memo, useEffect, useMemo, useRef, useState } from 'react'
import { marked } from 'marked'
import { deriveStatus } from '@/utils/toolStatus'
import { formatTurnTime, formatFullTime } from '@/utils/timeLabel'
import UsageCard, { usageFromRecord } from './UsageCard'
import type { UsageRecord } from '@/types'
import {
  Atom,
  Bot,
  Coins,
  BookOpen,
  ChevronDown,
  ChevronUp,
  FilePenLine,
  FilePlus2,
  FileText,
  FolderOpen,
  Image as ImageIcon,
  FolderSearch,
  GitBranch,
  Globe,
  PackagePlus,
  Pencil,
  Save,
  Search,
  Square,
  Terminal,
  Volume2,
  Wrench,
  type LucideIcon,
} from 'lucide-react'
import type { ChatBubble as ChatBubbleType } from '@/types'
import { useUIStore } from '@/stores/uiStore'
import { useAppStore } from '@/stores/appStore'
import { useSessionStore } from '@/stores/sessionStore'
import { speakText, stopSpeaking, onSpeakingChange, type SpeakState } from '@/services/speech'
import { useWorkspaceStore, workspaceTarget } from '@/stores/workspaceStore'
import { displayAttachmentName, isPastedImagePath, parseMessageAttachments } from '@/utils/messageAttachments'
import ImagePreview from './ImagePreview'
import { normalizeFileLinks } from '../../shared/fileTargets'
import { useAnnotationStore } from '@/stores/annotationStore'
import { applyMarkers } from '@/utils/annotationDom'

marked.setOptions({ breaks: false, gfm: true, async: false })

const fileLinkIcon = '<svg aria-hidden="true" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6M9 13l-2 2 2 2m6-4 2 2-2 2"/></svg>'
const copyCodeIcon = '<svg class="markdown-code-copy__icon" aria-hidden="true" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="8" y="8" width="13" height="13" rx="2"/><path d="M16 8V5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h3"/></svg>'
const copiedCodeIcon = '<svg class="markdown-code-copy__success" aria-hidden="true" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="m5 12 4 4L19 6"/></svg>'
const copyFeedbackTimers = new WeakMap<HTMLButtonElement, number>()

function showCodeCopyFeedback(button: HTMLButtonElement, message: '已复制' | '复制失败'): void {
  if (!button.isConnected) return
  const previousTimer = copyFeedbackTimers.get(button)
  if (previousTimer) window.clearTimeout(previousTimer)
  button.classList.toggle('markdown-code-copy--copied', message === '已复制')
  button.title = message
  button.setAttribute('aria-label', message)
  copyFeedbackTimers.set(button, window.setTimeout(() => {
    if (!button.isConnected) return
    button.classList.remove('markdown-code-copy--copied')
    button.title = '复制代码'
    button.setAttribute('aria-label', '复制代码')
  }, 1800))
}

function localImagePath(href: string): string | null {
  const target = workspaceTarget(href)
  return target?.kind === 'file' ? target.target : null
}

function escapeHtml(value: string): string {
  return value.replace(/[&"<>]/g, (char) => ({ '&': '&amp;', '"': '&quot;', '<': '&lt;', '>': '&gt;' })[char]!)
}

function fileNameOf(filePath: string): string {
  const parts = filePath.split(/[\\/]/)
  return parts[parts.length - 1] || filePath
}

function decodeHtml(value: string): string {
  return value.replace(/&(amp|quot|lt|gt|#39);/g, (entity) =>
    ({ '&amp;': '&', '&quot;': '"', '&lt;': '<', '&gt;': '>', '&#39;': "'" })[entity] ?? entity)
}

export function MarkdownContent({ content, className = '', basePath, annotation }: { content: string; className?: string; basePath?: string; annotation?: { sessionId?: string; messageId?: string } }) {
  const [previews, setPreviews] = useState<Record<string, string | null>>({})
  const bodyRef = useRef<HTMLDivElement>(null)
  const annotations = useAnnotationStore((state) => state.annotations)
  const annotationVersion = useAnnotationStore((state) => state.version)
  const [selectedImage, setSelectedImage] = useState<{ path: string; name: string; preview: string; remote: boolean } | null>(null)
  const pending = useRef(new Set<string>())
  // Parsing metadata must share the HTML memo lifetime. A new Set/array outside
  // the memo is empty on replayed renders, losing image loads or code copying.
  const { html, codeBlocks, localPaths } = useMemo(() => {
    const localPaths = new Set<string>()
    const codeBlocks: string[] = []
    const imageRenderer = new marked.Renderer()
    const defaultImageRenderer = imageRenderer.image.bind(imageRenderer)
    const defaultLinkRenderer = imageRenderer.link.bind(imageRenderer)
    const defaultCodeRenderer = imageRenderer.code.bind(imageRenderer)
    const defaultCodespanRenderer = imageRenderer.codespan.bind(imageRenderer)
    // File previews resolve relative references from the document's directory.
    const resolveHref = (href: string) => {
      if (!basePath || href.startsWith('#') || /^[a-z][a-z\d+.-]*:/i.test(href)) return href
      try {
        const fileUrl = 'file:///' + encodeURI(basePath.replace(/\\/g, '/')).replace(/#/g, '%23').replace(/\?/g, '%3F')
        return new URL(href.replace(/\\/g, '/'), fileUrl).href
      } catch { return href }
    }
    // Local Markdown files are documents, not executable HTML.
    if (basePath) imageRenderer.html = token => escapeHtml(token.text)
    let renderingLink = false
    imageRenderer.codespan = (token) => {
      const html = defaultCodespanRenderer(token)
      const target = workspaceTarget(token.text)
      if (renderingLink || target?.kind !== 'file') return html
      const href = encodeURI(target.target.replace(/\\/g, '/') + (target.line ? `#L${target.line}` : '')).replace(/&/g, '&amp;')
      return `<a class="markdown-file-link" href="${href}">${fileLinkIcon}${html}</a>`
    }
    imageRenderer.code = (token) => {
      const index = codeBlocks.push(token.text) - 1
      return `<div class="markdown-code-block"><button class="markdown-code-copy" type="button" data-code-index="${index}" title="复制代码" aria-label="复制代码">${copyCodeIcon}${copiedCodeIcon}</button>${defaultCodeRenderer(token)}</div>`
    }
    imageRenderer.link = (token) => {
      token = { ...token, href: resolveHref(token.href) }
      if (basePath && !/^(?:https?:|file:|mailto:|#|[a-z]:[\\/])/i.test(token.href)) return escapeHtml(token.text)
      const previousRenderingLink = renderingLink
      renderingLink = true
      let html: string
      try { html = defaultLinkRenderer(token) } finally { renderingLink = previousRenderingLink }
      if (workspaceTarget(token.href)?.kind !== 'file') return html
      return html.replace(/^<a /, '<a class="markdown-file-link" ').replace(/(<a\b[^>]*>)/, `$1${fileLinkIcon}`)
    }
    imageRenderer.image = (token) => {
      token = { ...token, href: resolveHref(token.href) }
      if (basePath && !/^(?:https?:|file:|[a-z]:[\\/]|data:image\/)/i.test(token.href)) return escapeHtml(token.text)
      const filePath = localImagePath(token.href)
      if (!filePath) return defaultImageRenderer(token)
      localPaths.add(filePath)
      const alt = escapeHtml(token.text)
      const preview = previews[filePath]
      if (preview) return `<img src="${preview}" alt="${alt}" data-local-path="${escapeHtml(filePath)}">`
      return `<span class="markdown-image-placeholder">${preview === null ? '图片无法读取' : '正在加载图片'}：${alt || escapeHtml(filePath)}</span>`
    }
    return {
      html: marked.parse(normalizeFileLinks(content), { async: false, renderer: imageRenderer }) as string,
      codeBlocks,
      localPaths,
    }
  }, [content, basePath, previews])

  useEffect(() => {
    for (const filePath of localPaths) {
      if (previews[filePath] !== undefined || pending.current.has(filePath)) continue
      pending.current.add(filePath)
      void (window.electronAPI?.readAttachmentPreview(filePath) ?? Promise.resolve(null))
        .catch(() => null)
        .then((dataUrl) => {
          pending.current.delete(filePath)
          setPreviews((current) => ({ ...current, [filePath]: dataUrl }))
        })
    }
  }, [localPaths, previews])

  useEffect(() => {
    if (!annotation?.messageId) return
    applyMarkers(bodyRef.current, annotations, (ann) => ann.message_id === annotation.messageId)
  }, [html, annotation?.messageId, annotations, annotationVersion])

  return <>
    <div
      ref={bodyRef}
      className={`markdown-body ${className}`.trim()}
      data-annotation-source={annotation?.messageId ? 'chat' : undefined}
      data-session-id={annotation?.sessionId}
      data-message-id={annotation?.messageId}
      dangerouslySetInnerHTML={{ __html: html }}
      onClick={(event) => {
        const target = event.target
        if (target instanceof Element) {
          const mark = target.closest<HTMLElement>('.annotation-marker[data-annotation-id]')
          if (mark?.dataset.annotationId) {
            event.preventDefault()
            const found = annotations.find((a) => a.id === mark.dataset.annotationId)
            if (found) useAnnotationStore.getState().highlight(found.id)
            return
          }
        }
        if (!(target instanceof Element)) return
        const copyButton = target.closest<HTMLButtonElement>('button[data-code-index]')
        if (copyButton && event.currentTarget.contains(copyButton)) {
          event.preventDefault()
          const code = codeBlocks[Number(copyButton.dataset.codeIndex)]
          if (code === undefined) {
            showCodeCopyFeedback(copyButton, '复制失败')
            useUIStore.getState().showNotice('代码复制失败，请重新加载后再试', 'error')
            return
          }
          void (navigator.clipboard?.writeText(code) ?? Promise.reject())
            .then(
              () => showCodeCopyFeedback(copyButton, '已复制'),
              () => {
                showCodeCopyFeedback(copyButton, '复制失败')
                useUIStore.getState().showNotice('代码复制失败，请检查剪贴板权限', 'error')
              },
            )
          return
        }
        // 正文中的图片点击后与粘贴图片一致：弹出大图预览。
        if (target instanceof HTMLImageElement && event.currentTarget.contains(target)) {
          const src = target.getAttribute('src')
          if (!src) return
          event.preventDefault()
          const localPath = target.dataset.localPath
          setSelectedImage({
            path: localPath || src,
            name: decodeHtml(target.getAttribute('alt') || '') || (localPath ? fileNameOf(localPath) : '图片'),
            preview: src,
            remote: !localPath,
          })
          return
        }
        const link = target.closest('a')
        const href = link?.getAttribute('href')
        if (!href || !event.currentTarget.contains(link) || workspaceTarget(href)?.kind !== 'file') return
        event.preventDefault()
        useWorkspaceStore.getState().open(href)
      }}
    />
    {selectedImage && <ImagePreview
      path={selectedImage.path}
      name={selectedImage.name}
      preview={selectedImage.preview}
      remote={selectedImage.remote}
      onClose={() => setSelectedImage(null)}
    />}
  </>
}

const PLAN_TOOL_NAMES = ['plan']

type PlanStep = { id?: string; name?: string; status?: string }

// 后端 plan 工具的结果文本是权威的全量步骤（update 只回传增量参数），
// 格式见 selp_agent/plan_format.py 的 STEP_LINE_TEMPLATE。
const PLAN_STEP_ICONS: Record<string, string> = { '✓': 'completed', '▶': 'in_progress', '○': 'pending', '–': 'skipped' }

function parsePlanSteps(result: string): PlanStep[] {
  const steps: PlanStep[] = []
  for (const line of result.split('\n')) {
    const matched = line.match(/^\s*([✓▶○–])\s*\[([^\]]*)\]\s*(.*)$/)
    if (!matched) continue
    steps.push({ id: matched[2], name: matched[3].trim(), status: PLAN_STEP_ICONS[matched[1]] })
  }
  return steps
}

interface ToolDisplayConfig {
  label: string
  icon: LucideIcon
}

const TOOL_DISPLAY: Record<string, ToolDisplayConfig> = {
  'browser.tabs': {label:'管理网页标签',icon:Globe},
  'browser.navigate': {label:'打开网页',icon:Globe},
  'browser.read': {label:'读取页面',icon:Globe},
  'browser.screenshot': {label:'网页截图',icon:ImageIcon},
  'browser.click': {label:'点击页面',icon:Globe},
  'browser.input': {label:'填写内容',icon:FilePenLine},
  'browser.key': {label:'按键',icon:Wrench},
  'browser.scroll': {label:'滚动页面',icon:Globe},
  'browser.wait': {label:'等待页面',icon:Wrench},
  wait: {label:'等待',icon:Wrench},
  request_user_input: {label:'请求用户填写',icon:Wrench},
  credentials: {label:'管理密码',icon:Wrench},
  extension_tools: {label:'查询扩展工具',icon:PackagePlus},
  run_shell: { label: '执行命令', icon: Terminal },
  manage_background_process: { label: '管理后台进程', icon: Terminal },
  read_file: { label: '读取文件', icon: FileText },
  read_image: { label: '读取图片', icon: ImageIcon },
  write_file: { label: '写入文件', icon: FilePlus2 },
  edit_file: { label: '编辑文件', icon: FilePenLine },
  list_files: { label: '浏览目录', icon: FolderOpen },
  glob_files: { label: '查找文件', icon: FolderSearch },
  grep_files: { label: '搜索内容', icon: Search },
  web_fetch: { label: '获取网页', icon: Globe },
  call_agent: { label: '调用子 Agent', icon: Bot },
  list_agents: { label: '查询子 Agent', icon: Bot },
  install_skill: { label: '安装技能', icon: PackagePlus },
  save_as_skill: { label: '保存技能', icon: Save },
  read_skill: { label: '读取技能', icon: BookOpen },
  read_context_docs: { label: '读取交接资料', icon: BookOpen },
  correct_context: { label: '纠正交接资料', icon: BookOpen },
  update_context_doc: { label: '暂存交接资料', icon: BookOpen },
  finish_compaction: { label: '提交交接摘要', icon: BookOpen },
  read_builtin_doc: { label: '读取内置文档', icon: BookOpen },
  read_memory: { label: '读取记忆', icon: BookOpen },
  save_memory: { label: '保存记忆', icon: Save },
  history_search: { label: '检索历史', icon: Search },
  read_conversation_turns: { label: '读取历史轮次', icon: BookOpen },
  read_call_records: { label: '读取调用记录', icon: FileText },
  plan: { label: '更新计划', icon: Wrench },
}

type ToolArgs = Record<string, unknown>

function previewValue(value: unknown): string {
  if (typeof value === 'string') return value.replace(/\s+/g, ' ').trim()
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)
  if (Array.isArray(value)) return value.map(previewValue).filter(Boolean).join(', ')
  if (value && typeof value === 'object') return JSON.stringify(value)
  return ''
}

function joinPreview(...values: unknown[]): string {
  return values.map(previewValue).filter(Boolean).join(' · ')
}

function formatMemoryScope(scope: unknown): string {
  if (scope === 'global') return '全局记忆'
  if (scope === 'project') return '项目记忆'
  return previewValue(scope)
}

function formatToolArgsPreview(toolName: string, rawArgs?: string): string {
  if (!rawArgs) return ''

  let args: ToolArgs
  try {
    const parsed = JSON.parse(rawArgs)
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return ''
    args = parsed as ToolArgs
  } catch {
    return ''
  }

  let preview = ''
  switch (toolName) {
    case 'edit_file': {
      const edits = Array.isArray(args.edits) ? args.edits : []
      // 顶层 path 是默认文件，edits 项内的 path 覆盖它
      const defaultPath = previewValue(args.path)
      const files = [...new Set(edits.map((edit) => previewValue(edit?.path) || defaultPath).filter(Boolean))]
      preview = files.length > 1 ? `${files[0]} 等 ${files.length} 个文件` : files[0] || ''
      break
    }
    case 'run_shell':
      preview = previewValue(args.command)
      break
    case 'manage_background_process':
      preview = joinPreview(args.action, args.command, args.process_id)
      break
    case 'read_file': {
      const path = previewValue(args.path)
      const offset = typeof args.offset === 'number' ? args.offset : 1
      // 历史记录里可能是 lines，也可能是模型常用的 limit
      const rawLines = typeof args.lines === 'number' ? args.lines : args.limit
      const lines = typeof rawLines === 'number' ? rawLines : 0
      const range = lines > 0 ? `第 ${offset}-${offset + lines - 1} 行` : ''
      preview = joinPreview(path, range)
      break
    }
    case 'write_file':
    case 'list_files':
    case 'read_image':
      preview = previewValue(args.path)
      break
    case 'glob_files':
      preview = joinPreview(args.pattern, args.path)
      break
    case 'grep_files':
      preview = joinPreview(args.pattern, args.path, args.file_type)
      break
    case 'web_fetch':
      preview = previewValue(args.url)
      break
    case 'call_agent':
      preview = previewValue(args.task)
      break
    case 'list_agents':
      preview = `${args.agent_type === 'history' ? '记忆检索' : '项目探索'}${args.agent_id ? ' · 任务历史' : ''}`
      break
    case 'install_skill':
      preview = previewValue(args.source_dir)
      break
    case 'save_as_skill': {
      const skillMd = typeof args.skill_md === 'string' ? args.skill_md : ''
      preview = skillMd.match(/^name:\s*(.+)$/m)?.[1]?.trim() || ''
      break
    }
    case 'read_context_docs':
      preview = Array.isArray(args.names) && args.names.length ? args.names.join('、') : '事项索引'
      break
    case 'finish_compaction':
      preview = previewValue(args.summary) || '使用已暂存的主摘要'
      break
    case 'update_context_doc':
    case 'correct_context':
    case 'read_builtin_doc':
      preview = previewValue(args.name)
      break
    case 'read_skill':
      preview = previewValue(args.skill_name)
      break
    case 'read_memory':
      preview = formatMemoryScope(args.scope)
      break
    case 'save_memory': {
      preview = joinPreview(formatMemoryScope(args.scope), memoryEditsSummary(args.edits))
      break
    }
    default:
      preview = Object.values(args).slice(0, 2).map(previewValue).filter(Boolean).join(' · ')
  }

  return preview.length > 120 ? `${preview.slice(0, 120)}...` : preview
}

export function extensionOperation(bubble: ChatBubbleType) {
  if(bubble.tool_name !== 'extension_call') return {name:bubble.tool_name||'',args:bubble.tool_args}
  try {const args=JSON.parse(bubble.tool_args||'{}');return {name:`${args.extension}.${args.tool}`,args:JSON.stringify(args.arguments||{})}}
  catch{return {name:'extension_call',args:bubble.tool_args}}
}

interface Props {
  bubble: ChatBubbleType
  showMeta?: boolean
  canEdit?: boolean
  onEdit?: () => void
  canFork?: boolean
  onFork?: () => void
  /** 本轮 token 用量，展示在助手回复的操作栏。 */
  usage?: UsageRecord
}

const COLLAPSED_USER_MESSAGE_HEIGHT = 200

function UserBubble({ bubble, showMeta, canEdit, onEdit }: Props) {
  const textRef = useRef<HTMLDivElement>(null)
  const annotations = useAnnotationStore((state) => state.annotations)
  const annotationVersion = useAnnotationStore((state) => state.version)
  const userMessageId = bubble.message_id ? String(bubble.message_id) : undefined
  const currentSessionId = useSessionStore((state) => state.currentSessionId)
  const [expanded, setExpanded] = useState(false)
  const [collapsible, setCollapsible] = useState(false)
  const parsed = parseMessageAttachments(bubble.content, bubble.attachments)
  const [imagePreviews, setImagePreviews] = useState<Record<string, string>>({})
  const [selectedImage, setSelectedImage] = useState<{ path: string; name: string } | null>(null)

  useEffect(() => {
    let disposed = false
    const imageAttachments = parsed.attachments.filter((attachment) => attachment.kind === 'image')
    if (!window.electronAPI || imageAttachments.length === 0) {
      setImagePreviews({})
      return () => { disposed = true }
    }
    void Promise.all(imageAttachments.map(async (attachment) => ({
      path: attachment.path,
      preview: await window.electronAPI!.readAttachmentPreview(attachment.path),
    }))).then((items) => {
      if (disposed) return
      setImagePreviews(Object.fromEntries(items.filter((item) => item.preview).map((item) => [item.path, item.preview!])))
    }).catch(() => undefined)
    return () => { disposed = true }
  }, [bubble.content, bubble.attachments])

  useEffect(() => {
    if (!userMessageId) return
    applyMarkers(textRef.current, annotations, (ann) => ann.message_id === userMessageId)
  }, [userMessageId, annotations, annotationVersion, parsed.text])

  useEffect(() => {
    setExpanded(false)
    const element = textRef.current
    if (!element) return
    const measure = () => setCollapsible(element.scrollHeight > COLLAPSED_USER_MESSAGE_HEIGHT + 1)
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(element)
    return () => observer.disconnect()
  }, [bubble.content, bubble.attachments])

  return (
    <div className={`bubble bubble--user${bubble.supplement ? ' bubble--supplement' : ''}`}>
      {bubble.supplement && <span className="bubble__supplement-tag">补充</span>}
      <div className="bubble__surface">
        <div
          ref={textRef}
          className={`user-message__content ${expanded ? '' : 'bubble__text--collapsed'}`}
          data-annotation-source={userMessageId ? 'chat' : undefined}
          data-session-id={bubble.session_id || currentSessionId || undefined}
          data-message-id={userMessageId}
          onClick={(event) => {
            const mark = (event.target as Element)?.closest?.('.annotation-marker[data-annotation-id]') as HTMLElement | null
            if (!mark?.dataset.annotationId) return
            event.preventDefault()
            const found = annotations.find((a) => a.id === mark.dataset.annotationId)
            if (found) useAnnotationStore.getState().highlight(found.id)
          }}
        >
          {parsed.attachments.length > 0 && (
            <div className="user-message__attachments">
              {parsed.attachments.map((attachment, index) => {
                const name = attachment.name || displayAttachmentName(
                  attachment.path,
                  attachment.kind === 'image'
                    ? parsed.attachments.slice(0, index + 1).filter((item) => isPastedImagePath(item.path)).length
                    : 1,
                )
                const content = <>
                  {attachment.kind === 'image'
                    ? imagePreviews[attachment.path]
                      ? <img className="user-message__attachment-preview" src={imagePreviews[attachment.path]} alt="" />
                      : <ImageIcon size={13} />
                    : attachment.kind === 'file' ? <FileText size={13} /> : <FolderOpen size={13} />}
                  <span>{name}</span>
                </>
                return attachment.kind === 'image'
                  ? <button type="button" className="user-message__attachment user-message__attachment--image" key={`${attachment.kind}:${attachment.path}`} title={`查看 ${name}`} onClick={() => setSelectedImage({ path: attachment.path, name })}>{content}</button>
                  : <button type="button" className="user-message__attachment" key={`${attachment.kind}:${attachment.path}`} title={attachment.path} onClick={() => useWorkspaceStore.getState().open(attachment.path)}>{content}</button>
              })}
            </div>
          )}
          {parsed.text && <div className="bubble__text">{parsed.text}</div>}
        </div>
        {collapsible && (
          <div className="user-message__toggle-row">
            <button
              className="user-message__toggle"
              onClick={() => setExpanded(!expanded)}
              aria-expanded={expanded}
            >
              {expanded ? '收起' : '显示全部'}
              {expanded ? <ChevronUp size={14} /> : <ChevronDown size={14} />}
            </button>
          </div>
        )}
      </div>
      {showMeta && <MessageMeta content={bubble.content} timestamp={bubble.created_at} canEdit={canEdit} onEdit={onEdit} />}
      {selectedImage && <ImagePreview path={selectedImage.path} name={selectedImage.name} preview={imagePreviews[selectedImage.path]} onClose={() => setSelectedImage(null)} />}
    </div>
  )
}

function formatMessageTime(timestamp?: number): string {
  // 今天只显示时:分，非今天带上日期，避免历史消息看起来像今天的。
  // 流式中的新消息还没有 created_at，回退到当前时间。
  return formatTurnTime(timestamp ?? Date.now() / 1000)
}

function MessageMeta({ content, timestamp, canEdit, onEdit, canFork, onFork, assistant = false, usage }: {
  content: string
  timestamp?: number
  canEdit?: boolean
  onEdit?: () => void
  canFork?: boolean
  onFork?: () => void
  assistant?: boolean
  usage?: UsageRecord
}) {
  const [copied, setCopied] = useState(false)
  const [speakState, setSpeakState] = useState<SpeakState>('idle')
  const speakKey = useRef(`speak-${Math.random().toString(36).slice(2)}`)
  const speechEnabled = useAppStore((state) => state.config?.ui?.speech_enabled) !== false

  useEffect(() => onSpeakingChange((key, state) => {
    if (key === speakKey.current) setSpeakState(state)
  }), [])

  const handleCopy = async () => {
    await navigator.clipboard.writeText(content)
    setCopied(true)
    window.setTimeout(() => setCopied(false), 1600)
  }

  return (
    <div className="message-meta">
      <time title={timestamp ? formatFullTime(timestamp) : undefined}>{formatMessageTime(timestamp)}</time>
      <button className="message-meta__copy" onClick={handleCopy} title="复制内容" aria-label="复制内容">
        <span className="message-meta__copy-icon" aria-hidden="true" />
        <span>{copied ? '已复制' : '复制'}</span>
      </button>
      {assistant && speechEnabled && content && (() => {
        const busy = speakState !== 'idle'
        return (
          <button
            className={`message-meta__speak ${busy ? 'message-meta__speak--active' : ''}`}
            onClick={() => { if (busy) stopSpeaking(); else void speakText(content, speakKey.current) }}
            title={busy ? '停止播报' : '播报这条回复'}
            aria-label={busy ? '停止播报' : '播报这条回复'}
          >
            {busy ? <Square size={11} fill="currentColor" /> : <Volume2 size={12} />}
            <span>{speakState === 'loading' ? '合成中…' : busy ? '停止' : '播报'}</span>
          </button>
        )
      })()}
      {canFork && (
        <button className="message-meta__fork" onClick={onFork} title="在新会话中分支" aria-label="在新会话中分支">
          <GitBranch size={12} />
          <span>分支</span>
        </button>
      )}
      {canEdit && (
        <button className="message-meta__edit" onClick={onEdit} title="编辑并重新发送" aria-label="编辑并重新发送">
          <Pencil size={12} />
          <span>编辑</span>
        </button>
      )}
      {assistant && usage && Number.isFinite(usage.prompt_tokens) && (
        <UsageCard data={usageFromRecord(usage)} title="本轮 Token 用量">
          <span className="message-meta__usage" role="img" aria-label="本轮 token 总消耗，悬停查看明细"
            title={`本轮消耗 ${(usage.prompt_tokens + usage.completion_tokens).toLocaleString('zh-CN')} tok（输入 ${usage.prompt_tokens.toLocaleString('zh-CN')} · 输出 ${usage.completion_tokens.toLocaleString('zh-CN')}）`}>
            <Coins size={13} strokeWidth={1.7} aria-hidden="true" />
            <span>消耗 {((usage.prompt_tokens + usage.completion_tokens) / 1000).toFixed(1)}k</span>
          </span>
        </UsageCard>
      )}
    </div>
  )
}

function ChatBubbleInner({ bubble, showMeta = true, canEdit, onEdit, canFork, onFork, usage }: Props) {
  if (bubble.role === 'user') return <UserBubble bubble={bubble} showMeta={showMeta} canEdit={canEdit} onEdit={onEdit} />

  if (bubble.role === 'assistant') {
    const content = bubble.content || (bubble.loading ? '正在生成...' : '')
    return (
      <div className="bubble bubble--assistant">
        <MarkdownContent content={content} className="bubble__text" annotation={{ sessionId: bubble.session_id || useSessionStore.getState().currentSessionId || undefined, messageId: bubble.message_id ? String(bubble.message_id) : undefined }} />
        {showMeta && !bubble.loading && <MessageMeta content={bubble.content} timestamp={bubble.created_at} canFork={canFork} onFork={onFork} usage={usage} assistant />}
      </div>
    )
  }

  if (bubble.role === 'thinking') return <ThinkingCard content={bubble.content} loading={bubble.loading} />
  if (bubble.role === 'tool' && bubble.tool_name && PLAN_TOOL_NAMES.includes(bubble.tool_name)) return <PlanCard bubble={bubble} />
  if (bubble.role === 'tool') return <ToolCard bubble={bubble} />
  if (bubble.compaction_id) return <CompactionEvent compaction={bubble.compaction!} load={getCompaction} />
  if (bubble.role === 'sub_agent') return <SubAgentCard bubble={bubble} />
  return null
}

export default memo(ChatBubbleInner)

function DisclosureIcon({ expanded }: { expanded: boolean }) {
  return <span className={`disclosure-icon ${expanded ? 'disclosure-icon--open' : ''}`} aria-hidden="true" />
}

function ThinkingCard({ content, loading }: { content: string; loading?: boolean }) {
  const [expanded, setExpanded] = useState(false)
  return (
    <div className="process-item">
      <button className="process-item__header" onClick={() => setExpanded(!expanded)} aria-expanded={expanded}>
        <span className="process-item__tool-icon" aria-hidden="true">
          <Atom size={14} strokeWidth={1.8} />
        </span>
        <span>{loading ? '正在思考' : '思考完成'}</span>
      </button>
      {expanded && content && <div className="process-item__body process-item__body--thinking">{content}</div>}
    </div>
  )
}

function PlanCard({ bubble }: { bubble: ChatBubbleType }) {
  let action = ''
  let planName = ''
  let argSteps: PlanStep[] = []

  try {
    const args = JSON.parse(bubble.tool_args || '{}')
    action = args.action || ''
    planName = args.plan_name || ''
    if (Array.isArray(args.steps)) argSteps = args.steps
  } catch { /* ignore malformed tool arguments */ }

  const result = bubble.tool_result || ''
  // update 的参数是增量，必须用结果里的全量步骤，否则只显示被修改的那几条。
  const steps = parsePlanSteps(result)
  const shownSteps = steps.length ? steps : argSteps
  if (!planName) {
    const nameMatch = result.match(/计划(?:已创建|已更新|已完成|已停止):\s*([^\n]+)/)
    if (nameMatch) planName = nameMatch[1].trim()
  }

  const [expanded, setExpanded] = useState(false)
  const isError = deriveStatus(bubble.code) === 'error'
  // 跳过的步骤划掉展示，但不计入完成数和进度，避免“2/4 已完成”这种矛盾观感。
  const countedSteps = shownSteps.filter((step) => step.status !== 'skipped')
  const completedCount = countedSteps.filter((step) => step.status === 'completed').length
  const state = isError
    ? 'error'
    : deriveStatus(bubble.code) === 'cancelled'
      ? 'stopped'
      : action === 'finish' || /计划已(?:自动结束|完成)/.test(result)
        ? 'completed'
        : action === 'stop' || /计划已停止/.test(result)
          ? 'stopped'
          : 'active'
  const stateLabels = {
    active: bubble.loading ? '正在创建' : '执行中',
    completed: '已完成',
    stopped: '已停止',
    error: '执行失败',
  }
  const fallbackTitles: Record<string, string> = {
    create: '新执行计划',
    update: '执行计划已更新',
    finish: '执行计划',
    stop: '执行计划',
  }
  const progress = countedSteps.length > 0 ? Math.round((completedCount / countedSteps.length) * 100) : 0
  const canExpand = shownSteps.length > 0 || isError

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
        {countedSteps.length > 0 && (
          <span className="plan-card__count">{completedCount}/{countedSteps.length}</span>
        )}
        {canExpand && <DisclosureIcon expanded={expanded} />}
      </button>

      {countedSteps.length > 0 && (
        <div className="plan-card__progress" aria-hidden="true">
          <span style={{ width: `${progress}%` }} />
        </div>
      )}

      {expanded && canExpand && (
        <div className="plan-card__body">
          {shownSteps.length > 0 && <StepList steps={shownSteps} />}
          {isError && <div className="plan-card__error">{result}</div>}
        </div>
      )}
    </section>
  )
}

function StepList({ steps }: { steps: PlanStep[] }) {
  return (
    <ul className="plan-steps">
      {steps.map((step, index) => (
        <li key={step.id || index} className={`plan-step plan-step--${step.status || 'pending'}`}>
          <span className="plan-step__icon" aria-hidden="true" />
          <span className="plan-step__name">{step.name}</span>
          {step.status === 'in_progress' && <span className="plan-step__label">进行中</span>}
          {step.status === 'skipped' && <span className="plan-step__label plan-step__label--skipped">已跳过</span>}
        </li>
      ))}
    </ul>
  )
}

const compactionToolFailed = (code?: string) => deriveStatus(code) === 'error'

function renderCompactionStep(step: CompactionStep) {
  if (step.kind === 'tool') {
    const formatted = step.result ? formatCompactionResult(step.result.content) : undefined
    return <ToolCard bubble={{
      id: step.message.id, role: 'tool', content: '', tool_name: step.message.tool_name,
      tool_args: step.message.tool_args == null ? undefined : JSON.stringify(step.message.tool_args),
      tool_result: formatted?.text, code: step.result?.code, loading: step.message.loading,
    }} rawResult={formatted?.raw} />
  }
  if (step.kind === 'thinking') return <ThinkingCard content={step.message.content} loading={step.message.loading} />
  return <ChatBubbleInner bubble={{ id: step.message.id, role: 'assistant', content: step.message.content }} showMeta={false} />
}

export function CompactionEvent(props: CompactionViewProps) {
  return <SharedCompactionEvent {...props} renderStep={renderCompactionStep} isToolFailed={compactionToolFailed} />
}

function ToolCard({ bubble, rawResult }: { bubble: ChatBubbleType; rawResult?: string }) {
  const [expanded, setExpanded] = useState(false)
  return (
    <div className="process-item">
      <button className="process-item__header" onClick={() => setExpanded(!expanded)} aria-expanded={expanded}>
        <ToolActionLabel bubble={bubble} />
      </button>
      {expanded && (bubble.tool_args || bubble.tool_result) && (
        <div className="process-item__tool-body">
          <ToolDetails args={bubble.tool_args} result={bubble.tool_result} resultChars={bubble.tool_result_chars} failed={deriveStatus(bubble.code) === 'error'} />
          {rawResult && <details className="compact-review__raw"><summary>原始返回</summary><pre>{rawResult}</pre></details>}
          {bubble.attachments?.length ? <ContentImages parts={bubble.attachments}/> : null}
        </div>
      )}
    </div>
  )
}

function toolFailureState(bubble: ChatBubbleType): { failed: boolean; commandFailed: boolean; exitCode?: number } {
  // 退出码由后端写进正文首行，前端只负责根据 code 标注状态。
  const commandFailed = bubble.code === 'COMMAND_FAILED'
  const exitCode = bubble.tool_result?.match(/退出码: (-?\d+)/)?.[1]
  return { failed: deriveStatus(bubble.code) === 'error', commandFailed, exitCode: exitCode === undefined ? undefined : Number(exitCode) }
}

export function ToolActionLabel({ bubble }: { bubble: ChatBubbleType }) {
  const operation = extensionOperation(bubble)
  const toolName = operation.name
  const display = TOOL_DISPLAY[toolName] || { label: toolName || '工具调用', icon: Wrench }
  const ToolIcon = display.icon
  const argsPreview = formatToolArgsPreview(toolName, operation.args)
  const status = deriveStatus(bubble.code)
  const { failed, commandFailed, exitCode } = toolFailureState(bubble)

  return <>
    <span className={`process-item__tool-icon${failed ? ' process-item__tool-failure' : ''}`} aria-hidden="true"><ToolIcon size={14} strokeWidth={1.8} /></span>
    <span className={`process-item__name${failed ? ' process-item__tool-failure' : ''}`}>{display.label}</span>
    {status === 'cancelled' && <span className="process-item__tool-status process-item__tool-cancelled">已取消</span>}
    {commandFailed && <span className="process-item__tool-status process-item__tool-exit">{exitCode !== undefined ? `退出码 ${exitCode}` : '退出码非零'}</span>}
    {argsPreview && <code className="process-item__preview" title={argsPreview}>{argsPreview}</code>}
  </>
}

export function countToolFailures(items: ChatBubbleType[]): number {
  return items.reduce((count, item) => count
    + (item.role === 'tool' && toolFailureState(item).failed ? 1 : 0)
    + countToolFailures(item.children || []), 0)
}

function SubAgentCard({ bubble }: { bubble: ChatBubbleType }) {
  const [expanded, setExpanded] = useState(false)
  const agentName = bubble.agent_name || agentDisplayName(bubble.content)
  const state = bubble.loading ? 'active' : bubble.status === 'success' ? 'completed' : bubble.status === 'stopped' ? 'stopped' : 'error'
  const stateLabel = { active: '运行中', completed: '已完成', stopped: '已停止', error: '执行失败' }[state]
  const hasDetails = Boolean(bubble.children?.length || bubble.final_text)
  const failures = countToolFailures(bubble.children || [])
  return (
    <div className={`process-item process-item--agent process-item--agent-${state} ${expanded ? 'process-item--agent-expanded' : ''}`}>
      <button className="process-item__header process-item__header--agent" onClick={() => setExpanded(!expanded)} aria-expanded={expanded}>
        <span className="process-item__tool-icon process-item__tool-icon--agent" aria-hidden="true">
          <Bot size={14} strokeWidth={1.8} />
        </span>
        <span className="process-item__agent-main">
          <span className="process-item__agent-heading">
            <span className="process-item__name">{agentName}</span>
            <span className={`process-item__agent-status process-item__agent-status--${state}`}>{stateLabel}</span>
            {failures > 0 && <span className="process-item__tool-status process-item__tool-failure">{failures} 个工具失败</span>}
          </span>
          {bubble.agent_task && <span className="process-item__agent-task" title={bubble.agent_task}>{bubble.agent_task}</span>}
        </span>
        <DisclosureIcon expanded={expanded} />
      </button>
      {expanded && hasDetails && (
        <div className="process-item__body process-item__children">
          {bubble.children?.map((child, index) => <ChatBubbleInner key={child.id || index} bubble={child} showMeta={false} />)}
          {bubble.final_text && (
            <MarkdownContent content={bubble.final_text} />
          )}
        </div>
      )}
    </div>
  )
}


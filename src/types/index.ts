export interface CopyContextMenuData { id: string; x: number; y: number; text: boolean; image: boolean }
export interface ContentPart { type: 'image' | 'file' | 'directory'; path: string; name?: string }
export interface WorkspaceFilePreview { kind: 'image' | 'pdf' | 'text' | 'unsupported' | 'missing' | 'error'; content: string; url?: string }
export interface BrowserTab { id: string; projectId: string; sessionId: string; url: string; title: string; back: boolean; forward: boolean }
export interface BrowserState { tabs: BrowserTab[]; activeId: string; paused: boolean; pausedSession: string; activeSessions: string[]; status: string }
export interface FormField { name: string; label: string; type: 'text' | 'textarea' | 'number' | 'select' | 'multiselect' | 'boolean' | 'password'; required?: boolean; options?: string[] }
export interface InteractionRequest { id: string; session_id: string; tool_call_id: string; title: string; message: string; fields: FormField[]; status: string }
export interface Credential { id: string; name: string; username: string; url: string; notes: string; password?: string }

// ─── Electron API ─────────────────────────────
interface ElectronAPI {
  getBackendToken: () => Promise<string>
  getAppInfo: () => Promise<{ isDevelopment: boolean }>
  browserState: () => Promise<BrowserState>
  browserLayout: (bounds: {x:number;y:number;width:number;height:number} | null, tabId?: string, preview?: {scale?:number;offsetX:number;offsetY:number;mobile?:boolean}) => Promise<void>
  browserCommand: (tool: string, args: unknown, projectId: string, sessionId: string) => Promise<unknown>
  browserControl: (action: 'takeover' | 'resume' | 'stop', sessionId?: string) => Promise<BrowserState>
  onBrowserState: (callback: (state: BrowserState) => void) => () => void

  apiGet: (endpoint: string) => Promise<any>
  apiPost: (endpoint: string, body: unknown) => Promise<any>
  apiPut: (endpoint: string, body: unknown) => Promise<any>
  apiDelete: (endpoint: string) => Promise<any>
  apiPatch: (endpoint: string, body: unknown) => Promise<any>
  apiStream: (id: string, endpoint: string, callbacks: {
    onChunk: (text: string) => void
    onEnd: () => void
    onError: (message: string) => void
  }) => () => void
  getBackendUrl: () => Promise<string>
  openExternal: (url: string) => Promise<void>
  openWorkspaceExternal: (url: string) => Promise<void>
  revealWorkspaceFile: (path: string) => Promise<void>
  onCopyContextMenu: (callback: (menu: CopyContextMenuData) => void) => () => void
  copyContext: (id: string, kind: 'text' | 'image') => Promise<void>
  readWorkspaceFile: (path: string) => Promise<WorkspaceFilePreview>
  onWorkspaceLink: (callback: (url: string) => void) => () => void
  logError: (message: string) => void
  notifyTaskCompleted: (sessionId: string, title: string, currentTaskVisible: boolean) => void
  notifyTaskFailed: (sessionId: string, title: string, currentTaskVisible: boolean) => void
  notifyInputRequired: (sessionId: string, title: string, sessionTitle: string) => void
  onTaskNotificationClick: (callback: (sessionId: string) => void) => () => void
  trayShowWindow: () => void
  trayQuit: () => void
  minimizeWindow: () => Promise<void>
  maximizeWindow: () => Promise<void>
  closeWindow: () => Promise<void>
  onCloseRequest: (callback: () => void) => () => void
  submitCloseChoice: (action: 'ask' | 'quit' | 'tray', remember: boolean) => void
  setTaskBadge: (payload: { count: number; image: string } | null) => Promise<void>
  selectDirectory: () => Promise<string | null>
  selectAttachments: (kind: 'file' | 'directory' | 'image', defaultPath?: string) => Promise<string[]>
  saveClipboardImage: (data: ArrayBuffer, mimeType: string) => Promise<string>
  getPathForFile: (file: File) => string
  saveClipboardFile: (data: ArrayBuffer, name: string) => Promise<string>
  pathKind: (path: string) => Promise<'file' | 'directory' | null>
  readAttachmentPreview: (path: string, fullSize?: boolean) => Promise<string | null>
  openDevTools: () => Promise<void>
  reload: () => Promise<void>
  selectBackground: () => Promise<{ name: string; url: string } | null>
  removeBackground: (name: string) => Promise<void>
}
declare global {
  interface Window { electronAPI?: ElectronAPI }
}

// ─── Session ──────────────────────────────────
export interface Session {
  id: string
  project_id: string
  title: string
  running?: boolean
  created_at?: number
  updated_at?: number
  /** 最后一条消息的时间（秒），会话列表按它排序、按它显示时间。 */
  last_message_at?: number
  archived_at?: number | null
  preview?: string
}

// ─── Run（一次发消息/重试的执行，权威终态以后端 runs 表为准） ───
export interface RunInfo {
  id: string
  /** running / completed / cancelled / error；历史数据可能是其他字符串。 */
  status: string
  attempt_no: number
  error?: string | null
  started_at: number
  finished_at?: number | null
}

// ─── Message ──────────────────────────────────
export type MessageRole = 'user' | 'assistant' | 'tool' | 'tool_result' | 'thinking' | 'sub_agent'
export interface Message {
  id: number
  role: MessageRole
  content: string
  kind?: string
  tool_name?: string
  tool_args?: string | Record<string, unknown>
  code?: string
  attachments?: ContentPart[]
  event_ids?: string[]
  tool_result?: string
  tool_call_id?: string
  created_at?: number
  sub_session_id?: string
  sub_agent_status?: string
  sub_agent_type?: string
  sub_agent_messages?: Message[]
  /** 库里完整字符数：大于 content 长度说明正文被后端截断。 */
  content_chars?: number
  /** 子 Agent 的工具结果被后端合到 tool_call 消息上，长度标记也挂在这条上。 */
  tool_result_chars?: number
  /** 该消息所属 run（只有每轮的用户消息会绑定），用于查权威终态。 */
  attempt_no?: number
  loading?: boolean
  client_request_id?: string | null
  run_id?: string | null
}

// ─── Token 用量统计（纯 token，无价格） ─────────────────
export type UsageScene = 'chat' | 'sub_agent' | 'title' | 'compact' | 'memory'

export interface UsageRecord {
  id: number
  scene: UsageScene
  owner_key: string
  run_id: string | null
  session_id: string | null
  project_id: string | null
  provider_id: string | null
  model_id: string | null
  created_at: number
  prompt_tokens: number
  completion_tokens: number
  cached_tokens: number
  request_count: number
  system_prompt_tokens: number
  history_tokens: number
  tools_tokens: number
  input_user_tokens: number
  breakdown_estimated: number
  status: string
  extra: Record<string, unknown>
  /** 联表带出：会话标题与这一轮用户输入（仅 records 接口） */
  session_title?: string | null
  user_input?: string | null
}

export interface UsageSummary {
  prompt_tokens: number
  completion_tokens: number
  cached_tokens: number
  rounds: number
  latest: UsageRecord | null
}

export interface UsageDaily {
  day: string
  prompt_tokens: number
  completion_tokens: number
  cached_tokens: number
  rounds: number
}

export interface UsageSceneStat {
  scene: UsageScene
  prompt_tokens: number
  completion_tokens: number
  cached_tokens: number
  count: number
}

export interface UsageSessionStat {
  session_id: string
  session_title: string | null
  prompt_tokens: number
  completion_tokens: number
  cached_tokens: number
  rounds: number
  last_at: number
}

export interface UsageRunScenes {
  records: UsageRecord[]
  total: { prompt_tokens: number; completion_tokens: number; cached_tokens: number }
}

// ─── SSE 事件 ─────────────────────────────────
export type SSEEventType =
  | 'user_message' | 'thinking_start' | 'thinking_delta' | 'thinking_end'
  | 'text_start' | 'text_delta' | 'text_end'
  | 'memory_used'
  | 'tool_call_start' | 'tool_call' | 'tool_result'
  | 'compact_start' | 'compact_end'
  | 'usage'
  | 'finished' | 'error'
  | 'cancelled'
  | 'changes_updated' | 'interaction_updated'
  | 'sub_agent_start' | 'sub_agent_end'
  | 'supplement_received' | 'supplement_applied' | 'supplement_rejected' | 'supplement_withdrawn'

export interface SSEEvent {
  event_ids?: string[]
  prompt_tokens?: number
  cached_tokens?: number | null
  completion_tokens?: number | null
  code?: string
  attachments?: ContentPart[]
  request_id?: string
  type: SSEEventType
  run_id?: string
  project_id?: string
  session_id?: string
  text?: string
  name?: string
  args_json?: string
  tool_call_id?: string
  result?: string
  error?: string
  message_id?: number
  source?: string
  agent_type?: string
  sub_session_id?: string
  parent_tool_call_id?: string
  task?: string
  status?: string
  final_text?: string
  turn?: number
  pending?: number
  id?: string
  reason?: string
}

// ─── ChatBubble（UI 状态） ────────────────────
export interface ChatBubble {
  id: number
  role: 'user' | 'assistant' | 'thinking' | 'tool' | 'sub_agent'
  content: string
  loading?: boolean
  message_id?: number
  tool_name?: string
  tool_args?: string
  code?: string
  attachments?: ContentPart[]
  event_ids?: string[]
  tool_result?: string
  /** 工具结果完整长度；大于 tool_result.length 说明已截断，界面只提示这个数字。 */
  tool_result_chars?: number
  tool_call_id?: string
  agent_type?: string
  sub_session_id?: string
  agent_task?: string
  status?: string
  final_text?: string
  thinking_content?: string
  children?: ChatBubble[]
  created_at?: number
  supplement?: boolean
  /** 这一轮执行失败的原因气泡（持久化在 messages.kind='error'）。 */
  error?: boolean
  /** 用户气泡所属 run：据此查后端权威终态渲染这一轮状态。 */
  client_request_id?: string | null
  run_id?: string | null
}

// ─── 模型提供商 ───────────────────────────────
export interface ProviderModel {
  id: string
  name: string
}

export interface OpenAIProvider {
  id: string
  type: 'openai'
  name: string
  base_url: string
  api_key: string
  models: ProviderModel[]
  temperature: number
  max_tokens: number
}

export interface CodeBuddyProvider {
  id: string
  type: 'codebuddy'
  name: string
}

export type ProviderConfig = OpenAIProvider | CodeBuddyProvider

export interface ActiveModel {
  provider_id: string
  model_id: string
  reasoning_effort?: string
}

export interface CodeBuddyStatus {
  logged_in: boolean
  site?: 'cn' | 'intl'
  nickname?: string
  enterprise_name?: string
}

export interface CodeBuddyBadge {
  label: string
  color?: string
  /** 活动说明，悬停展示。 */
  title?: string
}

export interface CodeBuddyCatalogModel {
  id: string
  name?: string
  descriptionZh?: string
  supportsReasoning?: boolean
  reasoning?: { supportedEfforts?: string[]; canDisableThinking?: boolean; defaultEffort?: string; effort?: string }
  /** 目录原始倍率，如 x0.29。 */
  credits?: string | null
  /** 当前应展示的倍率，活动生效时已是折扣价。 */
  displayCredits?: string | null
  /** 折扣前的原价，用于划线展示。 */
  originalCredits?: string | null
  creditsKind?: 'normal' | 'discount' | 'free'
  badges?: CodeBuddyBadge[]
}

export interface CodeBuddyUsageWindow {
  name: string
  used?: number
  limit?: number
  remaining?: number
  resets_at?: string
}

export interface CodeBuddyUsage {
  primary: CodeBuddyUsageWindow | null
  windows: CodeBuddyUsageWindow[]
}

// ─── Project ──────────────────────────────────
export interface ProjectConfig {
  hash_id: string
  name: string
  path: string
  auxiliary_paths: string[]
  enabled: boolean
  sort_order: number
  created_at?: number
  /** 该项目下任意会话最后一条消息的时间；没有聊天时为 null。 */
  last_active_at?: number | null
}

// ─── Config ───────────────────────────────────
export interface BackgroundConfig {
  /** 文件名，位于 backgrounds 目录；空串表示未设置背景图。 */
  name: string
  /** 遮罩浓度，30-90。 */
  scrim: number
  /** 面板模糊像素，0-30。 */
  blur: number
}

export interface AppConfig {
  agent: Record<string, unknown>
  ui?: { background?: BackgroundConfig; fontScale?: number; speech_enabled?: boolean; closeAction?: 'ask' | 'quit' | 'tray' }
  memory: {
    db_path?: string
    compact_threshold?: number
    keep_tokens?: number
    automatic_enabled?: boolean
  }
}

// ─── Memory ──────────────────────────────────
export type MemoryScope = 'global' | 'project'

export interface MemoryDocument {
  scope: MemoryScope
  content: string
  path: string
  exists: boolean
  chars: number
  revision: string
}

export interface MemoryOverview {
  global: MemoryDocument
  project: MemoryDocument
  project_hash_id: string
  project_name: string
  max_chars: number
}

export interface EventMemoryThread {
  root_title: string
  position: number
  total: number
}

export interface EventMemorySummary {
  id: string
  title: string
  snippet: string
  keywords: string[]
  project_id: string
  session_id: string
  start_message_id: number
  end_message_id: number
  at: string
  start_at: number
  use_count: number
  thread: EventMemoryThread
  created_at: number
  updated_at: number
}

export interface EventMemoryNode {
  id: string
  title: string
  at: string
  start_at: number
  end_at: string
  session_id: string
  prev_id: string
  current?: boolean
}

export interface EventMemory extends EventMemorySummary {
  body: string
  prev_id: string
  end_at: number
  next_ids: string[]
}

export interface EventMemoryThreadDetail extends EventMemoryThread {
  thread: EventMemoryNode[]
  thread_truncated: boolean
}

export interface MemoryJobRecord {
  id: string
  kind: 'remember' | 'extract_memory' | 'extract_event' | 'maintenance_memory' | 'maintenance_events' | 'recall'
  session_id: string | null
  session_title: string | null
  project_id: string | null
  task: string
  status: 'queued' | 'running' | 'completed' | 'error' | 'cancelled'
  error: string | null
  created_at: number
  updated_at: number
}

export interface MemoryJobStep {
  id: number
  kind: 'task' | 'thinking' | 'assistant' | 'tool_call' | 'tool_result' | 'error'
  content: string
  tool_name: string
  tool_args_json: string
  tool_call_id: string
  created_at: number
}

// ─── Skill ────────────────────────────────────
export interface Skill {
  name: string
  description: string
  enabled: boolean
  skill_md?: string
}

// ─── Runtime ─────────────────────────────────
export type RuntimeComponentId = 'python' | 'node' | 'shell'
export type RuntimeComponentState = 'not_installed' | 'installing' | 'ready' | 'error'

export interface RuntimeComponentStatus {
  id: RuntimeComponentId
  name: string
  status: RuntimeComponentState
  phase: 'waiting' | 'preparing' | 'downloading' | 'extracting' | 'installing' | 'verifying' | null
  version: string | null
  path: string
  managed: boolean
  error: string | null
}

export interface RuntimeStatus {
  root: string
  busy: boolean
  components: RuntimeComponentStatus[]
}

// ─── 外部服务（按能力区分） ─────────────────────

/** 一个固定能力的描述，kind 与前端固定 UI 槽位一一对应（如 asr = 麦克风按钮）。 */
export interface ServiceCapability {
  kind: string
  title: string
  hint: string
  /** 能力契约：服务必须实现哪些接口，供模型/技能自行安装服务时参考 */
  contract: string
  config_fields: string[]
}

export interface ServiceConfig {
  base_url: string
  token: string
  /** 健康检查路径；留空则不探测，能连上即视为可用 */
  health_path: string
  /** 可选：POST 到这里表示「可以干活了」（如加载模型），留空则不预热 */
  warmup_path: string
  /** 可选：POST 到这里表示「可以释放资源了」，留空则不主动释放 */
  release_path: string
  /** 可选：填了才能在这里启动，线上 API 留空 */
  start_command: string
  /** 可选：服务自带的停止脚本，与 start_command 成对；没填就不提供停止 */
  stop_command: string
  timeout: number
}

export interface ServiceStatus extends ServiceCapability {
  /** 地址能连上（任何 HTTP 响应都算） */
  reachable: boolean
  /** 没有因令牌被拒 */
  authorized: boolean
  /** health_path 返回 2xx；未配置 health_path 时等同 reachable */
  healthy: boolean
  /** 原始响应，由各能力自行解释 */
  detail: Record<string, unknown>
  error: string
  base_url: string
  health_path: string
  warmup_path: string
  release_path: string
  start_command: string
  stop_command: string
  /** 配了启动命令 */
  can_start: boolean
  /** 配了停止命令；否则界面上不给停止按钮 */
  can_stop: boolean
  process_alive: boolean
  log_file: string
}

// ─── Status ───────────────────────────────────
export interface AppStatus {
  model_name: string
  project_name: string
  is_loading: boolean
}

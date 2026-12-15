export interface Project {
  id: string
  hash_id?: string
  name: string
  path?: string
  root_path?: string
  auxiliary_paths?: string[]
  enabled?: boolean
  sort_order?: number
  last_active_at?: number | null
}

export interface Session {
  id: string
  project_id: string
  title: string
  running?: boolean
  last_message_at?: number
  created_at?: number
  archived_at?: number | null
  preview?: string
}

/** 后端 SSE 事件（与 selp-agent 现有协议一致，无 seq）。 */
export interface AgentEvent {
  type: string
  run_id?: string
  session_id?: string
  message_id?: number
  text?: string
  name?: string
  args_json?: string
  tool_call_id?: string
  result?: string
  code?: string
  error?: string
  prompt_tokens?: number
  cached_tokens?: number | null
  completion_tokens?: number | null
  /** 子 agent 事件字段。 */
  sub_session_id?: string
  parent_tool_call_id?: string
  agent_type?: string
  task?: string
  status?: string
  final_text?: string
  source?: string
  created_at?: number
  [key: string]: unknown
}

/** 一次发消息/重试的执行；权威终态以后端 runs 表为准。 */
export interface RunInfo {
  id: string
  status: string
  attempt_no: number
  error?: string | null
  started_at: number
  finished_at?: number | null
}

/** 历史消息（GET /api/sessions/{id}/messages 返回项）。 */
export interface HistoryMessage {
  id: number
  role: string
  kind: string
  content: string
  /** 该消息所属 run（每轮的用户消息绑定），用于查权威终态。 */
  loading?: boolean
  client_request_id?: string | null
  run_id?: string | null
  tool_name?: string
  /** 后端已解析成对象；子 Agent 里是 JSON 字符串。 */
  tool_args?: unknown
  tool_call_id?: string
  code?: string
  created_at?: number
  content_chars?: number
  tool_result_chars?: number
  attachments?: unknown[]
  sub_session_id?: string
  sub_agent_messages?: HistoryMessage[]
  sub_agent_type?: string
  sub_agent_name?: string
  sub_agent_status?: string
}

/**
 * 时间线条目。
 * - thinking：text 为思考正文
 * - tool：args 是调用参数（JSON 字符串），result 是结果正文（后端可能已截断）
 * 参数与结果分开存，和桌面端工具卡一致，不再拼成一段。
 */
export type TimelineKind = 'user' | 'assistant' | 'thinking' | 'tool' | 'error' | 'status' | 'agent' | 'compaction'

/** 消息附件引用：path 是后端所在电脑上的绝对路径。 */
export interface ChatAttachmentRef {
  type: 'image' | 'file' | 'directory'
  path: string
  name?: string
}

export interface TimelineItem {
  compaction?: import("../../shared/sessionSync").SyncCompaction
  key: string
  kind: TimelineKind
  label: string
  text: string
  /** 工具原始名（extension_call 已解析成 extension.tool）。 */
  toolName?: string
  args?: string
  result?: string
  code?: string
  /** 后端给出的结果完整字符数，用于提示“已截断”。 */
  resultChars?: number
  /** 用户消息是否为执行中追加的补充。 */
  supplement?: boolean
  /** 用户消息携带的附件（图片/文件/目录），后端已存到电脑上的绝对路径。 */
  attachments?: ChatAttachmentRef[]
  messageId?: number
  /** 用户气泡所属 run：据此查后端权威终态渲染这一轮状态。 */
  runId?: string | null
  /** 秒级时间戳：历史消息用后端值，实时事件用当前时间。 */
  createdAt?: number
  loading?: boolean
  /** 子 agent 卡片：任务描述、状态、子项与最终结论。 */
  agentType?: string
  agentTask?: string
  agentStatus?: string
  agentFinalText?: string
  agentChildren?: TimelineItem[]
}

export interface ModelBadge {
  label: string
  color?: string
  title?: string
}

export interface ProviderModel {
  id: string
  name?: string
  descriptionZh?: string
  /** CodeBuddy 目录：支持的思考档位，决定输入框里能选几档。 */
  reasoning?: { supportedEfforts?: string[]; canDisableThinking?: boolean; defaultEffort?: string }
  supportsReasoning?: boolean
  badges?: ModelBadge[]
  credits?: string | null
  displayCredits?: string | null
  originalCredits?: string | null
  creditsKind?: 'normal' | 'discount' | 'free'
}

export interface Provider {
  id: string
  type: string
  name: string
  /** openai 提供商才有：用于判断是否 DeepSeek（思考档位与桌面端一致）。 */
  base_url?: string
  models?: ProviderModel[]
}

export interface ActiveModel {
  provider_id: string
  model_id: string
  reasoning_effort?: string
}

export interface FormField {
  name: string
  label: string
  type: 'text' | 'textarea' | 'number' | 'select' | 'multiselect' | 'boolean' | 'password'
  required?: boolean
  options?: string[]
}

export interface InteractionRequest {
  id: string
  session_id: string
  tool_call_id: string
  title: string
  message: string
  fields: FormField[]
  status: string
  created_at?: number
}

/** 新项目草稿（兼容旧草稿态；当前新建项目已改为立即落库）。 */
export interface DraftProject {
  name: string
  path: string
  auxiliary_paths?: string[]
}

export interface SearchHit {
  message_id: number
  turn_message_id: number
  role: string
  kind: string
  tool_name?: string
  created_at: number
  snippet: string
}

export interface SearchSession {
  session_id: string
  title: string
  project_id: string
  project_name?: string
  last_at?: number
  hit_count: number
  title_match?: boolean
  hits: SearchHit[]
  archived?: boolean
  project_hidden?: boolean
}

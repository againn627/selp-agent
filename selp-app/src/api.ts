import type {
  Project, Session, HistoryMessage, AgentEvent, Provider, ProviderModel, ActiveModel, SearchSession,
  InteractionRequest, RunInfo,
} from './types'

/**
 * 远程 API 客户端。
 * - PWA 由后端同源托管，baseUrl 留空即表示当前页面 origin（零配置）。
 *   仅在需要跨源调试时才手动设置 baseUrl。
 * - token：访问码换发的短期令牌，存 localStorage
 */
const KEY_BASE = 'selp.baseUrl'
const KEY_TOKEN = 'selp.token'
const KEY_ACCESS_CODE = 'selp.accessCode'

export function getBaseUrl(): string {
  return localStorage.getItem(KEY_BASE) || ''
}
export function setBaseUrl(url: string): void {
  localStorage.setItem(KEY_BASE, url.replace(/\/+$/, ''))
}
export function getToken(): string {
  return localStorage.getItem(KEY_TOKEN) || ''
}
export function setToken(token: string): void {
  if (token) localStorage.setItem(KEY_TOKEN, token)
  else localStorage.removeItem(KEY_TOKEN)
}
export function clearAuth(): void {
  localStorage.removeItem(KEY_TOKEN)
  localStorage.removeItem(KEY_ACCESS_CODE)
}

/** 记住访问码：令牌过期/失效后用它在后台自动续期，实现“配一次长期可用”。 */
export function setAccessCode(code: string): void {
  if (code) localStorage.setItem(KEY_ACCESS_CODE, code)
  else localStorage.removeItem(KEY_ACCESS_CODE)
}

export function getAccessCode(): string {
  return localStorage.getItem(KEY_ACCESS_CODE) || ''
}

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message)
  }
}

function endpoint(path: string): string {
  // 同源托管：默认用当前页面地址，无需用户填写后端地址。
  const base = getBaseUrl() || (typeof window !== 'undefined' ? window.location.origin : '')
  if (!base) throw new Error('无法确定后端地址')
  return `${base}${path}`
}

async function req<T>(method: string, path: string, body?: unknown, signal?: AbortSignal): Promise<T> {
  const headers: Record<string, string> = {}
  const token = getToken()
  if (token) headers.Authorization = `Bearer ${token}`
  if (body !== undefined) headers['Content-Type'] = 'application/json'
  const res = await fetch(endpoint(path), {
    method,
    headers,
    body: body !== undefined ? JSON.stringify(body) : undefined,
    signal,
  })
  if (!res.ok) {
    const failure = await res.json().catch(() => null)
    if (res.status === 401) clearAuth()
    throw new ApiError(res.status, failure?.detail || `${method} ${path} 失败 (${res.status})`)
  }
  return res.json() as Promise<T>
}

export async function login(accessCode: string): Promise<{ token: string; expires_at: number }> {
  const result = await req<{ token: string; expires_at: number }>('POST', '/remote/auth/login', { access_code: accessCode })
  setToken(result.token)
  setAccessCode(accessCode)
  return result
}

export function verify(): Promise<{ valid: boolean }> {
  return req('GET', '/remote/auth/verify')
}

export interface HealthInfo {
  status: string
  app_mode: 'installed' | 'development'
  user_data_dir: string
  pid: number
  owner_pid: number
}
/** 免鉴权的健康检查，用来判断连的是安装版还是测试版（开发版）。 */
export function getHealth(): Promise<HealthInfo> {
  return req('GET', '/api/health')
}

/* ── 外部服务（语音等）── */

export function startService(kind: string): Promise<{ status: string; message?: string }> {
  return req('POST', `/api/services/${encodeURIComponent(kind)}/start`)
}

export function warmupService(kind: string): Promise<{ status: string }> {
  return req('POST', `/api/services/${encodeURIComponent(kind)}/warmup`)
}

/** 通用配置：目前只用到 ui.speech_enabled（语音模块总开关）。 */
export function getConfig(): Promise<{ ui?: { speech_enabled?: boolean } }> {
  return req('GET', '/api/config')
}

/** 文字转语音：返回 base64 编码的 WAV，由调用方解码播放。 */
export function speak(text: string): Promise<{ audio: string; content_type: string }> {
  return req('POST', '/api/services/tts/speech', { text })
}

/* ── 项目 ── */

export function listProjects(): Promise<{ projects: Project[] }> {
  return req('GET', '/api/projects')
}

/** 新建/保存项目：path 为主目录，auxiliary_paths 为辅助目录；name 为空时后端用目录名。 */
export function saveProject(input: { hash_id?: string; name: string; path: string; auxiliary_paths?: string[] }): Promise<{ hash_id: string; project: Project }> {
  return req('PUT', '/api/projects', input)
}

export interface FsEntry { name: string; path: string }
/** 只读浏览电脑上的目录：path 为空返回盘符与常用位置，否则列出该目录下的子目录。 */
export function listDirectory(path: string, includeFiles = false): Promise<{
  path: string
  parent: string | null
  entries: (FsEntry & { type: 'directory' | 'file' })[]
  drives: string[]
  quick: FsEntry[]
}> {
  return req('GET', `/api/fs/list?path=${encodeURIComponent(path)}&include_files=${includeFiles ? '1' : '0'}`)
}

export interface RemoteFile {
  kind: 'directory' | 'image' | 'video' | 'audio' | 'pdf' | 'html' | 'text' | 'unsupported'
  path: string
  name: string
  size?: number
  cache_key?: string
  version?: string
  url?: string
}

export async function openDesktopFile(path: string, signal?: AbortSignal): Promise<RemoteFile> {
  const result = await req<RemoteFile>('POST', '/api/fs/open', { path }, signal)
  return { ...result, url: result.url ? endpoint(result.url) : undefined }
}

export function setProjectEnabled(projectId: string, enabled: boolean): Promise<{ status: string; enabled: boolean }> {
  return req('PUT', `/api/projects/${encodeURIComponent(projectId)}/enabled`, { enabled })
}

export function deleteProject(projectId: string): Promise<{ status: string }> {
  return req('DELETE', `/api/projects/${encodeURIComponent(projectId)}`)
}

/* ── 会话 ── */

export function listSessions(): Promise<{ sessions: Session[] }> {
  return req('GET', '/api/sessions')
}

export function listArchivedSessions(): Promise<{ sessions: Session[] }> {
  return req('GET', '/api/sessions/archived')
}

export function createSession(projectId: string, title = '新会话', model?: ActiveModel | null): Promise<{ id: string; project_id: string; title: string }> {
  return req('POST', '/api/sessions', { project_id: projectId, title, model })
}

export function renameSession(sessionId: string, title: string): Promise<{ status: string }> {
  return req('PATCH', `/api/sessions/${encodeURIComponent(sessionId)}`, { title })
}

export function setSessionArchived(sessionId: string, archived: boolean): Promise<{ status: string; archived: boolean }> {
  return req('PUT', `/api/sessions/${encodeURIComponent(sessionId)}/archive`, { archived })
}

export function moveSession(sessionId: string, projectId: string): Promise<{ status: string; project_id: string }> {
  return req('POST', `/api/sessions/${encodeURIComponent(sessionId)}/move`, { project_id: projectId })
}

export function deleteSession(sessionId: string): Promise<{ status: string }> {
  return req('DELETE', `/api/sessions/${encodeURIComponent(sessionId)}`)
}

export function generateSessionTitle(sessionId: string, text: string): Promise<{ updated: boolean; title: string }> {
  return req('POST', `/api/sessions/${encodeURIComponent(sessionId)}/title/generate`, { text })
}

export function getMessages(sessionId: string): Promise<{ session_id: string; messages: HistoryMessage[]; has_more: boolean; runs?: RunInfo[] }> {
  return req('GET', `/api/sessions/${encodeURIComponent(sessionId)}/messages`)
}

/** 会话下所有 run 的权威终态（单独端点，供只刷会话列表/终态事件时用）。 */
export function getRuns(sessionId: string): Promise<{ session_id: string; runs: RunInfo[] }> {
  return req('GET', `/api/sessions/${encodeURIComponent(sessionId)}/runs`)
}

/** 编辑并重新发送：先把该用户消息及之后的消息回退，再正常发新文本。 */
export function rewindMessage(sessionId: string, messageId: number): Promise<{ status: string; text: string }> {
  return req('POST', `/api/sessions/${encodeURIComponent(sessionId)}/messages/${messageId}/rewind`)
}

/** 从某条消息新建分支会话（与桌面端一致）。 */
export function forkSession(sessionId: string, messageId: number): Promise<{ id: string; project_id: string; title: string }> {
  return req('POST', `/api/sessions/${encodeURIComponent(sessionId)}/fork`, { message_id: messageId })
}

/** 当前会话上下文统计：轮数由 /turns 给，tokens/缓存命中由这里给。 */
export function getContextTokens(sessionId: string): Promise<{
  tokens: number
  context_limit: number
  estimated: boolean
  cache_hit_rate: number | null
}> {
  return req('GET', `/api/sessions/${encodeURIComponent(sessionId)}/context-tokens`)
}

export function loadTurns(sessionId: string): Promise<{ session_id: string; turns: Array<{ id: number; content: string; created_at?: number }> }> {
  return req('GET', `/api/sessions/${encodeURIComponent(sessionId)}/turns`)
}

/* ── 搜索 ── */

export function searchMessages(q: string, includeTools = false): Promise<{
  query: string
  session_count: number
  hit_total: number
  sessions: SearchSession[]
  truncated: boolean
}> {
  const params = new URLSearchParams({ q, include_tools: String(includeTools) })
  return req('GET', `/api/search?${params.toString()}`)
}

/* ── 模型 ── */

export function listProviders(): Promise<{ providers: Provider[]; active: ActiveModel | null }> {
  return req('GET', '/api/providers')
}

export function getSessionModel(id: string): Promise<{ model: ActiveModel | null }> {
  return req('GET', `/api/sessions/${id}/model`)
}
export function setSessionModel(id: string, model: ActiveModel): Promise<{ model: ActiveModel }> {
  return req('PUT', `/api/sessions/${id}/model`, model)
}
export function switchModel(providerId: string, modelId: string, reasoningEffort = 'high'): Promise<{ status: string }> {
  return req('PUT', '/api/providers/active', {
    provider_id: providerId,
    model_id: modelId,
    reasoning_effort: reasoningEffort,
  })
}

/** CodeBuddy 提供商的模型目录单独一个接口（provider.models 里没有模型）。 */
export function listCodeBuddyModels(providerId: string): Promise<{ models: ProviderModel[] }> {
  return req('GET', `/api/providers/${encodeURIComponent(providerId)}/codebuddy/models`)
}

/* ── SSE ── */

/* ── 交互表单（需要用户填写） ── */

/** 跨会话列出等待填写的请求，用于通知与角标。 */
export function pendingInteractions(): Promise<{ requests: InteractionRequest[] }> {
  return req('GET', '/api/interactions/pending')
}

/** 列出某会话的交互请求。 */
export function listInteractions(sessionId: string): Promise<{ requests: InteractionRequest[] }> {
  return req('GET', `/api/sessions/${encodeURIComponent(sessionId)}/interactions`)
}

/** 提交/取消交互表单。 */
export function respondInteraction(
  sessionId: string,
  requestId: string,
  status: 'submitted' | 'cancelled',
  values: Record<string, unknown>,
  note = '',
): Promise<{ status: string }> {
  return req('POST', `/api/sessions/${encodeURIComponent(sessionId)}/interactions/${encodeURIComponent(requestId)}`, { status, values, note })
}

/** 底层 SSE：逐帧解析 data: 块，回调泛型事件。 */
async function streamSSE<T>(
  path: string,
  body: unknown,
  onEvent: (event: T) => void,
  signal: AbortSignal,
): Promise<void> {
  const headers: Record<string, string> = { Accept: 'text/event-stream' }
  const token = getToken()
  if (token) headers.Authorization = `Bearer ${token}`
  if (body !== undefined) headers['Content-Type'] = 'application/json'
  const res = await fetch(endpoint(path), {
    method: body !== undefined ? 'POST' : 'GET',
    headers,
    body: body !== undefined ? JSON.stringify(body) : undefined,
    signal,
  })
  if (!res.ok) {
    const failure = await res.json().catch(() => null)
    if (res.status === 401) clearAuth()
    throw new ApiError(res.status, failure?.detail || `SSE 失败 (${res.status})`)
  }
  if (!res.body) throw new Error('响应无数据流')
  const reader = res.body.getReader()
  const decoder = new TextDecoder('utf-8')
  let buffer = ''
  while (true) {
    const { done, value } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    // SSE 以空行分隔事件块
    let idx: number
    while ((idx = buffer.indexOf('\n\n')) >= 0) {
      const block = buffer.slice(0, idx)
      buffer = buffer.slice(idx + 2)
      const dataLines = block.split('\n').filter((line) => line.startsWith('data:'))
      if (!dataLines.length) continue
      const raw = dataLines.map((line) => line.slice(5).trimStart()).join('\n')
      try { onEvent(JSON.parse(raw) as T) } catch { /* 忽略非 JSON 数据帧 */ }
    }
  }
}

/** 运行事件流：订阅某会话本轮任务的实时事件。 */
export function openStream(
  path: string,
  body: unknown,
  onEvent: (event: AgentEvent) => void,
  signal: AbortSignal,
): Promise<void> {
  return streamSSE<AgentEvent>(path, body, onEvent, signal)
}

/** 全局状态事件：任意端的会话/运行/项目/配置变更通知。 */
export interface GlobalEvent {
  id?: number
  type: string
  ts?: number
  session_id?: string
  [key: string]: unknown
}

export function openGlobalEvents(
  after: number,
  onEvent: (event: GlobalEvent) => void,
  signal: AbortSignal,
): Promise<void> {
  return streamSSE<GlobalEvent>(`/api/events?after=${after}`, undefined, onEvent, signal)
}

/** Shared session protocol; the transport is the only platform-specific part. */
export function sessionFetch(path: string, init: RequestInit): Promise<Response> {
  return fetch(endpoint(path), { ...init, headers: { ...init.headers, Authorization: `Bearer ${getToken()}` } })
}

export function getCompaction(sessionId: string, id: string) {
  return req<import('../../shared/CompactionReview').CompactionDetail>(
    'GET', `/api/sessions/${encodeURIComponent(sessionId)}/compactions/${encodeURIComponent(id)}`)
}

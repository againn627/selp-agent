import type { Session, ProviderConfig, ProviderModel, ActiveModel, ProjectConfig, AppConfig, Skill, AppStatus, Message, MemoryOverview, MemoryScope, MemoryJobRecord, MemoryJobStep, EventMemory, EventMemorySummary, EventMemoryThreadDetail, RuntimeComponentId, RuntimeStatus, CodeBuddyStatus, CodeBuddyCatalogModel, CodeBuddyUsage, ContentPart, ServiceCapability, ServiceConfig, ServiceStatus } from '@/types'

// 用量类型在此重导出，供 chatStore 以 api.Xxx 形式引用。
export type { UsageRecord, UsageSummary, UsageDaily } from '@/types'

let backendToken = ''
export const backendHeaders = (): Record<string,string> => backendToken ? { Authorization: `Bearer ${backendToken}` } : {}

let backendUrl = import.meta.env.VITE_BACKEND_URL || `http://127.0.0.1:${import.meta.env.DEV ? 6791 : 6790}`

export async function initBackendUrl(): Promise<void> {
  if (window.electronAPI) {
    backendUrl = await window.electronAPI.getBackendUrl()
    backendToken = await window.electronAPI.getBackendToken()
  }
}
export function getBackendUrl(): string { return backendUrl }

// ─── 通用请求 ─────────────────────────────────
// Electron 主进程转发失败时，错误信息会带上 IPC 通道名，对用户没有意义。
const IPC_ERROR_PREFIX = /^Error invoking remote method '[^']*':\s*(?:Error:\s*)?/
function cleanMessage(error: unknown): unknown {
  if (!(error instanceof Error)) return error
  const message = error.message.replace(IPC_ERROR_PREFIX, '')
  if (message === error.message) return error
  const next = new Error(message)
  next.name = error.name
  return next
}

async function req<T>(method: string, endpoint: string, body?: unknown): Promise<T> {
  if (window.electronAPI) {
    const fnMap: Record<string, string> = {
      get: 'apiGet', post: 'apiPost', put: 'apiPut',
      delete: 'apiDelete', patch: 'apiPatch',
    }
    const fnName = fnMap[method.toLowerCase()]
    if (fnName) {
      const fn = (window.electronAPI as unknown as Record<string, Function>)[fnName]
      if (fn) {
        try {
          return await fn(endpoint, body)
        } catch (error) {
          throw cleanMessage(error)
        }
      }
    }
  }
  const opts: RequestInit = { method, headers: backendHeaders() }
  if (body !== undefined) {
    opts.headers = { ...backendHeaders(), 'Content-Type': 'application/json' }
    opts.body = JSON.stringify(body)
  }
  const res = await fetch(`${backendUrl}${endpoint}`, opts)
  if (!res.ok) {
    const failure = await res.json().catch(() => null)
    throw new Error(failure?.detail || `${method} ${endpoint} failed: ${res.status}`)
  }
  return res.json()
}

const get = <T>(e: string) => req<T>('GET', e)
const post = <T>(e: string, b?: unknown) => req<T>('POST', e, b)
const put = <T>(e: string, b?: unknown) => req<T>('PUT', e, b)
const patch = <T>(e: string, b?: unknown) => req<T>('PATCH', e, b)
const del = <T>(e: string) => req<T>('DELETE', e)

// ─── 健康检查 ─────────────────────────────────
export async function checkHealth(): Promise<boolean> {
  try {
    const res = await fetch(`${backendUrl}/api/health`)
    return res.ok
  } catch { return false }
}

export function getStatus(): Promise<AppStatus> {
  return get<AppStatus>('/api/status')
}

// ─── 会话 ─────────────────────────────────────
export function listSessions(): Promise<{ sessions: Session[] }> {
  return get('/api/sessions')
}
export function listArchivedSessions(): Promise<{ sessions: Session[] }> {
  return get('/api/sessions/archived')
}
export function setSessionArchived(id: string, archived: boolean): Promise<{ status: string; archived: boolean }> {
  return put(`/api/sessions/${id}/archive`, { archived })
}
export function createSession(projectId: string, title = '新会话'): Promise<{ id: string; project_id: string; title: string }> {
  return post('/api/sessions', { project_id: projectId, title })
}
export function patchSession(id: string, title: string): Promise<{ status: string }> {
  return patch(`/api/sessions/${id}`, { title })
}
export function generateSessionTitle(id: string, text: string): Promise<{ updated: boolean; title: string }> {
  return post(`/api/sessions/${id}/title/generate`, { text })
}
export function deleteSession(id: string): Promise<{ status: string }> {
  return del(`/api/sessions/${id}`)
}
export function moveSession(id: string, projectId: string): Promise<{ status: string; project_id: string }> {
  return post(`/api/sessions/${id}/move`, { project_id: projectId })
}
export function forkSession(id: string, messageId: number): Promise<{ id: string; project_id: string; title: string; message_count: number }> {
  return post(`/api/sessions/${id}/fork`, { message_id: messageId })
}
export function getContextTokens(sessionId: string): Promise<{ tokens: number; context_limit: number; estimated: boolean; cache_hit_rate: number | null }> {
  return get(`/api/sessions/${sessionId}/context-tokens`)
}

// ─── 消息 ─────────────────────────────────────
export interface MessagePage {
  session_id: string
  messages: Message[]
  has_more: boolean
  /** 会话下所有 run 的权威终态，与消息同响应返回，前端据此渲染轮次状态。 */
  runs?: import('@/types').RunInfo[]
}

export interface TurnSummary {
  id: number
  content: string
  created_at?: number
}

export function loadTurns(sessionId: string): Promise<{ session_id: string; turns: TurnSummary[] }> {
  return get(`/api/sessions/${sessionId}/turns`)
}

// ─── 全局搜索 ─────────────────────────────────
export interface SearchHit {
  /** 命中的那条消息本身。 */
  message_id: number
  /** 它所属轮次的用户消息 id（工具结果对不上任何气泡，跳转靠这个）。 */
  turn_message_id: number
  role: string
  kind: string
  tool_name: string
  created_at: number
  snippet: string
}

export interface SearchSession {
  session_id: string
  title: string
  project_id: string
  project_name: string
  last_at: number
  hit_count: number
  /** 会话标题本身命中关键词：没有片段也能点进去。 */
  title_match: boolean
  /** 已归档会话同样会被搜到；点开前先恢复，否则会话列表里没有它。 */
  archived: boolean
  /** 所属项目被隐藏；只用于展示，打开时由 activateSession 自动放开。 */
  project_hidden: boolean
  hits: SearchHit[]
}

export interface SearchResult {
  query: string
  terms: string[]
  session_count: number
  hit_total: number
  sessions: SearchSession[]
  truncated: boolean
  include_tools: boolean
  scope: 'all' | 'project'
}

export function searchMessages(params: {
  q: string; includeTools: boolean; scope?: 'all' | 'project'; projectId?: string
}): Promise<SearchResult> {
  const scope = params.scope || 'all'
  const query = new URLSearchParams({ q: params.q, scope, include_tools: String(params.includeTools) })
  if (scope === 'project' && params.projectId) query.set('project_id', params.projectId)
  return get(`/api/search?${query.toString()}`)
}

export function searchInSession(params: {
  sessionId: string; q: string; includeTools: boolean; offset: number
}): Promise<{ session_id: string; total: number; hits: SearchHit[]; next_offset: number | null }> {
  const query = new URLSearchParams({ q: params.q, include_tools: String(params.includeTools), offset: String(params.offset) })
  return get(`/api/search/session/${params.sessionId}?${query.toString()}`)
}

export interface ChangedFile {
  path: string
  status: 'added' | 'modified' | 'deleted'
  added: number
  deleted: number
  added_chars?: number | null
  deleted_chars?: number | null
  note: string
  diff?: string
}

export interface ChangeSummary {
  run_id: string
  user_message_id: number
  files: ChangedFile[]
  partial: boolean
}

export function loadChanges(sessionId: string): Promise<{ changes: ChangeSummary[] }> {
  return get(`/api/sessions/${sessionId}/changes`)
}

export function loadChangeDetail(sessionId: string, runId: string): Promise<{ files: ChangedFile[]; partial: boolean }> {
  return get(`/api/sessions/${sessionId}/changes/${runId}`)
}

export function loadMessages(sessionId: string, beforeId?: number, afterId?: number): Promise<MessagePage> {
  // afterId 给定走正向增量（只取 id > afterId），与 beforeId 的往前翻页互斥，优先 afterId。
  const query = afterId !== undefined
    ? `?after_id=${encodeURIComponent(afterId)}`
    : (beforeId === undefined ? '' : `?before_id=${encodeURIComponent(beforeId)}`)
  return get(`/api/sessions/${sessionId}/messages${query}`)
}
export function cancelMessage(sessionId: string): Promise<{ status: string }> {
  return post(`/api/sessions/${sessionId}/cancel`)
}

export function sendSupplement(sessionId: string, text: string, attachments: ContentPart[]): Promise<{ status: string; id: string }> {
  return post(`/api/sessions/${sessionId}/supplement`, { text, attachments })
}

export function withdrawSupplement(sessionId: string, itemId: string): Promise<{ status: string }> {
  return del(`/api/sessions/${sessionId}/supplement/${itemId}`)
}

/** 暂停发起新工具：已下发的那批工具、子 Agent 和流式输出继续跑完。 */
export function pauseSession(sessionId: string): Promise<{ status: string }> {
  return post(`/api/sessions/${sessionId}/pause`)
}

/** 恢复发起新工具；幂等，没在暂停时也返回 ok。 */
export function resumeSession(sessionId: string): Promise<{ status: string }> {
  return post(`/api/sessions/${sessionId}/resume`)
}
export async function rewindMessage(sessionId: string, messageId: number): Promise<{ status: string; text: string }> {
  const response = await fetch(`${backendUrl}/api/sessions/${sessionId}/messages/${messageId}/rewind`, {
    method: 'POST', headers: backendHeaders(),
  })
  if (!response.ok) {
    const body = await response.json().catch(() => null)
    throw new Error(body?.detail || `无法重新编辑消息: ${response.status}`)
  }
  return response.json()
}

// ─── 模型提供商 ──────────────────────────────
export function listProviders(): Promise<{ providers: ProviderConfig[]; active: ActiveModel | null }> {
  return get('/api/providers')
}
export function saveProviders(providers: ProviderConfig[], active: ActiveModel | null): Promise<{ status: string }> {
  return put('/api/providers', { providers, active })
}
export function switchModel(providerId: string, modelId: string, reasoningEffort = 'high'): Promise<{ status: string }> {
  return put('/api/providers/active', { provider_id: providerId, model_id: modelId, reasoning_effort: reasoningEffort })
}
export function discoverModels(baseUrl: string, apiKey: string): Promise<{ models: ProviderModel[] }> {
  return post('/api/providers/catalog', { base_url: baseUrl, api_key: apiKey })
}

// ─── CodeBuddy 模型提供方 ───────────────────
export function getCodeBuddyStatus(): Promise<CodeBuddyStatus> {
  return get('/api/providers/codebuddy/status')
}
export function startCodeBuddyLogin(site: 'cn' | 'intl'): Promise<{ state: string; auth_url: string }> {
  return post('/api/providers/codebuddy/login', { site })
}
export function pollCodeBuddyLogin(state: string): Promise<{ status: 'pending' | 'complete'; account?: CodeBuddyStatus }> {
  return get(`/api/providers/codebuddy/login/${encodeURIComponent(state)}`)
}
export function logoutCodeBuddy(): Promise<{ status: string }> {
  return post('/api/providers/codebuddy/logout')
}
export function listCodeBuddyModels(): Promise<{ models: CodeBuddyCatalogModel[] }> {
  return get('/api/providers/codebuddy/models')
}
export function getCodeBuddyUsage(): Promise<{ usage: CodeBuddyUsage | null }> {
  return get('/api/providers/codebuddy/usage')
}

// ─── 项目 ─────────────────────────────────────
export function listProjects(): Promise<{ projects: ProjectConfig[] }> {
  return get('/api/projects')
}
export function saveProject(config: { hash_id?: string; name?: string; path: string; auxiliary_paths: string[] }): Promise<{ hash_id: string; status: string }> {
  return put('/api/projects', config)
}
export function deleteProject(hashId: string): Promise<{ status: string }> {
  return del(`/api/projects/${hashId}`)
}
export function setProjectEnabled(hashId: string, enabled: boolean): Promise<{ status: string; enabled: boolean }> {
  return put(`/api/projects/${hashId}/enabled`, { enabled })
}
export function reorderProjects(projectIds: string[]): Promise<{ status: string }> {
  return put('/api/projects/order', { project_ids: projectIds })
}

// ─── 配置 ─────────────────────────────────────
export function getConfig(): Promise<AppConfig> {
  return get('/api/config')
}
export function saveConfig(config: Partial<AppConfig>): Promise<{ status: string; config: AppConfig }> {
  return put('/api/config', config)
}

// ─── 记忆 ─────────────────────────────────────
export function getMemories(projectId = 'default'): Promise<MemoryOverview> {
  return get(`/api/memories?project_id=${encodeURIComponent(projectId)}`)
}
export function saveMemory(scope: MemoryScope, content: string, projectId = 'default', expectedRevision?: string): Promise<{ status: string; memory: MemoryOverview[MemoryScope] }> {
  return put(`/api/memories/${scope}?project_id=${encodeURIComponent(projectId)}`, { content, expected_revision: expectedRevision })
}

export function listEventMemories(query = '', offset = 0, limit = 100, since = '', until = ''): Promise<{ items: EventMemorySummary[]; total: number }> {
  const params = new URLSearchParams({ query, offset: String(offset), limit: String(limit) })
  if (since) params.set('since', since)
  if (until) params.set('until', until)
  return get(`/api/event-memories?${params.toString()}`)
}
export function getEventMemory(id: string): Promise<EventMemory> {
  return get(`/api/event-memories/${id}`)
}
export function getEventThread(id: string, limit = 40): Promise<EventMemoryThreadDetail> {
  return get(`/api/event-memories/${id}/thread?limit=${limit}`)
}
export function createEventMemory(item: Partial<EventMemory>): Promise<EventMemory> {
  return post('/api/event-memories', item)
}
export function saveEventMemory(id: string, item: Partial<EventMemory>): Promise<EventMemory> {
  return put(`/api/event-memories/${id}`, item)
}
export function reconnectEventMemory(id: string, prevId: string): Promise<{ status: string }> {
  return put(`/api/event-memories/${id}/reconnect`, { prev_id: prevId })
}
export function deleteEventMemory(id: string): Promise<{ status: string }> {
  return del(`/api/event-memories/${id}`)
}
export function getMemoryJobNotifications(sessionId: string, after: number): Promise<{ jobs: { id: string; status: string; error?: string; updated_at: number }[]; pending: boolean }> {
  return get(`/api/sessions/${sessionId}/memory-jobs?after=${after}`)
}

export function listMemoryJobs(limit = 30, offset = 0): Promise<{ jobs: MemoryJobRecord[] }> {
  return get(`/api/memory-jobs?limit=${limit}&offset=${offset}`)
}

export function getMemoryJob(jobId: string): Promise<MemoryJobRecord> {
  return get(`/api/memory-jobs/${encodeURIComponent(jobId)}`)
}

export function getMemoryJobSteps(jobId: string, after = 0): Promise<{ steps: MemoryJobStep[] }> {
  return get(`/api/memory-jobs/${encodeURIComponent(jobId)}/steps?after=${after}`)
}

// ─── Skill ────────────────────────────────────
export function listSkills(): Promise<{ skills: Skill[] }> {
  return get('/api/skills')
}
export function getSkill(name: string): Promise<Skill> {
  return get(`/api/skills/${name}`)
}
export function setSkillEnabled(name: string, enabled: boolean): Promise<{ status: string; enabled: boolean }> {
  return put(`/api/skills/${name}/enabled`, { enabled })
}
export function deleteSkill(name: string): Promise<{ status: string }> {
  return del(`/api/skills/${name}`)
}

// ─── 运行环境 ────────────────────────────────
export function getRuntimeStatus(): Promise<RuntimeStatus> {
  return get('/api/runtime')
}
export function installRuntime(component: RuntimeComponentId, force: boolean): Promise<RuntimeStatus & { accepted: boolean }> {
  return post('/api/runtime/install', { component, force })
}

// ─── 外部服务 ────────────────────────────────
export function listServices(): Promise<{ services: ServiceCapability[] }> {
  return get('/api/services')
}
export function getServiceConfig(kind: string): Promise<ServiceConfig> {
  return get(`/api/services/${kind}/config`)
}
export function saveServiceConfig(kind: string, values: Partial<ServiceConfig>): Promise<ServiceConfig> {
  return put(`/api/services/${kind}/config`, values)
}
export function getServiceStatus(kind: string): Promise<ServiceStatus> {
  return get(`/api/services/${kind}/status`)
}
export function testService(kind: string, values: Partial<ServiceConfig>): Promise<ServiceStatus> {
  return post(`/api/services/${kind}/test`, values)
}

export function startService(kind: string): Promise<ServiceStatus & { started: boolean; message: string }> {
  return post(`/api/services/${kind}/start`, {})
}
export function stopService(kind: string): Promise<ServiceStatus & { stopped: boolean; message: string }> {
  return post(`/api/services/${kind}/stop`, {})
}
/** 让服务准备好干活（加载模型等）；服务未实现 warmup_path 时返回 ok: false，不影响使用。 */
export function warmupService(kind: string): Promise<{ ok: boolean; error?: string; detail?: Record<string, unknown> }> {
  return post(`/api/services/${kind}/warmup`, {})
}
/** 让服务释放占用（卸模型），进程保留。 */
export function releaseService(kind: string): Promise<{ ok: boolean; error?: string; detail?: Record<string, unknown> }> {
  return post(`/api/services/${kind}/release`, {})
}
/** 文字转语音：返回 base64 编码的 WAV，由调用方解码成 Blob 播放。 */
export function speak(kind: string, text: string): Promise<{ audio: string; content_type: string }> {
  return post(`/api/services/${kind}/speech`, { text })
}

// ─── 语音服务安装 ─────────────────────────────
export interface SpeechStatus {
  status: 'not_installed' | 'installing' | 'ready' | 'error'
  phase: 'runtime' | 'deps' | 'models' | 'done' | null
  error: string | null
  busy: boolean
  /** 安装总进度 0..100（按已下载字节估算） */
  progress: number
  data_dir: string
  log_file: string
  service?: SpeechServiceStatus
}
export interface SpeechServiceStatus {
  running: boolean
  process_alive: boolean
  pid: number | null
  base_url: string
  log_file: string
}
export function getSpeechStatus(): Promise<SpeechStatus & { service: SpeechServiceStatus }> {
  return get('/api/speech/status')
}
export function installSpeech(force = false): Promise<SpeechStatus & { accepted: boolean }> {
  return post('/api/speech/install', { force })
}
export function uninstallSpeechModels(): Promise<{ ok: boolean; removed: string[] }> {
  return post('/api/speech/uninstall', {})
}
export function startSpeech(): Promise<{ ok: boolean; message: string; running: boolean }> {
  return post('/api/speech/start', {})
}
export function stopSpeech(): Promise<{ ok: boolean; message: string; running: boolean }> {
  return post('/api/speech/stop', {})
}

export const listInteractions = (sessionId: string) => get<{requests: import('@/types').InteractionRequest[]}>(`/api/sessions/${sessionId}/interactions`)
export interface PendingInteraction { id: string; session_id: string; title: string; created_at: number }
export const listPendingInteractions = () => get<{requests: PendingInteraction[]}>('/api/interactions/pending')
export const respondInteraction = (sessionId: string, id: string, status: string, values: Record<string, unknown>, note = '') => post(`/api/sessions/${sessionId}/interactions/${id}`, {status, values, note})
// ─── 远程访问 ────────────────────────────────
/** token_ttl_hours: 1–720 有效小时；0 表示令牌永不过期（更换访问码仍会整体下线）。 */
export interface RemoteConfig { enabled: boolean; has_access_code: boolean; token_ttl_hours: number; version: number; public_base_url: string }
export interface RemoteStatus extends RemoteConfig {
  listen_all: boolean
  effectively_listening: boolean
  needs_restart: boolean
  port: number
  /** 公网 HTTPS 地址（用户配置，项目不绑定任何穿透工具）。 */
  access_address: string
  public_url: string
  https_enabled: boolean
}
export interface PublicUrlCheck { ok: boolean; status?: number; error?: string }
export interface RemoteActionResult extends RemoteStatus {}
/** 配对信息：本机专用，用于生成扫码登录二维码；https 未生效或访问码为空时 code 为空。 */
export interface RemotePairing { code: string; address: string; https_enabled: boolean }
export function getRemoteConfig(): Promise<RemoteConfig> {
  return get('/api/remote/config')
}
export function getRemoteStatus(): Promise<RemoteStatus> {
  return get('/api/remote/status')
}
export function generateRemoteCode(): Promise<RemoteConfig & { code: string }> {
  return post('/api/remote/access-code')
}
export function setRemoteCode(code: string): Promise<RemoteConfig> {
  return put('/api/remote/access-code', { code })
}
export function clearRemoteCode(): Promise<RemoteConfig> {
  return del('/api/remote/access-code')
}
export function setRemoteEnabled(enabled: boolean): Promise<RemoteActionResult> {
  return put('/api/remote/enabled', { enabled })
}
/** 设置/清除公网 HTTPS 地址（留空回退环境变量默认）。 */
export function setRemotePublicUrl(url: string): Promise<RemoteConfig> {
  return put('/api/remote/public-url', { url })
}
/** 从本机探测当前公网地址是否可达。 */
export function checkRemotePublicUrl(): Promise<PublicUrlCheck> {
  return post('/api/remote/public-url/check')
}
export function setRemoteTtl(hours: number): Promise<RemoteConfig> {
  return put('/api/remote/ttl', { hours })
}
export function getRemotePairing(): Promise<RemotePairing> {
  return get('/api/remote/pairing')
}

export const listCredentials = () => get<{credentials: import('@/types').Credential[]}>('/api/credentials')
export const getCredential = (id: string) => get<import('@/types').Credential>(`/api/credentials/${id}`)
export const saveCredential = (value: Omit<import('@/types').Credential, 'id'> & {credential_id?: string}) => post('/api/credentials', value)
export const deleteCredential = (id: string) => del(`/api/credentials/${id}`)

// ─── Token 用量统计 ─────────────────────────────────
export const getUsageSummary = (sessionId: string) => get<import('@/types').UsageSummary>(`/api/usage/session/${sessionId}/summary`)
export const getUsageByRuns = (runIds: string[]) =>
  get<{ records: Record<string, import('@/types').UsageRecord> }>(`/api/usage/by-runs?run_ids=${encodeURIComponent(runIds.join(','))}`)
type UsageRangeParams = { date_from?: string; date_to?: string; project_id?: string; model_id?: string; scene?: string }
export const getUsageDaily = (params: UsageRangeParams = {}) => {
  const q = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) if (value) q.set(key, value)
  const suffix = q.toString()
  return get<{ days: import('@/types').UsageDaily[] }>(`/api/usage/daily${suffix ? '?' + suffix : ''}`)
}
export const getUsageScenes = (params: Omit<UsageRangeParams, 'scene'> = {}) => {
  const q = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) if (value) q.set(key, value)
  const suffix = q.toString()
  return get<{ scenes: import('@/types').UsageSceneStat[] }>(`/api/usage/scenes${suffix ? '?' + suffix : ''}`)
}
export const getUsageSessions = (params: Omit<UsageRangeParams, 'scene'> = {}) => {
  const q = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) if (value) q.set(key, value)
  const suffix = q.toString()
  return get<{ sessions: import('@/types').UsageSessionStat[] }>(`/api/usage/sessions${suffix ? '?' + suffix : ''}`)
}
export const getUsageRunScenes = (runId: string) =>
  get<import('@/types').UsageRunScenes>(`/api/usage/run/${encodeURIComponent(runId)}/scenes`)
export const getUsageRecords = (params: { day?: string; session_id?: string; project_id?: string; model_id?: string; scene?: string; date_from?: string; date_to?: string; page?: number; page_size?: number } = {}) => {
  const q = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) if (value !== undefined && value !== '') q.set(key, String(value))
  const suffix = q.toString()
  return get<{ total: number; page: number; page_size: number; records: import('@/types').UsageRecord[] }>(`/api/usage/records${suffix ? '?' + suffix : ''}`)
}

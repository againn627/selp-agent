import type { Session, ModelConfig, ProjectConfig, AppConfig, Skill, AppStatus, Message, MemoryOverview, MemoryScope, RuntimeComponentId, RuntimeStatus } from '@/types'

let backendUrl = import.meta.env.VITE_BACKEND_URL || 'http://127.0.0.1:6790'

export async function initBackendUrl(): Promise<void> {
  if (window.electronAPI) {
    backendUrl = await window.electronAPI.getBackendUrl()
  }
}
export function getBackendUrl(): string { return backendUrl }

// ─── 通用请求 ─────────────────────────────────
async function req<T>(method: string, endpoint: string, body?: unknown): Promise<T> {
  if (window.electronAPI) {
    const fnMap: Record<string, string> = {
      get: 'apiGet', post: 'apiPost', put: 'apiPut',
      delete: 'apiDelete', patch: 'apiPatch',
    }
    const fnName = fnMap[method.toLowerCase()]
    if (fnName) {
      const fn = (window.electronAPI as unknown as Record<string, Function>)[fnName]
      if (fn) return fn(endpoint, body)
    }
  }
  const opts: RequestInit = { method, headers: {} }
  if (body !== undefined) {
    opts.headers = { 'Content-Type': 'application/json' }
    opts.body = JSON.stringify(body)
  }
  const res = await fetch(`${backendUrl}${endpoint}`, opts)
  if (!res.ok) throw new Error(`${method} ${endpoint} failed: ${res.status}`)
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
export function getContextTokens(sessionId: string): Promise<{ tokens: number; context_limit: number; estimated: boolean }> {
  return get(`/api/sessions/${sessionId}/context-tokens`)
}

// ─── 消息 ─────────────────────────────────────
export interface MessagePage {
  session_id: string
  messages: Message[]
  has_more: boolean
}

export interface TurnSummary {
  id: number
  content: string
  created_at?: number
}

export function loadTurns(sessionId: string): Promise<{ session_id: string; turns: TurnSummary[] }> {
  return get(`/api/sessions/${sessionId}/turns`)
}

export function loadMessages(sessionId: string, beforeId?: number): Promise<MessagePage> {
  const query = beforeId === undefined ? '' : `?before_id=${encodeURIComponent(beforeId)}`
  return get(`/api/sessions/${sessionId}/messages${query}`)
}
export function cancelMessage(sessionId: string): Promise<{ status: string }> {
  return post(`/api/sessions/${sessionId}/cancel`)
}
export async function rewindMessage(sessionId: string, messageId: number): Promise<{ status: string; text: string }> {
  const response = await fetch(`${backendUrl}/api/sessions/${sessionId}/messages/${messageId}/rewind`, {
    method: 'POST',
  })
  if (!response.ok) {
    const body = await response.json().catch(() => null)
    throw new Error(body?.detail || `无法重新编辑消息: ${response.status}`)
  }
  return response.json()
}

// ─── 模型 ─────────────────────────────────────
export function listModels(): Promise<{ models: ModelConfig[] }> {
  return get('/api/models')
}
export function getActiveModel(): Promise<ModelConfig | null> {
  return get('/api/models/active')
}
export function saveModels(models: ModelConfig[], activeId?: string): Promise<{ status: string }> {
  return put('/api/models', { models, active_id: activeId })
}
export function switchModel(modelId: string): Promise<{ status: string }> {
  return put('/api/models/active', { model_id: modelId })
}

// ─── 项目 ─────────────────────────────────────
export function listProjects(): Promise<{ projects: ProjectConfig[] }> {
  return get('/api/projects')
}
export function saveProject(config: { hash_id?: string; path: string; auxiliary_paths: string[] }): Promise<{ hash_id: string; status: string }> {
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
export function saveMemory(scope: MemoryScope, content: string, projectId = 'default'): Promise<{ status: string; memory: MemoryOverview[MemoryScope] }> {
  return put(`/api/memories/${scope}?project_id=${encodeURIComponent(projectId)}`, { content })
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

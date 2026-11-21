/**
 * 手机端本地缓存：
 * - 会话时间线：已完成时缓存最终内容，重进会话先秒显缓存、后台再静默刷新（弱网体验）。
 * - 输入框草稿：按会话 / 新会话草稿隔离，切走或关闭页面后还能恢复。
 *
 * 缓存只提升速度，不作为数据源：任何写入失败都不影响主流程。
 * 换账号（token 变化）时命名空间随之变化，避免串数据。
 */
import type { TimelineItem, ChatAttachmentRef } from './types'
import { getToken } from './api'

const NS = 'selp.cache.v1'

function scope(): string {
  // 访问码不同视为不同用户；用一个短哈希避免把 token 明文写进 key。
  const token = getToken() || ''
  let hash = 0
  for (let i = 0; i < token.length; i++) hash = ((hash << 5) - hash + token.charCodeAt(i)) | 0
  return `${NS}.${hash >>> 0}`
}

function readJson<T>(key: string): T | null {
  try {
    const raw = localStorage.getItem(key)
    return raw ? JSON.parse(raw) as T : null
  } catch {
    return null
  }
}

function writeJson(key: string, value: unknown): void {
  try { localStorage.setItem(key, JSON.stringify(value)) } catch { /* 容量满/隐私模式：忽略 */ }
}

function remove(key: string): void {
  try { localStorage.removeItem(key) } catch { /* 忽略 */ }
}

/* ── 会话时间线缓存 ── */

interface TimelineCache {
  /** 最后落库/展示的消息 id，用于判断缓存是否可能过期。 */
  lastMessageId: number
  items: TimelineItem[]
  savedAt: number
}

function timelineKey(sessionId: string): string {
  return `${scope()}.timeline.${sessionId}`
}

export function loadTimelineCache(sessionId: string): TimelineCache | null {
  const cached = readJson<TimelineCache>(timelineKey(sessionId))
  if (!cached || !Array.isArray(cached.items)) return null
  return cached
}

/** 只缓存已完成会话的最终时间线；跳过 loading 中的临时条目。 */
export function saveTimelineCache(sessionId: string, items: TimelineItem[]): void {
  const finished = items.filter((it) => !it.loading).map((it) => ({
    ...it,
    // 子 agent 的 children 也可能带 loading，顺手清掉，避免重进后卡在转圈。
    agentChildren: it.agentChildren?.filter((c) => !c.loading),
  }))
  const ids = finished.map((it) => it.messageId ?? 0).filter((id) => id > 0)
  writeJson(timelineKey(sessionId), {
    lastMessageId: ids.length ? Math.max(...ids) : 0,
    items: finished,
    savedAt: Date.now(),
  } satisfies TimelineCache)
}

export function clearTimelineCache(sessionId: string): void {
  remove(timelineKey(sessionId))
}

/* ── 输入框草稿缓存 ── */

export interface CachedDraft {
  text: string
  /** 只存路径类字段，blob 预览不落盘，恢复时再重新选/上传即可。 */
  attachments: ChatAttachmentRef[]
  savedAt: number
}

function draftKey(key: string): string {
  return `${scope()}.draft.${key}`
}

export function loadDraft(key: string): CachedDraft | null {
  const cached = readJson<CachedDraft>(draftKey(key))
  if (!cached || typeof cached.text !== 'string' || !Array.isArray(cached.attachments)) return null
  return cached
}

export function saveDraft(key: string, text: string, attachments: ChatAttachmentRef[]): void {
  if (!key) return
  writeJson(draftKey(key), { text, attachments, savedAt: Date.now() } satisfies CachedDraft)
}

export function clearDraft(key: string): void {
  if (key) remove(draftKey(key))
}

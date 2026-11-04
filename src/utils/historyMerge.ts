import type { ChatBubble } from '@/types'

/** 把更早的一页拼到现有消息前面，按 message_id 去重，并修复被分页切开的工具调用。 */
export function mergeHistory(older: ChatBubble[], current: ChatBubble[]): ChatBubble[] {
  const ids = new Set(current.map((bubble) => bubble.message_id).filter(Boolean))
  const merged = [...older.filter((bubble) => !bubble.message_id || !ids.has(bubble.message_id)), ...current]
  return mergeSplitToolBubbles(merged)
}

/**
 * 分页边界可能把 tool_call 与 tool_result 切开，两页各自解析后会留下两个同 tool_call_id
 * 的工具气泡（一个只有调用参数，一个只有结果）。这里按 tool_call_id 合并回一个。
 */
export function mergeSplitToolBubbles(bubbles: ChatBubble[]): ChatBubble[] {
  const indexByCallId = new Map<string, number>()
  const result: ChatBubble[] = []
  for (const bubble of bubbles) {
    if (bubble.role !== 'tool' || !bubble.tool_call_id) {
      result.push(bubble)
      continue
    }
    const index = indexByCallId.get(bubble.tool_call_id)
    if (index === undefined) {
      indexByCallId.set(bubble.tool_call_id, result.length)
      result.push(bubble)
      continue
    }
    const existing = result[index]
    result[index] = {
      ...existing,
      tool_name: existing.tool_name || bubble.tool_name,
      tool_args: existing.tool_args && existing.tool_args !== '{}' ? existing.tool_args : bubble.tool_args,
      tool_result: existing.tool_result || bubble.tool_result,
      // 被截断的工具结果：合并后仍要能取全文，带上全长与结果消息 id。
      tool_result_chars: existing.tool_result_chars ?? bubble.tool_result_chars,
      code: existing.code || bubble.code,
      attachments: existing.attachments || bubble.attachments,
      loading: existing.loading && bubble.loading,
      created_at: existing.created_at ?? bubble.created_at,
    }
  }
  return result
}

/** 用后端返回的最新一页替换现有消息，同时保留已经翻出来的更早历史。 */
export function reconcileHistory(fresh: ChatBubble[], current: ChatBubble[]): ChatBubble[] {
  const freshIds = fresh
    .map((bubble) => bubble.message_id)
    .filter((id): id is number => typeof id === 'number')
  if (freshIds.length === 0) return current
  const oldestFresh = Math.min(...freshIds)
  const older = current.filter((bubble) => typeof bubble.message_id === 'number' && bubble.message_id < oldestFresh)
  return mergeHistory(older, fresh)
}

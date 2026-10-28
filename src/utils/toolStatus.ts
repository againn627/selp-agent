/** 与后端 tools/status.py 保持一致：code 是唯一语义来源，status 由它派生。 */
export type ToolStatus = 'ok' | 'error' | 'cancelled'

/** 工具正常执行、业务上没拿到成功结果：属于业务结果，不算工具故障。 */
const BUSINESS_RESULT_CODES = new Set([
  'COMMAND_FAILED',
  'USER_HANDOFF',
  'BROWSER_BUSY',
  'RESULT_UNKNOWN',
])

export function deriveStatus(code?: string): ToolStatus {
  if (!code || code === 'OK' || BUSINESS_RESULT_CODES.has(code)) return 'ok'
  if (code === 'CANCELLED') return 'cancelled'
  return 'error'
}

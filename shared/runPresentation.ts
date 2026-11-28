/** Unknown means synchronizing, never failed. Both clients use the same policy. */
export function runPresentation(run: { status: string } | null | undefined, paused = false) {
  switch (run?.status) {
    case 'running': return { label: paused ? '已暂停' : '处理中', canRetry: false }
    case 'completed': return { label: '已完成', canRetry: false }
    case 'cancelled': return { label: '已停止', canRetry: true }
    case 'error': return { label: '执行失败', canRetry: true }
    default: return { label: '同步中', canRetry: false }
  }
}

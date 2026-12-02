/** 两端共用的记忆编辑摘要，不展示正文。 */
export function memoryEditsSummary(edits: unknown): string {
  if (!Array.isArray(edits)) return ''
  const labels: Record<string, string> = { append: '新增', edit: '修改', delete: '删除' }
  const counts = new Map<string, number>()
  for (const item of edits) {
    const label = item && typeof item === 'object' ? labels[item.action] : undefined
    if (label) counts.set(label, (counts.get(label) || 0) + 1)
  }
  return [...counts].map(([label, count]) => `${label} ${count} 项`).join('、')
}

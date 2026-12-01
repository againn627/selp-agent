/** 两端共用的子 Agent 名称与过程摘要。 */
export function agentDisplayName(type?: string): string {
  if (type === 'history') return '记忆检索 Agent'
  if (!type || type === 'explore') return '项目探索 Agent'
  return `${type} 子 Agent`
}

export function agentActionLabel(type?: string): string {
  return type === 'history' ? '检索记忆' : '探索项目'
}

/**
 * 工具展示元数据：与桌面端 ChatBubble 的 TOOL_DISPLAY / formatToolArgsPreview 同一口径，
 * 保证同一处工具调用在两端显示同一个中文名和同一段参数摘要。
 */

import { memoryEditsSummary } from '../../shared/memoryEdits'

export interface ToolDisplay {
  label: string
  /** icons.tsx 里的图标名。 */
  icon: string
}

const DISPLAY: Record<string, ToolDisplay> = {
  'browser.tabs': { label: '管理网页标签', icon: 'globe' },
  'browser.navigate': { label: '打开网页', icon: 'globe' },
  'browser.read': { label: '读取页面', icon: 'globe' },
  'browser.screenshot': { label: '网页截图', icon: 'globe' },
  'browser.click': { label: '点击页面', icon: 'globe' },
  'browser.input': { label: '填写内容', icon: 'file' },
  'browser.key': { label: '按键', icon: 'wrench' },
  'browser.scroll': { label: '滚动页面', icon: 'globe' },
  'browser.wait': { label: '等待页面', icon: 'wrench' },
  wait: { label: '等待', icon: 'wrench' },
  request_user_input: { label: '请求用户填写', icon: 'wrench' },
  credentials: { label: '管理密码', icon: 'wrench' },
  extension_tools: { label: '查询扩展工具', icon: 'wrench' },
  extension_call: { label: '使用扩展工具', icon: 'wrench' },
  run_shell: { label: '执行命令', icon: 'terminal' },
  manage_background_process: { label: '管理后台进程', icon: 'terminal' },
  read_file: { label: '读取文件', icon: 'file' },
  read_image: { label: '读取图片', icon: 'file' },
  write_file: { label: '写入文件', icon: 'file' },
  edit_file: { label: '编辑文件', icon: 'file' },
  list_files: { label: '浏览目录', icon: 'folder' },
  glob_files: { label: '查找文件', icon: 'search' },
  grep_files: { label: '搜索内容', icon: 'search' },
  web_fetch: { label: '获取网页', icon: 'globe' },
  call_agent: { label: '调用子 Agent', icon: 'agent' },
  list_agents: { label: '查询子 Agent', icon: 'agent' },
  install_skill: { label: '安装技能', icon: 'wrench' },
  save_as_skill: { label: '保存技能', icon: 'wrench' },
  read_skill: { label: '读取技能', icon: 'book' },
  read_context_docs: { label: '读取交接资料', icon: 'book' },
  correct_context: { label: '纠正交接资料', icon: 'book' },
  update_context_doc: { label: '暂存交接资料', icon: 'book' },
  finish_compaction: { label: '提交交接摘要', icon: 'book' },
  read_builtin_doc: { label: '读取内置文档', icon: 'book' },
  read_memory: { label: '读取记忆', icon: 'book' },
  save_memory: { label: '保存记忆', icon: 'wrench' },
  history_search: { label: '检索历史', icon: 'search' },
  read_conversation_turns: { label: '读取历史轮次', icon: 'book' },
  read_call_records: { label: '读取调用记录', icon: 'file' },
  plan: { label: '更新计划', icon: 'wrench' },
}

/**
 * 可安全重新执行的只读工具白名单，与桌面端 ChatPanel.RETRYABLE_TOOLS 一致。
 * 一轮里只要含白名单外的工具（写入/执行/浏览操作等），就不允许编辑重发，
 * 否则「编辑」会把已经做过的副作用再跑一遍。
 */
export const RETRYABLE_TOOLS = new Set([
  'read_file', 'read_image', 'list_files', 'glob_files', 'grep_files',
  'web_fetch', 'read_memory', 'read_skill', 'read_builtin_doc', 'read_context_docs', 'call_agent', 'list_agents',
  'history_search', 'read_conversation_turns', 'read_call_records',
])

/** extension_call 拆成 extension.tool，和桌面端一致。 */
export function normalizeToolName(name: string, argsJson?: string): { name: string; args?: string } {
  if (name !== 'extension_call' || !argsJson) return { name: name || '', args: argsJson }
  try {
    const parsed = JSON.parse(argsJson) as { extension?: string; tool?: string; arguments?: unknown }
    if (!parsed.extension) return { name, args: argsJson }
    return {
      name: `${parsed.extension}.${parsed.tool ?? ''}`,
      args: parsed.arguments === undefined ? '{}' : JSON.stringify(parsed.arguments),
    }
  } catch {
    return { name, args: argsJson }
  }
}

export function toolDisplay(toolName?: string): ToolDisplay {
  if (!toolName) return { label: '工具调用', icon: 'wrench' }
  const known = DISPLAY[toolName]
  if (known) return known
  if (toolName.startsWith('browser.')) return { label: '浏览网页', icon: 'globe' }
  return { label: toolName, icon: 'wrench' }
}

/** 折叠摘要用的动作标签（桌面端 ChatPanel.TOOL_SUMMARIES 口径）。 */
export function toolSummary(toolName?: string): string {
  const name = toolName || ''
  const groups: Record<string, string> = {
    run_shell: '执行命令',
    manage_background_process: '执行命令',
    read_file: '读取文件',
    read_image: '读取文件',
    write_file: '修改文件',
    edit_file: '修改文件',
    list_files: '检索文件',
    glob_files: '检索文件',
    grep_files: '检索文件',
    web_fetch: '浏览网页',
    call_agent: '调用子 Agent',
    list_agents: '查询子 Agent',
    install_skill: '管理技能',
    save_as_skill: '管理技能',
    read_skill: '读取技能',
    read_builtin_doc: '读取内置文档',
    read_context_docs: '读取交接资料',
    read_memory: '读取记忆',
    save_memory: '保存记忆',
    history_search: '检索历史',
    read_conversation_turns: '读取历史轮次',
    read_call_records: '读取调用记录',
    plan: '管理计划',
    extension_tools: '查询工具',
    extension_call: '使用扩展工具',
    wait: '等待',
    request_user_input: '请求用户填写',
    credentials: '管理密码',
  }
  if (groups[name]) return groups[name]
  if (name.startsWith('browser.')) return '浏览网页'
  return toolDisplay(name).label
}

function previewValue(value: unknown): string {
  if (typeof value === 'string') return value.replace(/\s+/g, ' ').trim()
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)
  if (Array.isArray(value)) return value.map(previewValue).filter(Boolean).join(', ')
  if (value && typeof value === 'object') return JSON.stringify(value)
  return ''
}

function joinPreview(...values: unknown[]): string {
  return values.map(previewValue).filter(Boolean).join(' · ')
}

function formatMemoryScope(scope: unknown): string {
  if (scope === 'global') return '全局记忆'
  if (scope === 'project') return '项目记忆'
  return previewValue(scope)
}

/** 参数摘要：按工具挑关键字段，裸 JSON 在手机上根本看不清在干什么。 */
export function argsPreview(toolName: string, rawArgs?: string): string {
  if (!rawArgs) return ''
  let args: Record<string, unknown>
  try {
    const parsed = JSON.parse(rawArgs)
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return ''
    args = parsed as Record<string, unknown>
  } catch {
    return ''
  }

  let preview = ''
  switch (toolName) {
    case 'edit_file': {
      const edits = Array.isArray(args.edits) ? (args.edits as Record<string, unknown>[]) : []
      const defaultPath = previewValue(args.path)
      const files = [...new Set(edits.map((edit) => previewValue(edit?.path) || defaultPath).filter(Boolean))]
      preview = files.length > 1 ? `${files[0]} 等 ${files.length} 个文件` : files[0] || ''
      break
    }
    case 'run_shell':
      preview = previewValue(args.command)
      break
    case 'manage_background_process':
      preview = joinPreview(args.action, args.command, args.process_id)
      break
    case 'read_file': {
      const path = previewValue(args.path)
      const offset = typeof args.offset === 'number' ? args.offset : 1
      const rawLines = typeof args.lines === 'number' ? args.lines : args.limit
      const lines = typeof rawLines === 'number' ? rawLines : 0
      preview = joinPreview(path, lines > 0 ? `第 ${offset}-${offset + lines - 1} 行` : '')
      break
    }
    case 'read_context_docs':
      preview = Array.isArray(args.names) && args.names.length ? args.names.join('、') : '事项索引'
      break
    case 'finish_compaction':
      preview = previewValue(args.summary) || '使用已暂存的主摘要'
      break
    case 'update_context_doc':
    case 'correct_context':
    case 'read_builtin_doc':
      preview = previewValue(args.name)
      break
    case 'write_file':
    case 'list_files':
    case 'read_image':
    case 'read_skill':
      preview = previewValue(args.path ?? args.skill_name)
      break
    case 'glob_files':
      preview = joinPreview(args.pattern, args.path)
      break
    case 'grep_files':
      preview = joinPreview(args.pattern, args.path, args.file_type)
      break
    case 'web_fetch':
      preview = previewValue(args.url)
      break
    case 'call_agent':
      preview = previewValue(args.task)
      break
    case 'list_agents':
      preview = `${args.agent_type === 'history' ? '记忆检索' : '项目探索'}${args.agent_id ? ' · 任务历史' : ''}`
      break
    case 'read_memory':
      preview = formatMemoryScope(args.scope)
      break
    case 'save_memory':
      preview = joinPreview(formatMemoryScope(args.scope), memoryEditsSummary(args.edits))
      break
    default:
      preview = Object.values(args).slice(0, 2).map(previewValue).filter(Boolean).join(' · ')
  }

  return preview.length > 120 ? `${preview.slice(0, 120)}…` : preview
}

/** 结果里的退出码（后端把它写在正文里），用于在工具行上标注失败。 */
export function exitCodeOf(result?: string): number | null {
  const matched = result?.match(/退出码: (-?\d+)/)?.[1]
  return matched === undefined ? null : Number(matched)
}

/**
 * 工具状态：与桌面端 utils/toolStatus.ts 同一口径——code 是唯一语义来源，
 * COMMAND_FAILED 这类“执行了但业务没成功”属于业务结果，不算工具故障。
 */
export type ToolStatus = 'ok' | 'error' | 'cancelled'

const BUSINESS_RESULT_CODES = new Set(['COMMAND_FAILED', 'USER_HANDOFF', 'BROWSER_BUSY', 'RESULT_UNKNOWN'])

export function toolStatus(code?: string): ToolStatus {
  if (!code || code === 'OK' || BUSINESS_RESULT_CODES.has(code)) return 'ok'
  if (code === 'CANCELLED') return 'cancelled'
  return 'error'
}

export function isToolFailed(code?: string): boolean {
  return toolStatus(code) === 'error'
}

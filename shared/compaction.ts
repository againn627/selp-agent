// 服务端配置加载前使用标准档，收到配置后以实际值为准。
export const DEFAULT_COMPACT_THRESHOLD = 160_000
export const DEFAULT_KEEP_TOKENS = 30_000

export const COMPACTION_PRESETS = [
  { key: 'lean', label: '精简', threshold: 100_000, keep: 20_000, note: '更早压缩，省 token' },
  { key: 'standard', label: '标准', threshold: DEFAULT_COMPACT_THRESHOLD, keep: DEFAULT_KEEP_TOKENS, note: '日常使用' },
  { key: 'roomy', label: '宽松', threshold: 200_000, keep: 50_000, note: '保留最多上下文' },
] as const

import { agentDisplayName } from '../../shared/agentDisplay'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import '@/styles/usage.css'
import * as api from '@/services/api'
import { ChevronDown, ChevronRight, RefreshCw, Layers } from 'lucide-react'
import type { UsageDaily, UsageRecord, UsageScene, UsageSceneStat, UsageSessionStat } from '@/types'
import UsageChart from './UsageChart'
import { USAGE_RANGES as RANGE_LABELS, USAGE_SCENES as SCENE_META, usageRangeParams as rangeParams, usagePeriod, type UsageRange as RangeKey } from '@/utils/usageTrend'

/**
 * 设置页「用量」面板：纯 token 统计，无价格。
 * 默认按天趋势 + 场景分布；明细按「会话（标题）→ run（用户输入）」两级下钻；
 * 子 Agent 用量单独成条、缩进显示，汇总到所属 run。
 */
function fmt(n: number | null | undefined): string {
  return typeof n === 'number' && Number.isFinite(n) ? n.toLocaleString('zh-CN') : '—'
}

function fmtTime(ts: number): string {
  return new Date(ts * 1000).toLocaleString('zh-CN', { hour12: false })
}

function rate(cached: number, prompt: number): string {
  return prompt > 0 ? `${Math.round(Math.min(1, cached / prompt) * 100)}%` : '—'
}

function sceneOf(s: string): UsageScene {
  return (['chat', 'sub_agent', 'title', 'compact'] as string[]).includes(s) ? s as UsageScene : 'chat'
}

/** 场景分布条：四类场景全展示（含 0），点击某行筛选下方明细，再点取消。 */
function SceneBars({ stats, total, activeScene, onSelect, period }: {
  stats: UsageSceneStat[]
  total: number
  activeScene: UsageScene | null
  onSelect: (scene: UsageScene | null) => void
  period: string
}) {
  // 后端只返回有数据的场景；补齐四类固定场景，保证占比视图稳定、无数据的场景也可见。
  const sumBy = useMemo(() => {
    const m = new Map<UsageScene, number>()
    for (const s of stats) m.set(sceneOf(s.scene), s.prompt_tokens + s.completion_tokens)
    return m
  }, [stats])
  const rows = (Object.keys(SCENE_META) as UsageScene[]).map((scene) => ({
    scene, sum: sumBy.get(scene) ?? 0,
  }))
  return (
    <div className="usage-scenes">
      <div className="usage-panel__subsection">
        <Layers size={14} strokeWidth={1.8} /> {period}用量构成
        <span className="usage-panel__hint">按场景{activeScene ? ' · 已筛选，点同一项取消' : ' · 点击筛选明细'}</span>
      </div>
      <div className="usage-scenes__list">
        {rows.map(({ scene, sum }) => {
          const meta = SCENE_META[scene]
          const pct = total > 0 ? (sum / total) * 100 : 0
          const active = activeScene === scene
          return (
            <button
              type="button"
              className={`usage-scenes__row${active ? ' usage-scenes__row--active' : ''}`}
              key={scene}
              onClick={() => onSelect(active ? null : scene)}
              title={active ? `取消按「${meta.label}」筛选` : `只看「${meta.label}」的用量明细`}
            >
              <span className="usage-scenes__label">{meta.label}</span>
              <span className="usage-scenes__track"><i className={`usage-scenes__fill usage-scenes__fill--${meta.cls}`} style={{ width: `${pct}%` }} /></span>
              <span className="usage-scenes__num">{fmt(sum)} <em>{pct.toFixed(1)}%</em></span>
            </button>
          )
        })}
      </div>
    </div>
  )
}

export default function UsagePanel() {
  const [range, setRange] = useState<RangeKey>('overview')
  const [days, setDays] = useState<UsageDaily[]>([])
  const [trendDays, setTrendDays] = useState<UsageDaily[]>([])
  const [refreshKey, setRefreshKey] = useState(0)
  const requestVersion = useRef(0)
  const currentRange = useRef(range)
  currentRange.current = range
  const period = usagePeriod(range)
  const [scenes, setScenes] = useState<UsageSceneStat[]>([])
  const [sessions, setSessions] = useState<UsageSessionStat[]>([])
  const [loading, setLoading] = useState(false)
  const [expandedSession, setExpandedSession] = useState<string | null>(null)
  const [sessionRuns, setSessionRuns] = useState<Record<string, UsageRecord[]>>({})
  const [loadingSession, setLoadingSession] = useState<string | null>(null)
  const [detail, setDetail] = useState<UsageRecord | null>(null)
  const [sceneFilter, setSceneFilter] = useState<UsageScene | null>(null)
  const [sceneRecords, setSceneRecords] = useState<UsageRecord[]>([])
  const [loadingScene, setLoadingScene] = useState(false)
  const [error, setError] = useState('')

  const load = useCallback(async () => {
    const version = ++requestVersion.current
    const current = () => version === requestVersion.current && currentRange.current === range
    setLoading(true)
    setError('')
    setDays([])
    setTrendDays([])
    setScenes([])
    setSessions([])
    setExpandedSession(null)
    setSessionRuns({})
    setLoadingSession(null)
    setDetail(null)
    const now = new Date()
    const rp = rangeParams(range, now)
    const trendParams = rangeParams(range === 'overview' ? '7d' : range, now)
    try {
      const [d, sc, se] = await Promise.all([
        api.getUsageDaily(trendParams), api.getUsageScenes(rp), api.getUsageSessions(rp),
      ])
      if (!current()) return
      setDays(range === 'overview' ? d.days.filter(day => day.day === rp.date_from) : d.days)
      setTrendDays(d.days)
      setScenes(sc.scenes)
      setSessions(se.sessions)
    } catch (err) {
      if (current()) setError(err instanceof Error ? err.message : '加载用量统计失败')
    } finally {
      if (current()) setLoading(false)
    }
  }, [range])

  const loadSessionRuns = useCallback(async (sessionId: string) => {
    if (sessionRuns[sessionId]) return
    const version = requestVersion.current
    const current = () => version === requestVersion.current && currentRange.current === range
    setLoadingSession(sessionId)
    const rp = rangeParams(range)
    try {
      const res = await api.getUsageRecords({ ...rp, session_id: sessionId, page: 1, page_size: 500 })
      if (!current()) return
      // 按 run 分组：chat 记录带出归属它的 sub_agent，形成两级。
      setSessionRuns(prev => ({ ...prev, [sessionId]: res.records }))
    } catch (err) {
      if (current()) setError(err instanceof Error ? err.message : '加载会话明细失败')
    } finally {
      if (current()) setLoadingSession(value => value === sessionId ? null : value)
    }
  }, [sessionRuns, range])

  const toggleSession = useCallback((sessionId: string) => {
    setExpandedSession(prev => prev === sessionId ? null : sessionId)
    void loadSessionRuns(sessionId)
  }, [loadSessionRuns])

  useEffect(() => {
    void load()
    return () => { requestVersion.current++ }
  }, [load, refreshKey])

  // 选中场景时加载该场景的扁平明细（跨会话）。
  useEffect(() => {
    setSceneRecords([])
    if (!sceneFilter) { setLoadingScene(false); return }
    let cancelled = false
    setLoadingScene(true)
    const rp = rangeParams(range)
    api.getUsageRecords({ ...rp, scene: sceneFilter, page: 1, page_size: 500 })
      .then((res) => { if (!cancelled) setSceneRecords(res.records) })
      .catch((err) => { if (!cancelled) setError(err instanceof Error ? err.message : '加载场景明细失败') })
      .finally(() => { if (!cancelled) setLoadingScene(false) })
    return () => { cancelled = true }
  }, [sceneFilter, range, refreshKey])

  const summary = useMemo(() => {
    const prompt = days.reduce((s, d) => s + d.prompt_tokens, 0)
    const completion = days.reduce((s, d) => s + d.completion_tokens, 0)
    const cached = days.reduce((s, d) => s + d.cached_tokens, 0)
    const rounds = days.reduce((s, d) => s + d.rounds, 0)
    return { prompt, completion, cached, rounds, total: prompt + completion }
  }, [days])

  // 把一个会话的记录整理成 run 列表：每个 chat 一条 run，挂上归属它的 sub_agent/后台任务。
  const organizeRuns = (records: UsageRecord[]): { chats: UsageRecord[]; others: UsageRecord[] } => {
    const chats = records.filter(r => sceneOf(r.scene) === 'chat')
    const others = records.filter(r => sceneOf(r.scene) !== 'chat')
    return { chats, others }
  }
  const subsFor = (records: UsageRecord[], runId: string) =>
    records.filter(r => sceneOf(r.scene) === 'sub_agent' && r.run_id === runId)
  const runTotal = (run: UsageRecord, subs: UsageRecord[]) =>
    [run, ...subs].reduce((s, r) => s + r.prompt_tokens + r.completion_tokens, 0)

  return (
    <div className="settings-section usage-panel">
      <div className="section-header">
        <span className="section-header__title">Token 用量 · {period}</span>
        <div className="usage-panel__range" role="group" aria-label="时间范围">
          {(Object.keys(RANGE_LABELS) as RangeKey[]).map((key) => (
            <button key={key} className={`usage-range-btn ${range === key ? 'usage-range-btn--active' : ''}`}
              aria-pressed={range === key}
              onClick={() => setRange(key)}>{RANGE_LABELS[key]}</button>
          ))}
          <button className="usage-refresh-btn" title="刷新" aria-label="刷新" disabled={loading}
            onClick={() => setRefreshKey(value => value + 1)}><RefreshCw size={14} className={loading ? 'usage-refresh-btn--spin' : ''} /></button>
        </div>
      </div>
      {error && <div className="general-message general-message--error">{error}</div>}

      <div className="usage-summary-grid">
        <div className="usage-stat usage-stat--primary"><span className="usage-stat__label">总 token</span><span className="usage-stat__value">{loading ? '…' : fmt(summary.total)}</span></div>
        <div className="usage-stat"><span className="usage-stat__label">输入</span><span className="usage-stat__value">{loading ? '…' : fmt(summary.prompt)}</span></div>
        <div className="usage-stat"><span className="usage-stat__label">输出</span><span className="usage-stat__value">{loading ? '…' : fmt(summary.completion)}</span></div>
        <div className="usage-stat"><span className="usage-stat__label">缓存命中率</span><span className="usage-stat__value">{loading ? '…' : rate(summary.cached, summary.prompt)}</span></div>
        <div className="usage-stat"><span className="usage-stat__label">对话轮数</span><span className="usage-stat__value">{loading ? '…' : fmt(summary.rounds)}</span></div>
      </div>

      <UsageChart days={trendDays} range={range} loading={loading} />
      <SceneBars stats={scenes} total={summary.total} activeScene={sceneFilter} onSelect={setSceneFilter} period={period} />

      {sceneFilter ? (
        <>
          <div className="usage-panel__subsection">
            {period} · {SCENE_META[sceneFilter].label}明细
            <span className="usage-panel__hint">
              共 {sceneRecords.length} 条 · 点击场景占比里的同一项可返回会话明细
            </span>
          </div>
          <div className="usage-days">
            {loadingScene && <div className="usage-days__empty">加载中…</div>}
            {!loadingScene && sceneRecords.length === 0 && <div className="usage-days__empty">该时段暂无「{SCENE_META[sceneFilter].label}」用量</div>}
            {!loadingScene && sceneRecords.map((r) => {
              const m = SCENE_META[sceneOf(r.scene)]
              const detailText = r.extra?.kind ? (r.scene === 'sub_agent' ? agentDisplayName(String(r.extra.kind)) : String(r.extra.kind))
                : (r.user_input || r.session_title || '—')
              return (
                <button className="usage-day__head" key={r.id} onClick={() => setDetail(r)} title="点击查看该条用量详情">
                  <span className={`usage-scene-tag usage-scene-tag--${m.cls}`}>{m.label}</span>
                  <span className="usage-day__date" style={{ flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={detailText}>{detailText.replace(/\s+/g, ' ').slice(0, 50)}</span>
                  <span className="usage-day__sub">{fmtTime(r.created_at)} · 入 {fmt(r.prompt_tokens)} · 出 {fmt(r.completion_tokens)}</span>
                  <span className="usage-day__tokens"><b>{fmt(r.prompt_tokens + r.completion_tokens)}</b> tok</span>
                </button>
              )
            })}
          </div>
        </>
      ) : (
        <>
      <div className="usage-panel__subsection">{period}会话明细 <span className="usage-panel__hint">点击会话展开每一轮；子 Agent 消耗单独列出</span></div>
      <div className="usage-days">
        {sessions.length === 0 && <div className="usage-days__empty">{loading ? '加载中…' : '暂无数据'}</div>}
        {sessions.map((s) => {
          const isOpen = expandedSession === s.session_id
          const rows = sessionRuns[s.session_id]
          const { chats, others } = rows ? organizeRuns(rows) : { chats: [], others: [] }
          const sTotal = s.prompt_tokens + s.completion_tokens
          return (
            <div className={`usage-day ${isOpen ? 'usage-day--open' : ''}`} key={s.session_id}>
              <button className="usage-day__head usage-day__head--session" onClick={() => toggleSession(s.session_id)} aria-expanded={isOpen}>
                <span className="usage-day__chev">{isOpen ? <ChevronDown size={14} /> : <ChevronRight size={14} />}</span>
                <span className="usage-day__date" title={s.session_id}>{s.session_title || '未命名会话'}</span>
                <span className="usage-day__tokens"><b>{fmt(sTotal)}</b> tok</span>
                <span className="usage-day__sub">{s.rounds} 轮 · 入 {fmt(s.prompt_tokens)} · 出 {fmt(s.completion_tokens)} · 命中 {rate(s.cached_tokens, s.prompt_tokens)}</span>
              </button>
              {isOpen && (
                <div className="usage-day__detail usage-runs">
                  {loadingSession === s.session_id && <div className="usage-days__empty">加载中…</div>}
                  {loadingSession !== s.session_id && rows && chats.length === 0 && others.length === 0 && <div className="usage-days__empty">该时段暂无明细</div>}
                  {chats.map((run) => {
                    const subs = subsFor(rows || [], run.run_id || '')
                    return (
                      <div className="usage-run" key={run.id}>
                        <div className="usage-run__head" onClick={() => setDetail(run)} title="点击查看本轮详情">
                          <span className="usage-run__input" title={run.user_input || ''}>
                            {run.user_input ? run.user_input.replace(/\s+/g, ' ').slice(0, 60) : '（无用户输入）'}
                          </span>
                          <span className="usage-run__time">{fmtTime(run.created_at)}</span>
                          <span className="usage-run__model">{run.model_id || '—'}</span>
                          <span className="usage-run__sub-badge" title={subs.length > 0 ? '本轮子 Agent 消耗（已计入右侧总数）' : undefined}>
                            {subs.length > 0 ? `+子Agent ${fmt(subs.reduce((s, r) => s + r.prompt_tokens + r.completion_tokens, 0))}` : ''}
                          </span>
                          <span className="usage-run__tokens"><b>{fmt(runTotal(run, subs))}</b> tok</span>
                        </div>
                        {subs.map((sub) => {
                          const m = SCENE_META[sceneOf(sub.scene)]
                          return (
                            <div className="usage-run__sub" key={sub.id} onClick={() => setDetail(sub)} title="点击查看子 Agent 详情">
                              <span className={`usage-scene-tag usage-scene-tag--${m.cls}`}>{m.label}</span>
                              <span className="usage-run__sub-input" title={sub.user_input || ''}>
                                {sub.extra?.kind ? agentDisplayName(String(sub.extra.kind)) : (sub.user_input ? sub.user_input.replace(/\s+/g, ' ').slice(0, 40) : '')}
                              </span>
                              <span className="usage-run__sub-tokens">{fmt(sub.prompt_tokens + sub.completion_tokens)} tok</span>
                            </div>
                          )
                        })}
                      </div>
                    )
                  })}
                  {others.length > 0 && (
                    <div className="usage-bg-tasks">
                      <div className="usage-bg-tasks__title">后台任务（标题 / 压缩）</div>
                      {others.map((r) => {
                        const m = SCENE_META[sceneOf(r.scene)]
                        return (
                          <div className="usage-run__sub" key={r.id} onClick={() => setDetail(r)} title="点击查看详情">
                            <span className={`usage-scene-tag usage-scene-tag--${m.cls}`}>{m.label}</span>
                            <span className="usage-run__sub-input">{fmtTime(r.created_at)} · {r.model_id || '—'}</span>
                            <span className="usage-run__sub-tokens">{fmt(r.prompt_tokens + r.completion_tokens)} tok</span>
                          </div>
                        )
                      })}
                    </div>
                  )}
                </div>
              )}
            </div>
          )
        })}
      </div>
        </>
      )}

      {detail && (
        <div className="usage-detail-backdrop" onClick={() => setDetail(null)}>
          <div className="usage-detail" onClick={(e) => e.stopPropagation()} role="dialog" aria-label="本轮用量详情">
            <div className="section-header">
              <span className="section-header__title">用量详情</span>
              <button className="dialog__close" onClick={() => setDetail(null)} aria-label="关闭">×</button>
            </div>
            {detail.user_input && <div className="usage-detail__input"><span>用户输入</span><div>{detail.user_input}</div></div>}
            <div className="usage-detail__grid">
              <span>时间</span><span>{fmtTime(detail.created_at)}</span>
              <span>场景</span><span>{SCENE_META[sceneOf(detail.scene)].label}</span>
              <span>模型</span><span>{detail.model_id || '—'}{detail.provider_id ? ` · ${detail.provider_id}` : ''}</span>
              <span>输入 token</span><span>{fmt(detail.prompt_tokens)}</span>
              <span>输出 token</span><span>{fmt(detail.completion_tokens)}</span>
              <span>缓存读取</span><span>{fmt(detail.cached_tokens)}</span>
              <span>缓存命中率</span><span>{rate(detail.cached_tokens, detail.prompt_tokens)}</span>
              <span>状态</span><span>{detail.status === 'ok' ? '正常' : detail.status === 'estimated' ? '未返回用量' : detail.status}</span>
            </div>
            {sceneOf(detail.scene) === 'chat' && [detail.system_prompt_tokens, detail.tools_tokens, detail.history_tokens].some(v => v >= 0) && (
              <>
                <div className="usage-panel__subsection">上下文拆分（估算）</div>
                <div className="usage-detail__grid">
                  <span>系统提示词</span><span>~{fmt(Math.max(0, detail.system_prompt_tokens))}</span>
                  <span>工具定义</span><span>~{fmt(Math.max(0, detail.tools_tokens))}</span>
                  <span>对话消息</span><span>~{fmt(Math.max(0, detail.history_tokens))}</span>
                </div>
              </>
            )}
          </div>
        </div>
      )}
    </div>
  )
}

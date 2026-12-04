import { useEffect, useRef, useState } from 'react'
import { ArrowLeft, ChevronRight, Code2, Eye, FileText, Power, Search, Trash2 } from 'lucide-react'
import * as api from '@/services/api'
import { useAppStore } from '@/stores/appStore'
import { useUIStore } from '@/stores/uiStore'
import type { Skill, SkillDetail } from '@/types'
import { MarkdownContent } from './ChatBubble'
import '@/styles/skills.css'

/** 元数据已在页头展示，预览只渲染正文；源码保留完整原文件。 */
export function skillMarkdownBody(source: string): string {
  return source.replace(/^\uFEFF?---[ \t]*\r?\n[\s\S]*?\r?\n(?:---|\.\.\.)[ \t]*(?:\r?\n|$)/, '')
}

function SkillReader({ name, onBack }: { name: string; onBack: () => void }) {
  const [skill, setSkill] = useState<SkillDetail | null>(null)
  const [mode, setMode] = useState<'preview' | 'source'>('preview')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [retry, setRetry] = useState(0)
  const content = useRef<HTMLDivElement>(null)

  useEffect(() => {
    let cancelled = false
    setLoading(true)
    setError('')
    setSkill(null)
    void api.getSkill(name)
      .then(result => { if (!cancelled) setSkill(result) })
      .catch(reason => { if (!cancelled) setError(reason instanceof Error ? reason.message : '读取技能失败') })
      .finally(() => { if (!cancelled) setLoading(false) })
    return () => { cancelled = true }
  }, [name, retry])
  useEffect(() => { if (content.current) content.current.scrollTop = 0 }, [mode, name])

  const markdown = skill ? skillMarkdownBody(skill.skill_md) : ''
  const filePath = skill ? `${skill.path.replace(/[\\/]+$/, '')}/SKILL.md` : ''
  return <section className="skill-reader" aria-label={`${name} 技能详情`}>
    <div className="skill-reader__toolbar">
      <button type="button" className="skill-reader__back" onClick={onBack}><ArrowLeft size={16} />返回技能</button>
      <div className="skill-reader__modes" role="group" aria-label="技能显示方式">
        <button type="button" aria-pressed={mode === 'preview'} onClick={() => setMode('preview')}><Eye size={14} />Markdown 预览</button>
        <button type="button" aria-pressed={mode === 'source'} onClick={() => setMode('source')}><Code2 size={14} />源码</button>
      </div>
    </div>
    <header className="skill-reader__header">
      <div className="skill-reader__heading"><h2>{skill?.name || name}</h2>
        {skill && <span className={`skills-status${skill.enabled ? ' skills-status--enabled' : ''}`}>{skill.enabled ? '已启用' : '已停用'}</span>}
      </div>
      {skill?.description && <p>{skill.description}</p>}
      {skill && <div className="skill-reader__path" title={filePath}><FileText size={13} /><span>{filePath}</span></div>}
    </header>
    <div className="skill-reader__content" ref={content} aria-busy={loading}>
      {loading ? <div className="skills-empty" role="status">正在读取技能…</div>
        : error ? <div className="skills-empty" role="alert"><p>{error}</p><button type="button" className="btn btn--secondary" onClick={() => setRetry(value => value + 1)}>重新读取</button></div>
          : skill && (mode === 'source' ? <pre className="skill-reader__source" tabIndex={0} aria-label="SKILL.md 源码">{skill.skill_md}</pre>
            : markdown.trim() ? <MarkdownContent content={markdown} basePath={filePath} className="skill-reader__markdown" />
              : <div className="skills-empty">技能正文为空，可切换源码查看完整文件。</div>)}
    </div>
  </section>
}

export default function SkillsSettings() {
  const { skills, fetchSkills } = useAppStore()
  const { showConfirm, showNotice } = useUIStore()
  const [selected, setSelected] = useState<string | null>(null)
  const [query, setQuery] = useState('')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState<string | null>(null)
  useEffect(() => {
    let cancelled = false
    void fetchSkills()
      .catch(reason => { if (!cancelled) setError(reason instanceof Error ? reason.message : '加载技能失败') })
      .finally(() => { if (!cancelled) setLoading(false) })
    return () => { cancelled = true }
  }, [fetchSkills])
  const search = query.trim().toLocaleLowerCase()
  const filtered = skills.filter(skill => !search || `${skill.name} ${skill.description}`.toLocaleLowerCase().includes(search))
  const toggle = async (skill: Skill) => {
    if (busy) return
    setBusy(skill.name)
    try { await api.setSkillEnabled(skill.name, !skill.enabled); await fetchSkills() }
    catch (reason) { showNotice(reason instanceof Error ? reason.message : '更新技能状态失败', 'error') }
    finally { setBusy(null) }
  }
  const remove = (skill: Skill) => showConfirm({
    message: `确定要卸载技能“${skill.name}”吗？此操作不可撤销。`, danger: true, confirmText: '卸载',
    onConfirm: async () => { await api.deleteSkill(skill.name); await fetchSkills() },
  })

  return <div className="skills-settings">
    <div className="skills-settings__list" style={{ display: selected ? 'none' : undefined }}>
      <div className="section-header section-header--skills">
        <div className="section-header__heading"><span className="section-header__title">技能</span><span className="section-header__count">{skills.length}</span></div>
        <label className="skill-search"><Search size={14} /><input value={query} onChange={event => setQuery(event.target.value)} placeholder="搜索技能" aria-label="搜索技能" /></label>
      </div>
      {error && <div className="general-message general-message--error" role="alert">{error}</div>}
      <div className="skills-settings__cards" aria-busy={loading}>
        {loading && skills.length === 0 ? <div className="skills-empty" role="status">正在加载技能…</div>
          : filtered.length === 0 ? <div className="skills-empty">{query ? '没有匹配的技能' : '暂无技能。'}</div>
            : filtered.map(skill => <article className="skills-card" key={skill.name}>
              <button type="button" className="skills-card__open" onClick={() => setSelected(skill.name)} aria-label={`查看 ${skill.name}`}>
                <span className="skills-card__icon"><FileText size={19} strokeWidth={1.6} /></span>
                <span className="skills-card__info"><span className="skills-card__heading"><strong>{skill.name}</strong>
                  <span className={`skills-status${skill.enabled ? ' skills-status--enabled' : ''}`}>{skill.enabled ? '已启用' : '已停用'}</span>
                </span><span className="skills-card__description">{skill.description}</span></span>
                <ChevronRight className="skills-card__arrow" size={17} />
              </button>
              <div className="skills-card__actions">
                <button type="button" className="icon-action" title={skill.enabled ? '禁用技能' : '启用技能'} aria-label={`${skill.enabled ? '禁用' : '启用'} ${skill.name}`} disabled={!!busy} onClick={() => void toggle(skill)}><Power size={15} /></button>
                <button type="button" className="icon-action icon-action--danger" title="卸载技能" aria-label={`卸载 ${skill.name}`} disabled={!!busy} onClick={() => remove(skill)}><Trash2 size={15} /></button>
              </div>
            </article>)}
      </div>
    </div>
    {selected && <SkillReader key={selected} name={selected} onBack={() => setSelected(null)} />}
  </div>
}

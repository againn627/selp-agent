import { useEffect, useId, useRef, useState } from 'react'
import { Copy, Eye, EyeOff, Globe, KeyRound, LoaderCircle, Pencil, Plus, Trash2, UserRound } from 'lucide-react'
import type { Credential } from '@/types'
import * as api from '@/services/api'
import { useUIStore } from '@/stores/uiStore'
import FormDialog from './FormDialog'
import '@/styles/interactions.css'

const empty = { name: '', username: '', password: '', url: '', notes: '' }

function CredentialEditor({ id, onClose, onSaved }: { id: string; onClose: () => void; onSaved: () => void }) {
  const prefix = useId()
  const [draft, setDraft] = useState(empty)
  const [loading, setLoading] = useState(!!id)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [showPassword, setShowPassword] = useState(false)
  const busyRef = useRef(false)
  useEffect(() => {
    if (!id) return
    let disposed = false
    void api.getCredential(id).then(value => {
      if (!disposed) setDraft({ name: value.name, username: value.username, password: value.password || '', url: value.url, notes: value.notes })
    }).catch(reason => { if (!disposed) setError(reason instanceof Error ? reason.message : String(reason)) })
      .finally(() => { if (!disposed) setLoading(false) })
    return () => { disposed = true }
  }, [id])
  const save = async () => {
    if (busyRef.current || loading) return
    busyRef.current = true
    setBusy(true)
    setError('')
    try {
      await api.saveCredential({ ...draft, name: draft.name.trim(), credential_id: id })
      onSaved()
    } catch (reason) { setError(reason instanceof Error ? reason.message : String(reason)) }
    finally { busyRef.current = false; setBusy(false) }
  }
  const update = (key: keyof typeof empty, value: string) => setDraft(current => ({ ...current, [key]: value }))
  return <FormDialog title={id ? '编辑密码' : '新增密码'} description="保存账号与网站信息，方便下次使用。" icon={<KeyRound size={19} />} busy={busy} onClose={onClose}>
    <form className="request-form" onSubmit={event => { event.preventDefault(); void save() }}>
      <div className="form-dialog__body">
        {loading && <p className="form-dialog__loading"><LoaderCircle className="form-dialog__spinner" size={15} />正在读取密码…</p>}
        <fieldset className="request-form__fields" disabled={busy || loading}>
          <div className="request-field request-field--wide"><label htmlFor={`${prefix}-name`}>名称<span className="request-field__required">必填</span></label>
            <input id={`${prefix}-name`} value={draft.name} required placeholder="例如：工作邮箱、项目管理平台" onChange={event => update('name', event.target.value)} /></div>
          <div className="request-field"><label htmlFor={`${prefix}-username`}>账号</label>
            <input id={`${prefix}-username`} value={draft.username} autoComplete="off" placeholder="用户名或邮箱" onChange={event => update('username', event.target.value)} /></div>
          <div className="request-field"><label htmlFor={`${prefix}-password`}>密码<span className="request-field__required">必填</span></label>
            <div className="credential-password-input"><input id={`${prefix}-password`} value={draft.password} required type={showPassword ? 'text' : 'password'} autoComplete="new-password" placeholder="输入密码" onChange={event => update('password', event.target.value)} />
              <button type="button" className="credential-icon-button" title={showPassword ? '隐藏密码' : '显示密码'} aria-label={showPassword ? '隐藏密码' : '显示密码'} aria-pressed={showPassword} onClick={() => setShowPassword(value => !value)}>{showPassword ? <EyeOff size={15} /> : <Eye size={15} />}</button></div></div>
          <div className="request-field request-field--wide"><label htmlFor={`${prefix}-url`}>网站</label>
            <input id={`${prefix}-url`} value={draft.url} placeholder="https://example.com" onChange={event => update('url', event.target.value)} /></div>
          <div className="request-field request-field--wide"><label htmlFor={`${prefix}-notes`}>备注<span className="request-field__optional">选填</span></label>
            <textarea id={`${prefix}-notes`} rows={3} value={draft.notes} placeholder="补充账号用途等信息" onChange={event => update('notes', event.target.value)} /></div>
        </fieldset>
        {error && <p className="form-dialog__error" role="alert">{error}</p>}
      </div>
      <div className="form-dialog__footer form-dialog__footer--end">
        <button className="btn btn--ghost" type="button" disabled={busy} onClick={onClose}>取消</button>
        <button className="btn btn--primary" type="submit" disabled={busy || loading || !draft.name.trim() || !draft.password}>{busy && <LoaderCircle className="form-dialog__spinner" size={13} />}保存密码</button>
      </div>
    </form>
  </FormDialog>
}

function websiteLabel(value: string) {
  if (!value) return ''
  try { return new URL(/^https?:\/\//i.test(value) ? value : `https://${value}`).host || value }
  catch { return value }
}

export default function CredentialSettings() {
  const [items, setItems] = useState<Credential[]>([])
  const [editingId, setEditingId] = useState<string | null>(null)
  const [visible, setVisible] = useState<Record<string, string>>({})
  const [revealingId, setRevealingId] = useState('')
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  const mounted = useRef(false)
  const refresh = async () => {
    try {
      const result = await api.listCredentials()
      if (mounted.current) { setItems(result.credentials); setError('') }
    } catch (reason) { if (mounted.current) setError(reason instanceof Error ? reason.message : String(reason)) }
    finally { if (mounted.current) setLoading(false) }
  }
  useEffect(() => { mounted.current = true; void refresh(); return () => { mounted.current = false } }, [])
  const reveal = async (id: string) => {
    if (visible[id] !== undefined) {
      setVisible(current => { const next = { ...current }; delete next[id]; return next })
      return
    }
    setRevealingId(id)
    try {
      const value = await api.getCredential(id)
      if (mounted.current) setVisible(current => ({ ...current, [id]: value.password || '' }))
    } catch (reason) { if (mounted.current) setError(reason instanceof Error ? reason.message : String(reason)) }
    finally { if (mounted.current) setRevealingId('') }
  }
  const remove = (item: Credential) => useUIStore.getState().showConfirm({
    message: `删除密码“${item.name}”？`, danger: true,
    onConfirm: () => {
      void api.deleteCredential(item.id).then(() => {
        if (!mounted.current) return
        setVisible(current => { const next = { ...current }; delete next[item.id]; return next })
        return refresh()
      }).catch(reason => { if (mounted.current) setError(reason instanceof Error ? reason.message : String(reason)) })
    },
  })
  const copy = async (value: string) => {
    try { await navigator.clipboard.writeText(value); useUIStore.getState().showNotice('密码已复制') }
    catch { setError('复制失败，请重试') }
  }
  return <section className="credential-settings">
    <div className="credential-settings__header">
      <div><h3>密码<span>{items.length}</span></h3><p>管理常用登录信息，Agent 可在执行你的任务时读取使用。</p></div>
      <button type="button" className="btn btn--primary" onClick={() => setEditingId('')}><Plus size={14} />新增密码</button>
    </div>
    {error && <p className="form-dialog__error" role="alert">{error}</p>}
    {loading ? <div className="credential-settings__empty"><LoaderCircle className="form-dialog__spinner" size={22} /><p>正在加载密码…</p></div>
      : !items.length ? <div className="credential-settings__empty"><KeyRound size={28} /><strong>还没有保存密码</strong><p>添加常用账号，后续任务中即可按需使用。</p><button className="btn btn--ghost" onClick={() => setEditingId('')}><Plus size={14} />添加第一个密码</button></div>
        : <div className="credential-list">{items.map(item => <div className="credential-row" key={item.id}>
          <span className="credential-row__icon"><KeyRound size={18} /></span>
          <div className="credential-row__info"><strong>{item.name}</strong>
            <div className="credential-row__meta">{item.username && <span title={item.username}><UserRound size={12} />{item.username}</span>}{item.url && <span title={item.url}><Globe size={12} />{websiteLabel(item.url)}</span>}{!item.username && !item.url && <span>未填写账号或网站</span>}</div>
            <div className={`credential-row__secret${visible[item.id] === undefined ? ' credential-row__secret--masked' : ''}`}>
              <code aria-label={visible[item.id] === undefined ? '密码已隐藏' : undefined}>{visible[item.id] ?? '••••••••••••'}</code>
              <button className="credential-icon-button" disabled={visible[item.id] === undefined} title={visible[item.id] === undefined ? '查看后可复制密码' : '复制密码'} aria-label="复制密码" onClick={() => void copy(visible[item.id])}><Copy size={13} /></button>
            </div>
          </div>
          <div className="credential-row__actions">
            <button className="credential-icon-button" disabled={!!revealingId} onClick={() => void reveal(item.id)} title={visible[item.id] !== undefined ? '隐藏密码' : '查看密码'} aria-label={visible[item.id] !== undefined ? `隐藏 ${item.name} 的密码` : `查看 ${item.name} 的密码`} aria-pressed={visible[item.id] !== undefined}>{revealingId === item.id ? <LoaderCircle className="form-dialog__spinner" size={15} /> : visible[item.id] !== undefined ? <EyeOff size={15} /> : <Eye size={15} />}</button>
            <button className="credential-icon-button" onClick={() => setEditingId(item.id)} title="编辑" aria-label={`编辑 ${item.name}`}><Pencil size={15} /></button>
            <button className="credential-icon-button credential-icon-button--danger" onClick={() => remove(item)} title="删除" aria-label={`删除 ${item.name}`}><Trash2 size={15} /></button>
          </div>
        </div>)}</div>}
    {editingId !== null && <CredentialEditor key={editingId} id={editingId} onClose={() => setEditingId(null)} onSaved={() => { setEditingId(null); setVisible({}); void refresh(); useUIStore.getState().showNotice('密码已保存') }} />}
  </section>
}

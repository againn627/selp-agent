import { useEffect, useId, useRef, useState } from 'react'
import { ArrowRight, ClipboardList, LoaderCircle } from 'lucide-react'
import { useSessionStore } from '@/stores/sessionStore'
import { useChatStore } from '@/stores/chatStore'
import type { FormField, InteractionRequest } from '@/types'
import * as api from '@/services/api'
import FormDialog from './FormDialog'
import '@/styles/interactions.css'

function UserForm({ request, refresh }: { request: InteractionRequest; refresh: () => void }) {
  const prefix = useId()
  const [open, setOpen] = useState(false)
  const [values, setValues] = useState<Record<string, unknown>>({})
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const busyRef = useRef(false)
  const requiredCount = request.fields.filter(field => field.required).length
  const setValue = (name: string, value: unknown) => {
    setValues(current => ({ ...current, [name]: value }))
    setError('')
  }

  const respond = async (status: 'submitted' | 'cancelled') => {
    if (busyRef.current) return
    busyRef.current = true
    setBusy(true)
    setError('')
    try {
      const normalized = status === 'cancelled' ? {} : Object.fromEntries(request.fields
        .filter(field => field.required || (values[field.name] !== undefined && values[field.name] !== ''))
        .map(field => [field.name, values[field.name] ?? (field.type === 'boolean' ? false : field.type === 'multiselect' ? [] : '')]))
      const missing = status === 'submitted' && request.fields.find(field => field.required && field.type === 'multiselect' && !(normalized[field.name] as string[])?.length)
      if (missing) { setError(`请选择“${missing.label}”`); return }
      await api.respondInteraction(request.session_id, request.id, status, normalized, note)
      // 让侧栏标记和任务栏角标立刻回落，不用等下一轮轮询。
      window.dispatchEvent(new Event('selp-interactions'))
      setValues({})
      setNote('')
      setOpen(false)
      refresh()
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason))
    } finally {
      busyRef.current = false
      setBusy(false)
    }
  }

  const renderField = (field: FormField, index: number) => {
    const id = `${prefix}-${field.name}`
    const label = <span className="request-field__label">{field.label}{field.required && <span className="request-field__required">必填</span>}</span>
    if (field.type === 'multiselect') return <fieldset className="request-field request-field--wide" key={field.name}>
      <legend>{label}</legend>
      <div className="request-field__choices">
        {field.options?.map(option => <label className="request-choice" key={option}>
          <input type="checkbox" name={field.name} checked={(values[field.name] as string[] || []).includes(option)} onChange={event => {
            const selected = values[field.name] as string[] || []
            setValue(field.name, event.target.checked ? [...selected, option] : selected.filter(value => value !== option))
          }} />
          <span>{option}</span>
        </label>)}
      </div>
    </fieldset>
    if (field.type === 'boolean') return <div className="request-field" key={field.name}>
      <label className="request-choice request-choice--boolean" htmlFor={id}>
        <input id={id} type="checkbox" checked={!!values[field.name]} onChange={event => setValue(field.name, event.target.checked)} />
        {label}
      </label>
    </div>
    return <div className={`request-field${field.type === 'textarea' || (index === 0 && field.type === 'text') ? ' request-field--wide' : ''}`} key={field.name}>
      <label htmlFor={id}>{label}</label>
      {field.type === 'textarea' ? <textarea id={id} rows={4} value={String(values[field.name] ?? '')} required={field.required} onChange={event => setValue(field.name, event.target.value)} />
        : field.type === 'select' ? <div className="request-field__select"><select id={id} required={field.required} value={String(values[field.name] ?? '')} onChange={event => setValue(field.name, event.target.value)}>
          <option value="">请选择</option>{field.options?.map(option => <option key={option} value={option}>{option}</option>)}
        </select></div>
          : <input id={id} type={field.type} step={field.type === 'number' ? 'any' : undefined} required={field.required} value={String(values[field.name] ?? '')} autoComplete={field.type === 'password' ? 'off' : undefined}
            onChange={event => setValue(field.name, field.type === 'number' ? (event.target.value === '' ? undefined : Number(event.target.value)) : event.target.value)} />}
    </div>
  }

  return <>
    <div className="interaction-request">
      <span className="interaction-request__icon"><ClipboardList size={17} /></span>
      <div className="interaction-request__info">
        <div className="interaction-request__heading"><strong>{request.title}</strong><span>等待{request.fields.length ? '填写' : '确认'}</span></div>
        <p>{request.fields.length ? `${request.fields.length} 项信息${requiredCount ? ` · ${requiredCount} 项必填` : ''}` : '需要你的确认后继续'}</p>
      </div>
      <button type="button" className="interaction-request__open" onClick={() => setOpen(true)}>{request.fields.length ? '填写信息' : '查看并确认'}<ArrowRight size={13} /></button>
    </div>
    {open && <FormDialog title={request.title} description={request.fields.length ? '填写后提交，Agent 将根据你的信息继续。' : '请确认以下事项，Agent 将等待你的选择。'} icon={<ClipboardList size={19} />} busy={busy} onClose={() => setOpen(false)}>
      <form className="request-form" onSubmit={event => { event.preventDefault(); void respond('submitted') }}>
        <div className="form-dialog__body">
          {request.message && <p className="request-form__message">{request.message}</p>}
          <fieldset className="request-form__fields" disabled={busy}>{request.fields.map(renderField)}</fieldset>
          {error && <p className="form-dialog__error" role="alert">{error}</p>}
          <label className="request-form__note" htmlFor={`${prefix}-note`}>
            <span className="request-form__note-label">补充说明<span>可选</span></span>
            <textarea
              id={`${prefix}-note`}
              rows={3}
              value={note}
              disabled={busy}
              placeholder="表单以外还想说的？直接写在这里，会和上面的填写一并交给 Agent。"
              onChange={event => setNote(event.target.value)}
            />
          </label>
        </div>
        <div className="form-dialog__footer">
          <button className="form-dialog__cancel-request" type="button" disabled={busy} onClick={() => void respond('cancelled')}>取消请求</button>
          <div className="form-dialog__footer-actions">
            <button className="btn btn--ghost" type="button" disabled={busy} onClick={() => setOpen(false)}>稍后填写</button>
            <button className="btn btn--primary" type="submit" disabled={busy}>{busy && <LoaderCircle className="form-dialog__spinner" size={13} />}{request.fields.length ? '提交并继续' : '确认并继续'}</button>
          </div>
        </div>
      </form>
    </FormDialog>}
  </>
}

export default function InteractionForms() {
  const sessionId = useSessionStore(state => state.currentSessionId)
  const loading = useChatStore(state => state.loading)
  const [state, setState] = useState<{ sessionId: string | null; requests: InteractionRequest[] }>({ sessionId: null, requests: [] })
  const [revision, setRevision] = useState(0)
  useEffect(() => {
    if (!sessionId) return
    let disposed = false
    const refresh = () => { void api.listInteractions(sessionId).then(result => { if (!disposed) setState({ sessionId, requests: result.requests }) }).catch(() => undefined) }
    refresh()
    window.addEventListener('selp-interactions', refresh)
    const interval = setInterval(refresh, 2000)
    return () => { disposed = true; clearInterval(interval); window.removeEventListener('selp-interactions', refresh) }
  }, [sessionId, loading, revision])
  const requests = state.sessionId === sessionId ? state.requests : []
  return <div className="interaction-forms" key={sessionId}>{requests.filter(request => request.status === 'pending').map(request => <UserForm key={request.id} request={request} refresh={() => setRevision(value => value + 1)} />)}</div>
}

import { useEffect, useState } from 'react'
import { useSessionStore } from '@/stores/sessionStore'
import { useChatStore } from '@/stores/chatStore'
import type { InteractionRequest } from '@/types'
import * as api from '@/services/api'
import '@/styles/interactions.css'

function UserForm({ request, refresh }: {request: InteractionRequest; refresh: () => void}) {
  const [values, setValues] = useState<Record<string, unknown>>({})
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const pending = request.status === 'pending'
  const respond = async (status: string) => {
    setBusy(true)
    setError('')
    try {
      const normalized = Object.fromEntries(request.fields.filter(f => f.required || values[f.name] !== undefined).map(f => [f.name,
        values[f.name] ?? (f.type === 'boolean' ? false : f.type === 'multiselect' ? [] : '')]))
      await api.respondInteraction(request.session_id, request.id, status, normalized)
      setValues({})
      refresh()
    } catch (reason) { setError(reason instanceof Error ? reason.message : String(reason)) }
    finally { setBusy(false) }
  }
  return <form className="interaction-form" onSubmit={event => {event.preventDefault(); void respond('submitted')}}>
    <div className="interaction-form__title">{request.title}<span>{({pending:'等待填写',submitted:'已提交',cancelled:'已取消',interrupted:'任务已中断'} as Record<string,string>)[request.status]}</span></div>
    {request.message && <p>{request.message}</p>}
    {pending && request.fields.map(field => <label key={field.name}>
      <span>{field.label}{field.required ? ' *' : ''}</span>
      {field.type === 'textarea' ? <textarea value={String(values[field.name] || '')} required={field.required} onChange={e => setValues({...values,[field.name]:e.target.value})} />
        : field.type === 'select' || field.type === 'multiselect' ? <select multiple={field.type === 'multiselect'} required={field.required}
          value={field.type === 'multiselect' ? (values[field.name] as string[] || []) : String(values[field.name] || '')}
          onChange={e => setValues({...values,[field.name]:field.type === 'multiselect' ? Array.from(e.target.selectedOptions).map(o=>o.value) : e.target.value})}>
          {field.type === 'select' && <option value="">请选择</option>}{field.options?.map(option => <option key={option}>{option}</option>)}
        </select> : <input type={field.type === 'boolean' ? 'checkbox' : field.type}
          required={field.type === 'boolean' ? false : field.required} checked={field.type === 'boolean' ? !!values[field.name] : undefined}
          value={field.type === 'boolean' ? undefined : String(values[field.name] ?? '')} autoComplete={field.type === 'password' ? 'off' : undefined}
          onChange={e => setValues({...values,[field.name]:field.type === 'boolean' ? e.target.checked : field.type === 'number' ? (e.target.value === '' ? undefined : Number(e.target.value)) : e.target.value})} />}
    </label>)}
    {error && <p role="alert">{error}</p>}
    {pending && <div className="interaction-form__actions"><button disabled={busy} type="submit">{request.fields.length ? '提交并继续' : '确认并继续'}</button><button disabled={busy} type="button" onClick={() => void respond('cancelled')}>取消</button></div>}
  </form>
}

export default function InteractionForms() {
  const sessionId = useSessionStore(s => s.currentSessionId)
  const loading = useChatStore(s => s.loading)
  const [requests, setRequests] = useState<InteractionRequest[]>([])
  const [revision, setRevision] = useState(0)
  useEffect(() => {
    if (!sessionId) { setRequests([]); return }
    let disposed = false
    const refresh = () => { void api.listInteractions(sessionId).then(result => {if(!disposed)setRequests(result.requests)}).catch(() => undefined) }
    refresh()
    window.addEventListener('selp-interactions', refresh)
    const interval = setInterval(refresh, 2000)
    return () => {disposed=true; clearInterval(interval); window.removeEventListener('selp-interactions',refresh)}
  }, [sessionId, loading, revision])
  return <div className="interaction-forms">{requests.filter(r => r.status === 'pending').map(request => <UserForm key={request.id} request={request} refresh={() => setRevision(v=>v+1)} />)}</div>
}

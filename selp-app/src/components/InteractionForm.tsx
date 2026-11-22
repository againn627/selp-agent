import { useEffect, useRef, useState } from 'react'
import type { FormField, InteractionRequest } from '../types'
import * as api from '../api'
import { Sheet } from './Sheet'

interface Props {
  sessionId: string
  /** 无 sessionId（草稿态）时不渲染。 */
  enabled: boolean
  /** 上报当前会话是否有等待填写的请求，供时间线区分“正常暂停”与“异常中断”。 */
  onPendingChange?: (pending: boolean) => void
}

/** 当前会话的“需要填写”请求：列表卡片 + 底部抽屉表单，对齐桌面端 InteractionForms。 */
export default function InteractionForm({ sessionId, enabled, onPendingChange }: Props) {
  const [requests, setRequests] = useState<InteractionRequest[]>([])
  const [active, setActive] = useState<InteractionRequest | null>(null)
  const [values, setValues] = useState<Record<string, unknown>>({})
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const busyRef = useRef(false)

  // 待填写状态变化时上报父级：时间线据此抑制“重试”（等待填写是正常暂停，不是失败）。
  useEffect(() => { onPendingChange?.(requests.length > 0) }, [requests, onPendingChange])

  useEffect(() => {
    if (!enabled || !sessionId) { setRequests([]); return }
    let disposed = false
    const refresh = () => {
      void api.listInteractions(sessionId).then((result) => {
        if (!disposed) setRequests(result.requests.filter((item) => item.status === 'pending'))
      }).catch(() => undefined)
    }
    refresh()
    const timer = setInterval(refresh, 2000)
    const onUpdate = () => refresh()
    window.addEventListener('selp-interactions', onUpdate)
    return () => {
      disposed = true
      clearInterval(timer)
      window.removeEventListener('selp-interactions', onUpdate)
    }
  }, [sessionId, enabled])

  const openForm = (request: InteractionRequest) => {
    setActive(request)
    setValues({})
    setNote('')
    setError('')
  }

  const setValue = (name: string, value: unknown) => {
    setValues((current) => ({ ...current, [name]: value }))
    setError('')
  }

  const respond = async (status: 'submitted' | 'cancelled') => {
    if (!active || busyRef.current) return
    busyRef.current = true
    setBusy(true)
    setError('')
    try {
      const normalized = status === 'cancelled' ? {} : Object.fromEntries(active.fields
        .filter((field) => field.required || (values[field.name] !== undefined && values[field.name] !== ''))
        .map((field) => [field.name, values[field.name] ?? (field.type === 'boolean' ? false : field.type === 'multiselect' ? [] : '')]))
      const missing = active.fields.find((field) => field.required && field.type === 'multiselect' && !(normalized[field.name] as string[])?.length)
      if (missing) { setError(`请选择“${missing.label}”`); return }
      await api.respondInteraction(active.session_id, active.id, status, normalized, note)
      window.dispatchEvent(new Event('selp-interactions'))
      setActive(null)
      setRequests((prev) => prev.filter((item) => item.id !== active.id))
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason))
    } finally {
      busyRef.current = false
      setBusy(false)
    }
  }

  const renderField = (field: FormField) => {
    const value = values[field.name]
    const label = <>{field.label}{field.required && <span className="request-required">必填</span>}</>
    if (field.type === 'multiselect') {
      const selected = (value as string[]) || []
      return <div className="request-field" key={field.name}>
        <span className="request-field__label">{label}</span>
        <div className="request-choices">
          {field.options?.map((option) => <button
            type="button"
            key={option}
            className={`request-choice ${selected.includes(option) ? 'is-on' : ''}`}
            onClick={() => setValue(field.name, selected.includes(option) ? selected.filter((item) => item !== option) : [...selected, option])}
          >{option}</button>)}
        </div>
      </div>
    }
    if (field.type === 'select') {
      // 单选直接平铺成按钮组，避免手机上原生 select 弹出难看的滚轮/选择框。
      return <div className="request-field" key={field.name}>
        <span className="request-field__label">{label}</span>
        <div className="request-choices">
          {field.options?.map((option) => <button
            type="button"
            key={option}
            className={`request-choice ${value === option ? 'is-on' : ''}`}
            onClick={() => setValue(field.name, option)}
          >{option}</button>)}
        </div>
      </div>
    }
    if (field.type === 'boolean') {
      return <button type="button" key={field.name} className={`request-toggle ${value ? 'is-on' : ''}`} onClick={() => setValue(field.name, !value)}>
        <span className="request-toggle__box">{value ? '✓' : ''}</span>{label}
      </button>
    }
    return <label className="request-field" key={field.name}>
      <span className="request-field__label">{label}</span>
      {field.type === 'textarea'
        ? <textarea rows={3} value={String(value ?? '')} onChange={(e) => setValue(field.name, e.target.value)} />
        : <input
            type={field.type === 'number' ? 'number' : field.type === 'password' ? 'password' : 'text'}
            step={field.type === 'number' ? 'any' : undefined}
            autoComplete={field.type === 'password' ? 'off' : undefined}
            value={String(value ?? '')}
            onChange={(e) => setValue(field.name, field.type === 'number' ? (e.target.value === '' ? undefined : Number(e.target.value)) : e.target.value)}
          />}
    </label>
  }

  if (!enabled || !requests.length) return null

  return <>
    <div className="interaction-cards">
      {requests.map((request) => <button key={request.id} className="interaction-card" onClick={() => openForm(request)}>
        <span className="interaction-card__icon">📝</span>
        <span className="interaction-card__body">
          <strong>{request.title}</strong>
          <small>等待{request.fields.length ? '填写' : '确认'} · 点击处理</small>
        </span>
        <span className="interaction-card__arrow">›</span>
      </button>)}
    </div>

    <Sheet
      open={Boolean(active)}
      title={active?.title || '需要你填写'}
      onClose={() => setActive(null)}
      footer={active && <>
        <button className="btn btn-ghost sheet__btn" disabled={busy} onClick={() => void respond('cancelled')}>取消请求</button>
        <button className="btn btn-primary sheet__btn" disabled={busy} onClick={() => void respond('submitted')}>{busy ? '提交中…' : '提交并继续'}</button>
      </>}
    >
      {active && <div className="request-form">
        {active.message && <p className="request-message">{active.message}</p>}
        {active.fields.map(renderField)}
        <label className="request-field">
          <span className="request-field__label">补充说明<span className="request-optional">可选</span></span>
          <textarea rows={2} value={note} placeholder="表单以外还想说的，会一并交给 Agent" onChange={(e) => setNote(e.target.value)} />
        </label>
        {error && <p className="request-error" role="alert">{error}</p>}
      </div>}
    </Sheet>
  </>
}

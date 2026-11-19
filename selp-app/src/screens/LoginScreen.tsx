import { useState } from 'react'
import * as api from '../api'

export default function LoginScreen({ onLoggedIn }: { onLoggedIn: () => void }) {
  const [code, setCode] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    if (busy) return
    setError('')
    if (!code.trim()) { setError('请输入访问码'); return }
    setBusy(true)
    try {
      await api.login(code.trim().toUpperCase())
      onLoggedIn()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="screen login-screen">
      <div className="login-card">
        <div className="login-brand">
          <div className="login-logo">S</div>
          <h1>Selp Agent</h1>
          <p>远程控制你的 AI 助手</p>
        </div>
        <form onSubmit={submit} className="login-form">
          <label>
            访问码
            <input
              value={code}
              onChange={(e) => setCode(e.target.value)}
              placeholder="请输入 12 位访问码"
              autoCapitalize="characters"
              autoCorrect="off"
              spellCheck={false}
              autoFocus
            />
          </label>
          {error && <p className="form-error" role="alert">{error}</p>}
          <button className="btn-primary" type="submit" disabled={busy}>
            {busy ? '连接中…' : '连接'}
          </button>
        </form>
        <p className="login-tip">访问码在电脑端「设置 → 远程访问」中生成、查看与更换。</p>
      </div>
    </div>
  )
}

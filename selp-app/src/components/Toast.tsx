import { useEffect, useState } from 'react'
import { onNotice, type NoticePayload } from '../notifier'

/** 应用内轻提示：任务完成/失败/需要填写等，3 秒自动消失，点一下立即关。 */
export default function Toast() {
  const [notice, setNotice] = useState<(NoticePayload & { id: number }) | null>(null)

  useEffect(() => {
    const off = onNotice((payload) => setNotice({ ...payload, id: Date.now() + Math.random() }))
    return off
  }, [])

  useEffect(() => {
    if (!notice) return
    const timer = setTimeout(() => setNotice((current) => current?.id === notice.id ? null : current), 3200)
    return () => clearTimeout(timer)
  }, [notice])

  if (!notice) return null
  return (
    <div
      className={`app-toast app-toast--${notice.tone}`}
      role="status"
      onClick={() => setNotice(null)}
    >
      <span className="app-toast__dot" aria-hidden="true" />
      <div className="app-toast__text">
        <strong>{notice.title}</strong>
        {notice.body && <span>{notice.body}</span>}
      </div>
    </div>
  )
}

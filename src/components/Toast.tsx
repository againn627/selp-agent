import { useEffect } from 'react'
import { CircleAlert, Info } from 'lucide-react'
import { useUIStore } from '@/stores/uiStore'

export default function Toast() {
  const notice = useUIStore((state) => state.notice)
  const clearNotice = useUIStore((state) => state.clearNotice)

  useEffect(() => {
    if (!notice) return
    const timer = window.setTimeout(() => clearNotice(notice.id), 2000)
    return () => window.clearTimeout(timer)
  }, [notice, clearNotice])

  if (!notice) return null
  const Icon = notice.tone === 'error' ? CircleAlert : Info
  return (
    <div className={`app-toast app-toast--${notice.tone}`} role="status">
      <Icon size={15} />
      <span>{notice.message}</span>
    </div>
  )
}

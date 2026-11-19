/**
 * 手机端通知中心。
 *
 * 数据来源是后端的全局事件（/api/events），事件本身只有 run_id/session_id/status，
 * 没有标题文案，标题由调用方从会话列表查出后传进来。
 *
 * 策略与桌面端一致：
 * - 页面在前台（可见）：只发应用内 Toast，不弹系统通知；
 * - 页面在后台但还活着：用 Service Worker 弹系统通知（点击可跳回对应会话）；
 * - App 被彻底杀掉后 SSE 断开，收不到任何通知——PWA 的固有限制，不做 Web Push。
 *
 * 同一轮任务可能被“自己发的 SSE 终态”和“全局事件”两条路各报一次，
 * 用 run_id 去重，弹过就不再弹。
 */

export type NoticeTone = 'success' | 'error' | 'warning' | 'info'

export interface NoticePayload {
  tone: NoticeTone
  title: string
  body?: string
}

const NOTICE_EVENT = 'selp-notice'
const notifiedRuns = new Set<string>()
const notifiedInteractions = new Set<string>()

/** 监听应用内提示（Toast 组件订阅）。 */
export function onNotice(handler: (notice: NoticePayload) => void): () => void {
  const listener = (event: Event) => handler((event as CustomEvent<NoticePayload>).detail)
  window.addEventListener(NOTICE_EVENT, listener)
  return () => window.removeEventListener(NOTICE_EVENT, listener)
}

/** 发一条应用内提示，交给 Toast 组件显示。 */
export function showNotice(notice: NoticePayload): void {
  window.dispatchEvent(new CustomEvent<NoticePayload>(NOTICE_EVENT, { detail: notice }))
}

/** 首次交互后请求系统通知权限；already granted/denied 都不再打扰。 */
export async function requestNotificationPermission(): Promise<void> {
  if (!('Notification' in window)) return
  if (Notification.permission !== 'default') return
  try {
    await Notification.requestPermission()
  } catch {
    /* 某些浏览器不允许在非用户手势里请求，忽略即可，下次再试 */
  }
}

function showSystemNotification(title: string, body: string, url: string, tag: string): void {
  if (!('Notification' in window) || Notification.permission !== 'granted') return
  // 后台通知统一交给 Service Worker：即使页面此刻不可交互，通知也挂得住，
  // 且点击时能用 notificationclick 打开/聚焦到对应会话。
  if ('serviceWorker' in navigator) {
    void navigator.serviceWorker.ready
      .then((registration) => registration.showNotification(title, {
        body,
        tag,
        icon: '/icon.svg',
        badge: '/icon.svg',
        data: { url },
      } as NotificationOptions))
      .catch(() => undefined)
    return
  }
  // 没有 SW 时退回页面级通知（点击无法可靠跳转，仅作提示）。
  try {
    const notification = new Notification(title, { body, tag, icon: '/icon.svg' })
    notification.onclick = () => {
      window.focus()
      window.location.assign(url)
      notification.close()
    }
  } catch {
    /* 通知构造失败不影响主流程 */
  }
}

export interface TaskNoticeInput {
  /** 用于去重；同一 run 只通知一次。为空则不去重。 */
  runId?: string
  tone: NoticeTone
  title: string
  body?: string
  sessionId?: string
}

/**
 * 统一的任务结果通知入口。
 * 前台发应用内 Toast；后台额外弹系统通知。返回是否真的发了（去重后）。
 */
export function notifyTask(input: TaskNoticeInput): boolean {
  if (input.runId) {
    if (notifiedRuns.has(input.runId)) return false
    notifiedRuns.add(input.runId)
    // 防止 Set 无限增长：只保留最近 200 个 run_id。
    if (notifiedRuns.size > 200) {
      const oldest = notifiedRuns.values().next().value
      if (oldest) notifiedRuns.delete(oldest)
    }
  }
  const visible = isPageVisible()
  if (visible) {
    // 在应用内：只发应用内提示。
    showNotice({ tone: input.tone, title: input.title, body: input.body })
  } else {
    // 不在应用内：只发系统通知（点击可跳回会话），不发会被节流的页面 Toast。
    const url = input.sessionId ? `/?session=${encodeURIComponent(input.sessionId)}` : '/'
    showSystemNotification(input.title, input.body || '', url, `run-${input.runId || Date.now()}`)
  }
  return true
}

/** 需要填写的通知：按 request_id 去重（桌面端同等逻辑）。返回是否新弹。 */
export function notifyInputRequired(input: { requestId: string; sessionId: string; title: string; sessionTitle?: string }): boolean {
  if (notifiedInteractions.has(input.requestId)) return false
  notifiedInteractions.add(input.requestId)
  const body = input.sessionTitle ? `${input.sessionTitle}\n${input.title}` : input.title
  if (isPageVisible()) {
    showNotice({ tone: 'warning', title: 'Selp Agent · 需要你填写', body: input.title })
  } else {
    const url = `/?session=${encodeURIComponent(input.sessionId)}`
    showSystemNotification('Selp Agent · 需要你填写', body, url, `input-${input.requestId}`)
  }
  return true
}

/** 页面可见时清掉一条未读提示由调用方处理；这里只暴露可见性判断，方便复用。 */
export function isPageVisible(): boolean {
  return typeof document === 'undefined' || document.visibilityState === 'visible'
}

/** 聊天附件：手机上传的文件与电脑本地文件共用同一结构，最终都以电脑上的绝对路径发给后端。 */
import { ApiError, getToken, getBaseUrl } from './api'

export interface ChatAttachment {
  type: 'image' | 'file' | 'directory'
  path: string
  name: string
  /** 本地预览地址（仅前端展示用，不发给后端）。 */
  preview?: string
  /** 上传中标记。 */
  uploading?: boolean
}

/** multipart 上传走原生 fetch：req() 只处理 JSON，不能带 FormData。 */
export async function uploadFile(file: File): Promise<ChatAttachment> {
  const base = getBaseUrl() || (typeof window !== 'undefined' ? window.location.origin : '')
  if (!base) throw new Error('无法确定后端地址')
  const token = getToken()
  const form = new FormData()
  form.append('file', file, file.name)
  const headers: Record<string, string> = {}
  if (token) headers.Authorization = `Bearer ${token}`
  const res = await fetch(`${base}/api/attachments/upload`, { method: 'POST', headers, body: form })
  if (!res.ok) {
    if (res.status === 401) throw new ApiError(401, '登录已过期，请重新输入访问码')
    const failure = await res.json().catch(() => null)
    throw new ApiError(res.status, failure?.detail || `上传失败 (${res.status})`)
  }
  return res.json() as Promise<ChatAttachment>
}

/** 手机录音 WAV 转发给后端转写（后端持有语音服务令牌）。 */
export async function transcribeWav(blob: Blob, language?: string): Promise<string> {
  const base = getBaseUrl() || (typeof window !== 'undefined' ? window.location.origin : '')
  if (!base) throw new Error('无法确定后端地址')
  const token = getToken()
  const form = new FormData()
  form.append('file', blob, 'speech.wav')
  if (language) form.append('language', language)
  const headers: Record<string, string> = {}
  if (token) headers.Authorization = `Bearer ${token}`
  const res = await fetch(`${base}/api/services/asr/transcribe`, { method: 'POST', headers, body: form })
  if (!res.ok) {
    if (res.status === 401) throw new ApiError(401, '登录已过期，请重新输入访问码')
    const failure = await res.json().catch(() => null)
    throw new ApiError(res.status, failure?.detail || `转写失败 (${res.status})`)
  }
  const data = await res.json() as { text?: string }
  return String(data.text || '').trim()
}

/** 图片本地预览地址，选择后用 objectURL 展示，发送后由后端 path 渲染。 */
export function previewUrl(file: File): string {
  return URL.createObjectURL(file)
}

/** 语音播报：把后端返回的 base64 音频解码后播放（手机端）。 */
import * as api from './api'

let current: HTMLAudioElement | null = null
let currentUrl = ''

function base64ToBlob(base64: string, mime: string): Blob {
  const binary = atob(base64)
  const bytes = new Uint8Array(binary.length)
  for (let i = 0; i < binary.length; i += 1) bytes[i] = binary.charCodeAt(i)
  return new Blob([bytes], { type: mime || 'audio/wav' })
}

export function stopSpeaking(): void {
  if (current) {
    current.pause()
    current.currentTime = 0
    current = null
  }
  if (currentUrl) {
    URL.revokeObjectURL(currentUrl)
    currentUrl = ''
  }
}

/** 播报一段文字；失败时抛错，由调用方提示。 */
export async function speakText(text: string): Promise<void> {
  const clean = (text || '').trim()
  if (!clean) return
  const result = await api.speak(clean)
  stopSpeaking()
  currentUrl = URL.createObjectURL(base64ToBlob(result.audio, result.content_type))
  current = new Audio(currentUrl)
  current.onended = () => stopSpeaking()
  await current.play()
}

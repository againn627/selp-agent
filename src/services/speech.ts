/** 语音播报：把后端返回的 base64 音频解码后播放。 */
import * as api from './api'
import { useUIStore } from '@/stores/uiStore'

let current: HTMLAudioElement | null = null
let currentUrl = ''

/** base64 -> Blob（兼容大字符串，分块解码避免栈溢出）。 */
function base64ToBlob(base64: string, mime: string): Blob {
  const binary = atob(base64)
  const bytes = new Uint8Array(binary.length)
  for (let i = 0; i < binary.length; i += 1) bytes[i] = binary.charCodeAt(i)
  return new Blob([bytes], { type: mime || 'audio/wav' })
}

/** 停止当前正在播放的播报。 */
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

/** 播报一段文字；再次调用会替换上一段。 */
export async function speakText(text: string): Promise<void> {
  const clean = (text || '').trim()
  if (!clean) return
  try {
    const result = await api.speak('tts', clean)
    stopSpeaking()
    currentUrl = URL.createObjectURL(base64ToBlob(result.audio, result.content_type))
    current = new Audio(currentUrl)
    current.onended = () => stopSpeaking()
    await current.play()
  } catch (error) {
    useUIStore.getState().showNotice(
      error instanceof Error ? error.message : '语音播报失败',
      'error',
    )
  }
}

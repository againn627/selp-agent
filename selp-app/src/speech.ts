/** 语音播报：把后端返回的 base64 音频解码后播放（手机端）。 */
import * as api from './api'

let current: HTMLAudioElement | null = null
let currentUrl = ''
let currentKey: string | null = null
// 每次播报递增；播报完成时校验，避免旧请求后返回时停掉新一轮播放。
let generation = 0

export type SpeakState = 'idle' | 'loading' | 'speaking'
type Listener = (key: string, state: SpeakState) => void
const listeners = new Set<Listener>()

/** 订阅播报状态；listener 只响应自己那条（key 匹配）的变化。 */
export function onSpeakingChange(listener: Listener): () => void {
  listeners.add(listener)
  return () => { listeners.delete(listener) }
}

function notify(state: SpeakState): void {
  for (const listener of listeners) listener(currentKey ?? '', state)
}

// 微信 / iOS 内置浏览器：静音 WAV（data URI，零网络请求），点击时先播一次解锁音频。
const SILENT_WAV = 'data:audio/wav;base64,UklGRiYAAABXQVZFZm10IBAAAAABAAEAQB8AAIA+AAACABAAZGF0YQIAAAAAAA=='
let unlockEl: HTMLAudioElement | null = null
let unlockCtx: AudioContext | null = null

/** 必须在用户点击的同步调用栈里执行：先播静音音频、再 resume AudioContext。
 *  否则 await 网络请求后 play() 会因用户激活态失效被拦截（微信里就是"点了没反应"）。 */
function unlockAudio(): void {
  try {
    if (!unlockEl) unlockEl = new Audio(SILENT_WAV)
    try { unlockEl.currentTime = 0 } catch { /* 上一轮还没播完时忽略 */ }
    const p = unlockEl.play()
    if (p) p.catch(() => {})
  } catch { /* 浏览器不支持时忽略 */ }
  try {
    const Ctor = window.AudioContext || (window as any).webkitAudioContext
    if (Ctor) {
      if (!unlockCtx) unlockCtx = new Ctor()
      if (unlockCtx.state === 'suspended') void unlockCtx.resume()
    }
  } catch { /* 不支持时忽略 */ }
}

function base64ToBlob(base64: string, mime: string): Blob {
  const binary = atob(base64)
  const bytes = new Uint8Array(binary.length)
  for (let i = 0; i < binary.length; i += 1) bytes[i] = binary.charCodeAt(i)
  return new Blob([bytes], { type: mime || 'audio/wav' })
}

/** 清洗文本：过滤英文、emoji 和 Markdown 标记。当前是纯中文模型，英文读不出来。 */
export function cleanForSpeech(text: string): string {
  return (text || '')
    .replace(/```[\s\S]*?```/g, ' ')
    .replace(/`[^`]*`/g, ' ')
    .replace(/!\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/^\s{0,3}#{1,6}\s+/gm, '')
    .replace(/^\s*[-*+]\s+/gm, '')
    .replace(/^\s*>\s?/gm, '')
    .replace(/^\s*(---+|\*\*\*+|___+)\s*$/gm, ' ')
    .replace(/(\*\*|__)(.*?)\1/g, '$2')
    .replace(/(\*|_)(.*?)\1/g, '$2')
    .replace(/~~(.*?)~~/g, '$1')
    .replace(/[\u{1F000}-\u{1FAFF}\u{2600}-\u{27BF}\u{2190}-\u{21FF}\u{2B00}-\u{2BFF}\u{FE0F}\u{200D}]/gu, ' ')
    .replace(/[A-Za-z]+/g, ' ')
    .replace(/(?<=\s)-(?=\d)/g, '')
    .replace(/([\u4e00-\u9fff])\s+([\u4e00-\u9fff，。！？；、])/g, '$1$2')
    .replace(/[ \t]+/g, ' ')
    .replace(/\n{2,}/g, '，')
    .replace(/\s+/g, ' ')
    .trim()
    .replace(/^[^\u4e00-\u9fff0-9]+$/, '')
}

export function stopSpeaking(): void {
  generation += 1
  if (current || currentKey) {
    // 先广播 idle（此时 currentKey 还在），再清空——顺序反了会发出空 key，
    // 按钮按 key 过滤就匹配不上，永远卡在"合成中/停止"。
    notify('idle')
    if (current) {
      current.pause()
      current.currentTime = 0
      current.onended = null
      current.onerror = null
    }
    current = null
    currentKey = null
    if (currentUrl) URL.revokeObjectURL(currentUrl)
    currentUrl = ''
  }
}

/** 播报一段文字；失败时抛错，由调用方提示。 */
export async function speakText(text: string, key: string): Promise<void> {
  const clean = cleanForSpeech(text)
  if (!clean) return
  // 微信 / iOS：在用户点击的同步栈里先解锁音频，再进入异步合成。
  unlockAudio()
  stopSpeaking()
  const myGen = generation
  currentKey = key
  notify('loading') // 点击立刻反馈"合成中…"
  try {
    const result = await api.speak(clean)
    if (myGen !== generation) return
    const url = URL.createObjectURL(base64ToBlob(result.audio, result.content_type))
    currentUrl = url
    current = new Audio(url)
    current.setAttribute('playsinline', '')
    current.onended = () => { if (myGen === generation) stopSpeaking() }
    // 等音频真正开始播放（oncanplay 或 play() resolve）再切 speaking 态；被拦截则报错。
    await new Promise<void>((resolve, reject) => {
      const audio = current!
      let settled = false
      const done = () => { if (!settled) { settled = true; resolve() } }
      const fail = () => { if (!settled) { settled = true; reject(new Error('播放被浏览器拦截，请再点一次播报')) } }
      audio.oncanplay = done
      audio.onerror = fail
      const p = audio.play()
      if (p) p.then(done).catch(fail)
    })
    if (myGen === generation) notify('speaking')
  } catch (error) {
    if (myGen !== generation) return
    stopSpeaking() // 广播 idle 让按钮恢复可点；错误由调用方用提示条显示（同桌面端）
    throw error
  }
}

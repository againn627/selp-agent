/** 语音播报：把后端返回的 base64 音频解码后播放。 */
import * as api from './api'
import { useUIStore } from '@/stores/uiStore'

let current: HTMLAudioElement | null = null
let currentUrl = ''
let currentKey: string | null = null
// 每次发起播报递增；停止或新播报时作废旧任务，让正在合成/排队的分段退出。
let generation = 0
export type SpeakState = 'idle' | 'loading' | 'speaking'
type Listener = (key: string, state: SpeakState) => void
const listeners = new Set<Listener>()

/** 订阅播报状态变化；返回取消订阅函数。listener 收到 (播报发起方 key, 状态)。 */
export function onSpeakingChange(listener: Listener): () => void {
  listeners.add(listener)
  return () => { listeners.delete(listener) }
}

function notify(state: SpeakState): void {
  for (const listener of listeners) listener(currentKey ?? '', state)
}

/** base64 -> Blob（兼容大字符串，分块解码避免栈溢出）。 */
function base64ToBlob(base64: string, mime: string): Blob {
  const binary = atob(base64)
  const bytes = new Uint8Array(binary.length)
  for (let i = 0; i < binary.length; i += 1) bytes[i] = binary.charCodeAt(i)
  return new Blob([bytes], { type: mime || 'audio/wav' })
}

/** 清洗文本：去掉英文、emoji/符号表情和 Markdown 标记，避免 TTS 读不出或读错乱。
 *  当前用的是纯中文模型，英文单词读不出来，所以播报前先把英文字母过滤掉。 */
export function cleanForSpeech(text: string): string {
  return (text || '')
    // 代码块 / 行内代码
    .replace(/```[\s\S]*?```/g, ' ')
    .replace(/`[^`]*`/g, ' ')
    // 图片、链接：只留文字
    .replace(/!\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/\[([^\]]*)\]\([^)]*\)/g, '$1')
    // 标题标记、列表标记、引用标记、分隔线
    .replace(/^\s{0,3}#{1,6}\s+/gm, '')
    .replace(/^\s*[-*+]\s+/gm, '')
    .replace(/^\s*>\s?/gm, '')
    .replace(/^\s*(---+|\*\*\*+|___+)\s*$/gm, ' ')
    // 加粗 / 斜体 / 删除线标记
    .replace(/(\*\*|__)(.*?)\1/g, '$2')
    .replace(/(\*|_)(.*?)\1/g, '$2')
    .replace(/~~(.*?)~~/g, '$1')
    // emoji 与符号表情（各符号平面 + 杂项符号 + 变体选择符/连接符）
    .replace(/[\u{1F000}-\u{1FAFF}\u{2600}-\u{27BF}\u{2190}-\u{21FF}\u{2B00}-\u{2BFF}\u{FE0F}\u{200D}]/gu, ' ')
    // 英文字母串（纯中文模型无法朗读，直接过滤；数字和中文标点保留）
    .replace(/[A-Za-z]+/g, ' ')
    // 英文删掉后残留的孤立连字符（如 GPT-4 -> -4 -> 4）
    .replace(/(?<=\s)-(?=\d)/g, '')
    // 去掉中英混排处残留的孤立空格（如"学习  希望" -> "学习希望"、"学习 ，" -> "学习，"）
    .replace(/([\u4e00-\u9fff])\s+([\u4e00-\u9fff，。！？；、])/g, '$1$2')
    // 折叠空白
    .replace(/[ \t]+/g, ' ')
    .replace(/\n{2,}/g, '，')
    .replace(/\s+/g, ' ')
    .trim()
    // 纯英文/纯符号段落过滤后没有可读内容，直接返回空串跳过播报
    .replace(/^[^\u4e00-\u9fff0-9]+$/, '')
}

/** 停止当前播报：停止播放、作废旧任务、丢弃后续分段。 */
export function stopSpeaking(): void {
  generation += 1
  if (current || currentKey) {
    // 必须先广播 idle，再清空 currentKey：notify 用的是当前 currentKey，
    // 若先清空，广播出去的 key 是空串，发起方按 key 过滤时匹配不上，
    // 按钮就会永远卡在"合成中/停止"，再点停止也没反应。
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

/** 按标点把长文本切成短句，单段不超过 maxChars；中英文标点都认。 */
export function splitForSpeech(text: string, maxChars = 60): string[] {
  const parts = text
    .split(/(?<=[。！？；!?;,.，])\s*/)
    .map((s) => s.trim())
    .filter(Boolean)
  const chunks: string[] = []
  let buf = ''
  for (const part of parts) {
    if (part.length > maxChars) {
      // 单个分句仍超长：按字数硬切，避免一段合成过久
      if (buf) { chunks.push(buf); buf = '' }
      for (let i = 0; i < part.length; i += maxChars) chunks.push(part.slice(i, i + maxChars))
    } else if ((buf + part).length > maxChars) {
      chunks.push(buf)
      buf = part
    } else {
      buf += part
    }
  }
  if (buf) chunks.push(buf)
  return chunks.length ? chunks : [text]
}

/** 合成一段，返回 { audio, url }；返回 null 表示任务已被作废。 */
async function synthChunk(text: string, myGen: number): Promise<{ audio: HTMLAudioElement; url: string } | null> {
  const result = await api.speak('tts', text)
  if (myGen !== generation) return null // 已被停止/替换
  const url = URL.createObjectURL(base64ToBlob(result.audio, result.content_type || 'audio/wav'))
  return { audio: new Audio(url), url }
}

/**
 * 分段串行播报：首段合成完立刻播放，播放时预合成下一段，衔接更顺、首播更快。
 * 再次调用会替换上一段；播放中/合成中点停止可中断。
 * key 用于让发起方只响应自己那条播报的状态（同时只有一条在播）。
 */
export async function speakText(text: string, key: string): Promise<void> {
  const clean = cleanForSpeech(text)
  if (!clean) return
  stopSpeaking() // 先停掉上一条，同时递增 generation
  const myGen = generation
  currentKey = key
  notify('loading')
  const chunks = splitForSpeech(clean)
  const urls: string[] = []
  let nextPrefetch: Promise<{ audio: HTMLAudioElement; url: string } | null> | null = null
  const releaseUrls = () => { for (const url of urls) URL.revokeObjectURL(url); urls.length = 0 }
  try {
    // 首段：合成中显示"合成中"，完成即播放
    const first = await synthChunk(chunks[0], myGen)
    if (!first || myGen !== generation) { if (first) URL.revokeObjectURL(first.url); return }
    urls.push(first.url)
    let piece = first.audio
    for (let i = 0; i < chunks.length; i += 1) {
      if (myGen !== generation) { releaseUrls(); return }
      // 播放当前段的同时，预合成下一段
      if (i + 1 < chunks.length && !nextPrefetch) {
        nextPrefetch = synthChunk(chunks[i + 1], myGen)
      }
      await new Promise<void>((resolve) => {
        if (myGen !== generation) { resolve(); return }
        current = piece
        current.onended = () => resolve()
        current.onerror = () => resolve()
        notify('speaking')
        piece.play().catch(() => resolve())
      })
      if (myGen !== generation) { releaseUrls(); return }
      current = null
      if (i + 1 < chunks.length) {
        const next = (await nextPrefetch) ?? (await synthChunk(chunks[i + 1], myGen))
        nextPrefetch = null
        if (!next || myGen !== generation) { if (next) URL.revokeObjectURL(next.url); releaseUrls(); return }
        urls.push(next.url)
        piece = next.audio
      }
    }
    stopSpeaking()
    releaseUrls()
  } catch (error) {
    if (myGen !== generation) { releaseUrls(); return }
    stopSpeaking()
    releaseUrls()
    useUIStore.getState().showNotice(
      error instanceof Error ? error.message : '语音播报失败',
      'error',
    )
  }
}

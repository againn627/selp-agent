/**
 * 手机端录音：采集 PCM 重采样到 16 kHz 单声道 WAV。
 * 与桌面端 recorder.ts 同一套编码，区别是转写必须走 selp-agent 后端转发
 * （语音服务只监听 127.0.0.1，令牌也不能暴露给手机）。
 */
import { transcribeWav } from '../attachments'

const TARGET_RATE = 16000

function resample(input: Float32Array, inputRate: number, targetRate: number): Float32Array {
  if (inputRate === targetRate || input.length === 0) return input
  const ratio = inputRate / targetRate
  const output = new Float32Array(Math.round(input.length / ratio))
  for (let i = 0; i < output.length; i += 1) {
    const pos = i * ratio
    const index = Math.floor(pos)
    const next = Math.min(index + 1, input.length - 1)
    output[i] = input[index] * (1 - (pos - index)) + input[next] * (pos - index)
  }
  return output
}

function encodeWav(chunks: Float32Array[], sampleRate: number): Blob {
  const total = chunks.reduce((sum, c) => sum + c.length, 0)
  const merged = new Float32Array(total)
  let offset = 0
  for (const chunk of chunks) { merged.set(chunk, offset); offset += chunk.length }
  const buffer = new ArrayBuffer(44 + merged.length * 2)
  const view = new DataView(buffer)
  const write = (pos: number, text: string) => {
    for (let i = 0; i < text.length; i += 1) view.setUint8(pos + i, text.charCodeAt(i))
  }
  write(0, 'RIFF'); view.setUint32(4, 36 + merged.length * 2, true); write(8, 'WAVE')
  write(12, 'fmt '); view.setUint32(16, 16, true); view.setUint16(20, 1, true)
  view.setUint16(22, 1, true); view.setUint32(24, sampleRate, true)
  view.setUint32(28, sampleRate * 2, true); view.setUint16(32, 2, true); view.setUint16(34, 16, true)
  write(36, 'data'); view.setUint32(40, merged.length * 2, true)
  let cursor = 44
  for (let i = 0; i < merged.length; i += 1, cursor += 2) {
    const s = Math.max(-1, Math.min(1, merged[i]))
    view.setInt16(cursor, s < 0 ? s * 0x8000 : s * 0x7fff, true)
  }
  return new Blob([buffer], { type: 'audio/wav' })
}

export interface Recorder {
  stop(): Promise<Blob | null>
  cancel(): void
}

/** 开始录音；权限/设备异常时抛出可读错误。 */
export async function startRecording(minSeconds = 0.3): Promise<Recorder> {
  if (!navigator.mediaDevices?.getUserMedia) throw new Error('当前浏览器不支持录音，请用系统浏览器打开')
  let stream: MediaStream
  try {
    stream = await navigator.mediaDevices.getUserMedia({
      audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true },
    })
  } catch (error) {
    const name = (error as DOMException)?.name || ''
    if (name === 'NotAllowedError') throw new Error('麦克风权限被拒绝，请在浏览器设置里允许')
    if (name === 'NotFoundError') throw new Error('没有找到可用的麦克风')
    throw new Error('无法打开麦克风')
  }

  const context = new AudioContext()
  const source = context.createMediaStreamSource(stream)
  const processor = context.createScriptProcessor(4096, 1, 1)
  const chunks: Float32Array[] = []
  const startedAt = Date.now()
  let closed = false
  processor.onaudioprocess = (event) => {
    if (closed) return
    chunks.push(new Float32Array(event.inputBuffer.getChannelData(0)))
  }
  source.connect(processor)
  processor.connect(context.destination)

  const release = () => {
    if (closed) return
    closed = true
    processor.onaudioprocess = null
    try { source.disconnect() } catch { /* 已断开 */ }
    try { processor.disconnect() } catch { /* 已断开 */ }
    for (const track of stream.getTracks()) track.stop()
    void context.close().catch(() => undefined)
  }

  return {
    async stop() {
      const seconds = (Date.now() - startedAt) / 1000
      release()
      if (seconds < minSeconds || chunks.length === 0) return null
      const total = chunks.reduce((sum, c) => sum + c.length, 0)
      const joined = new Float32Array(total)
      let offset = 0
      for (const c of chunks) { joined.set(c, offset); offset += c.length }
      return encodeWav([resample(joined, context.sampleRate || 48000, TARGET_RATE)], TARGET_RATE)
    },
    cancel: release,
  }
}

/** 确保语音服务就绪并转写：先尝试启动服务（幂等），再预热，最后转发 WAV。 */
export async function speechToText(blob: Blob): Promise<string> {
  const { startService, warmupService } = await import('../api')
  try {
    await startService('asr')
  } catch {
    // 线上/外部服务没有本机启动命令时，start 会失败；只要转写能通就继续。
  }
  try {
    await warmupService('asr')
  } catch {
    // 预热失败不阻断转写（服务可能不支持预热接口）。
  }
  return transcribeWav(blob)
}

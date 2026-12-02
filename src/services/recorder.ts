/**
 * 录音与 WAV 编码。
 *
 * 用 Web Audio 采集 PCM，自行重采样到 16 kHz 单声道并封装成 WAV：
 * 浏览器默认的 MediaRecorder 只能出 webm/opus，本地语音服务解不了，
 * 而机器上没装 ffmpeg，所以这里直接出服务端能吃的格式。
 *
 * 录音数据只存在内存里，不落盘、不写入任何应用数据目录。
 */

const TARGET_RATE = 16000

/** 把任意采样率的 Float32 PCM 线性插值重采样到目标采样率。 */
function resample(input: Float32Array, inputRate: number, targetRate: number): Float32Array {
  if (inputRate === targetRate || input.length === 0) return input
  const ratio = inputRate / targetRate
  const length = Math.round(input.length / ratio)
  const output = new Float32Array(length)
  for (let i = 0; i < length; i += 1) {
    const position = i * ratio
    const index = Math.floor(position)
    const next = Math.min(index + 1, input.length - 1)
    const fraction = position - index
    output[i] = input[index] * (1 - fraction) + input[next] * fraction
  }
  return output
}

/** 把多段 Float32 PCM 合并成 16-bit 单声道 WAV。 */
function encodeWav(chunks: Float32Array[], sampleRate: number): Blob {
  const total = chunks.reduce((sum, chunk) => sum + chunk.length, 0)
  const merged = new Float32Array(total)
  let offset = 0
  for (const chunk of chunks) {
    merged.set(chunk, offset)
    offset += chunk.length
  }
  const buffer = new ArrayBuffer(44 + merged.length * 2)
  const view = new DataView(buffer)
  const writeText = (position: number, text: string) => {
    for (let i = 0; i < text.length; i += 1) view.setUint8(position + i, text.charCodeAt(i))
  }
  writeText(0, 'RIFF')
  view.setUint32(4, 36 + merged.length * 2, true)
  writeText(8, 'WAVE')
  writeText(12, 'fmt ')
  view.setUint32(16, 16, true)
  view.setUint16(20, 1, true)
  view.setUint16(22, 1, true)
  view.setUint32(24, sampleRate, true)
  view.setUint32(28, sampleRate * 2, true)
  view.setUint16(32, 2, true)
  view.setUint16(34, 16, true)
  writeText(36, 'data')
  view.setUint32(40, merged.length * 2, true)
  let cursor = 44
  for (let i = 0; i < merged.length; i += 1, cursor += 2) {
    const sample = Math.max(-1, Math.min(1, merged[i]))
    view.setInt16(cursor, sample < 0 ? sample * 0x8000 : sample * 0x7fff, true)
  }
  return new Blob([buffer], { type: 'audio/wav' })
}

export interface Recorder {
  /** 停止录音并返回 WAV；录音时长不足 minSeconds 时返回 null。 */
  stop(): Promise<Blob | null>
  /** 放弃本次录音并释放麦克风。 */
  cancel(): void
  /** 当前录音时长（秒）。 */
  elapsed(): number
}

export interface RecorderOptions {
  /** 判定为「有效录音」的最短秒数，短于此视为误触。 */
  minSeconds?: number
  /** 实时音量回调，用于按钮反馈。 */
  onLevel?: (level: number) => void
}

/**
 * 开始录音。调用方拿到 Recorder 后，在用户结束录音时调用 stop()。
 * 麦克风权限被拒或设备不可用时抛出可读的错误。
 */
export async function startRecording(options: RecorderOptions = {}): Promise<Recorder> {
  const minSeconds = options.minSeconds ?? 0.3
  if (!navigator.mediaDevices?.getUserMedia) {
    throw new Error('当前环境不支持录音')
  }
  let stream: MediaStream
  try {
    stream = await navigator.mediaDevices.getUserMedia({
      audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true },
    })
  } catch (error) {
    const name = (error as DOMException)?.name || ''
    if (name === 'NotAllowedError') throw new Error('麦克风权限被拒绝，请在系统设置里允许')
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
    const data = event.inputBuffer.getChannelData(0)
    chunks.push(new Float32Array(data))
    if (options.onLevel) {
      let peak = 0
      for (let i = 0; i < data.length; i += 1) {
        const value = Math.abs(data[i])
        if (value > peak) peak = value
      }
      options.onLevel(Math.min(1, peak * 4))
    }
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
      if (seconds < minSeconds) return null
      const merged = chunks.length > 0
        ? resample(concat(chunks), context.sampleRate || 48000, TARGET_RATE)
        : new Float32Array(0)
      if (merged.length === 0) return null
      return encodeWav([merged], TARGET_RATE)
    },
    cancel() {
      release()
    },
    elapsed() {
      return (Date.now() - startedAt) / 1000
    },
  }
}

function concat(chunks: Float32Array[]): Float32Array {
  const total = chunks.reduce((sum, chunk) => sum + chunk.length, 0)
  const merged = new Float32Array(total)
  let offset = 0
  for (const chunk of chunks) {
    merged.set(chunk, offset)
    offset += chunk.length
  }
  return merged
}

/**
 * 把 WAV 发给语音服务转写。
 * 直连语音服务（不经过 selp-agent 后端），少一次转发。
 */
export async function transcribeAudio(
  blob: Blob,
  options: { baseUrl: string; token: string; language?: string; timeout?: number },
): Promise<string> {
  const form = new FormData()
  form.append('file', blob, 'speech.wav')
  if (options.language) form.append('language', options.language)
  const headers: Record<string, string> = {}
  if (options.token) headers.Authorization = `Bearer ${options.token}`
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), (options.timeout ?? 60) * 1000)
  try {
    const response = await fetch(`${options.baseUrl.replace(/\/$/, '')}/v1/audio/transcriptions`, {
      method: 'POST',
      headers,
      body: form,
      signal: controller.signal,
    })
    if (response.status === 401) throw new Error('语音服务令牌不匹配，请检查设置')
    if (!response.ok) {
      const detail = await response.json().catch(() => null)
      throw new Error(detail?.detail || `转写失败（${response.status}）`)
    }
    const data = await response.json()
    return String(data?.text || '').trim()
  } catch (error) {
    if ((error as Error)?.name === 'AbortError') throw new Error('转写超时')
    if (error instanceof TypeError) throw new Error('无法连接语音服务，请确认已启动')
    throw error
  } finally {
    clearTimeout(timer)
  }
}

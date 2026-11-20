import { useRef, useState, type Dispatch, type ReactNode, type SetStateAction } from 'react'
import type { ChatAttachment } from '../attachments'
import { previewUrl, uploadFile } from '../attachments'
import { DirectoryPicker } from './DirectoryPicker'
import { ActionSheet } from './Sheet'
import { Icon } from '../icons'
import { startRecording, speechToText, type Recorder } from '../services/recorder'

export interface AttachmentToolsOptions {
  attachments: ChatAttachment[]
  onChange: Dispatch<SetStateAction<ChatAttachment[]>>
  /** 转写出的文字回填到输入框。 */
  onTranscribe: (text: string) => void
  /** 上传/录音提示。 */
  onNotice?: (text: string, kind?: 'error' | 'info' | 'success') => void
  disabled?: boolean
}

export interface AttachmentTools {
  /** 已选附件缩略图（输入框下方，有附件才显示）。 */
  chips: ReactNode
  /** 附件按钮，放在 composer 工具栏最左（参考桌面端 +）。 */
  attachButton: ReactNode
  /** 语音按钮，放在发送按钮旁边。 */
  micButton: ReactNode
  /** 隐藏的文件 input 与选择弹层。 */
  overlays: ReactNode
}

/**
 * 附件与语音的状态中枢：按钮拆成独立片段，
 * 让「附件」排进工具栏最左、「语音」挨着发送，chips 留在输入框下方。
 */
export function useAttachmentTools({
  attachments, onChange, onTranscribe, onNotice, disabled,
}: AttachmentToolsOptions): AttachmentTools {
  const [menuOpen, setMenuOpen] = useState(false)
  const [pcPickerOpen, setPcPickerOpen] = useState(false)
  const [recording, setRecording] = useState(false)
  const [transcribing, setTranscribing] = useState(false)
  const recorderRef = useRef<Recorder | null>(null)
  const fileRef = useRef<HTMLInputElement>(null)
  const cameraRef = useRef<HTMLInputElement>(null)

  const addFiles = async (files: FileList | null) => {
    if (!files?.length) return
    for (const file of Array.from(files)) {
      const placeholder: ChatAttachment = {
        type: /\.(png|jpe?g|webp|gif)$/i.test(file.name) ? 'image' : 'file',
        path: '', name: file.name, preview: previewUrl(file), uploading: true,
      }
      onChange((prev) => [...prev, placeholder])
      try {
        const saved = await uploadFile(file)
        onChange((prev) => prev.map((a) => a === placeholder ? { ...saved, preview: placeholder.preview } : a))
      } catch (error) {
        onChange((prev) => prev.filter((a) => a !== placeholder))
        onNotice?.(error instanceof Error ? error.message : '上传失败', 'error')
      }
    }
  }

  const toggleRecord = async () => {
    if (transcribing) return
    if (recording) {
      const recorder = recorderRef.current
      recorderRef.current = null
      setRecording(false)
      const blob = await recorder?.stop().catch(() => null)
      if (!blob) { onNotice?.('录音太短，请重试', 'info'); return }
      setTranscribing(true)
      try {
        const text = await speechToText(blob)
        if (text) onTranscribe(text)
        else onNotice?.('没有识别到内容', 'info')
      } catch (error) {
        onNotice?.(error instanceof Error ? error.message : '转写失败', 'error')
      } finally {
        setTranscribing(false)
      }
      return
    }
    try {
      recorderRef.current = await startRecording()
      setRecording(true)
    } catch (error) {
      onNotice?.(error instanceof Error ? error.message : '无法录音', 'error')
    }
  }

  const remove = (target: ChatAttachment) => onChange(attachments.filter((a) => a !== target))

  const chips: ReactNode = attachments.length > 0 && (
    <div className="attach-chips">
      {attachments.map((item, index) => (
        <span className="attach-chip" key={`${item.path || item.name}-${index}`}>
          {item.type === 'image' && item.preview
            ? <img src={item.preview} alt={item.name} className="attach-chip__thumb" />
            : <Icon name={item.type === 'directory' ? 'folder' : 'file'} size={15} />}
          <span className="attach-chip__name">{item.uploading ? '上传中…' : item.name}</span>
          {!item.uploading && (
            <button className="attach-chip__remove" onClick={() => remove(item)} aria-label="移除附件">
              <Icon name="x" size={12} />
            </button>
          )}
        </span>
      ))}
    </div>
  )

  const attachButton: ReactNode = (
    <button
      className="composer__tool composer__tool--attach"
      onClick={() => setMenuOpen(true)}
      disabled={disabled}
      aria-label="添加附件"
      title="添加附件"
    >
      <Icon name="plus" size={20} />
    </button>
  )

  const micButton: ReactNode = (
    <button
      className={`composer__tool composer__tool--mic ${recording ? 'composer__tool--recording' : ''} ${transcribing ? 'composer__tool--transcribing' : ''}`}
      onClick={() => void toggleRecord()}
      disabled={disabled || transcribing}
      aria-label={recording ? '停止录音并转写' : transcribing ? '转写中' : '语音输入'}
      title={recording ? '停止录音并转写' : transcribing ? '正在识别语音…' : '语音输入'}
    >
      <Icon name={transcribing ? 'loader' : 'mic'} size={19} />
    </button>
  )

  const overlays: ReactNode = (
    <>
      <input ref={fileRef} type="file" multiple hidden onChange={(e) => { void addFiles(e.target.files); e.target.value = '' }} />
      <input ref={cameraRef} type="file" accept="image/*" capture="environment" hidden onChange={(e) => { void addFiles(e.target.files); e.target.value = '' }} />

      <ActionSheet
        open={menuOpen}
        title="添加附件"
        items={[
          { key: 'file', label: '手机文件', icon: 'file' },
          { key: 'camera', label: '拍照 / 相册', icon: 'eye' },
          { key: 'pc', label: '电脑上的文件', icon: 'database' },
        ]}
        onClose={() => setMenuOpen(false)}
        onPick={(key) => {
          setMenuOpen(false)
          if (key === 'file') fileRef.current?.click()
          else if (key === 'camera') cameraRef.current?.click()
          else setPcPickerOpen(true)
        }}
      />
      <DirectoryPicker
        open={pcPickerOpen}
        includeFiles
        onClose={() => setPcPickerOpen(false)}
        onSelect={(path, type) => {
          const name = path.split(/[\\/]/).pop() || path
          onChange((prev) => [...prev, { type: type === 'file' ? 'file' : 'directory', path, name }])
        }}
      />
    </>
  )

  return { chips, attachButton, micButton, overlays }
}

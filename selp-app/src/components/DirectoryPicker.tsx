import { useEffect, useState } from 'react'
import { listDirectory, ApiError } from '../api'
import { Sheet } from './Sheet'
import { Icon } from '../icons'

interface DirectoryPickerProps {
  open: boolean
  initialPath?: string
  /** true 时同时列出文件，并可点文件直接选中。 */
  includeFiles?: boolean
  onClose: () => void
  onSelect: (path: string, type: 'directory' | 'file') => void
}

/** 电脑目录/文件浏览器：根视图给盘符/常用位置，进入后逐层浏览，选中当前目录或某个文件回填路径。 */
export function DirectoryPicker({ open, initialPath, includeFiles = false, onClose, onSelect }: DirectoryPickerProps) {
  const [path, setPath] = useState('')
  const [parent, setParent] = useState<string | null>(null)
  const [entries, setEntries] = useState<{ name: string; path: string; type?: 'directory' | 'file' }[]>([])
  const [drives, setDrives] = useState<string[]>([])
  const [quick, setQuick] = useState<{ name: string; path: string }[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')

  const load = async (target: string) => {
    setLoading(true)
    setError('')
    try {
      const result = await listDirectory(target, includeFiles)
      setPath(result.path)
      setParent(result.parent)
      setEntries(result.entries)
      setDrives(result.drives || [])
      setQuick(result.quick || [])
    } catch (reason) {
      setError(reason instanceof ApiError ? reason.message : reason instanceof Error ? reason.message : String(reason))
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    if (!open) return
    void load(initialPath || '')
  }, [open, initialPath, includeFiles])

  const currentLabel = path || '电脑'

  return (
    <Sheet
      open={open}
      title="选择电脑上的目录"
      description={<span className="dir-picker__current">{currentLabel}</span>}
      onClose={onClose}
      footer={(
        <>
          <button className="btn-ghost sheet__btn" onClick={onClose}>取消</button>
          <button
            className="btn-primary sheet__btn"
            disabled={loading || !path}
            onClick={() => { onSelect(path, 'directory'); onClose() }}
          >选择当前目录</button>
        </>
      )}
    >
      {error && <p className="form-error">{error}</p>}
      {loading ? (
        <p className="sheet__message">加载中…</p>
      ) : (
        <div className="dir-picker">
          {parent !== null && (
            <button className="dir-picker__item dir-picker__item--up" onClick={() => void load(parent)}>
              <Icon name="chevron-left" size={17} />
              <span className="dir-picker__name">… 上级目录</span>
            </button>
          )}
          {drives.length > 0 && (
            <>
              <p className="dir-picker__group">磁盘</p>
              {drives.map((drive) => (
                <button key={drive} className="dir-picker__item" onClick={() => void load(drive)}>
                  <Icon name="database" size={17} />
                  <span className="dir-picker__name">{drive}</span>
                  <Icon name="chevron-down" size={15} className="dir-picker__go" />
                </button>
              ))}
            </>
          )}
          {quick.length > 0 && (
            <>
              <p className="dir-picker__group">常用位置</p>
              {quick.map((item) => (
                <button key={item.path} className="dir-picker__item" onClick={() => void load(item.path)}>
                  <Icon name="folder" size={17} />
                  <span className="dir-picker__name">{item.name}</span>
                  <span className="dir-picker__path">{item.path}</span>
                </button>
              ))}
            </>
          )}
          {entries.length > 0 && (
            <>
              <p className="dir-picker__group">子目录</p>
              {entries.map((item) => {
                const isFile = item.type === 'file'
                return (
                  <button
                    key={item.path}
                    className="dir-picker__item"
                    onClick={() => isFile ? (onSelect(item.path, 'file'), onClose()) : void load(item.path)}
                  >
                    <Icon name={isFile ? 'file' : 'folder'} size={17} />
                    <span className="dir-picker__name">{item.name}</span>
                    {!isFile && <Icon name="chevron-down" size={15} className="dir-picker__go" />}
                  </button>
                )
              })}
            </>
          )}
          {!parent && drives.length === 0 && quick.length === 0 && entries.length === 0 && (
            <p className="sheet__message">这里没有子目录，可点「选择当前目录」使用当前路径。</p>
          )}
        </div>
      )}
    </Sheet>
  )
}

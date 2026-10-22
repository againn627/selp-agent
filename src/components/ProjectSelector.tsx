import { useEffect, useId, useRef, useState, type KeyboardEvent } from 'react'
import { Check, ChevronDown, Folder } from 'lucide-react'
import type { ProjectConfig } from '@/types'

export default function ProjectSelector({ projects, value, onChange }: {
  projects: ProjectConfig[]
  value: string
  onChange: (projectId: string) => void
}) {
  const [open, setOpen] = useState(false)
  const [activeIndex, setActiveIndex] = useState(0)
  const rootRef = useRef<HTMLDivElement>(null)
  const buttonRef = useRef<HTMLButtonElement>(null)
  const listRef = useRef<HTMLDivElement>(null)
  const listId = useId()
  const selected = projects.find((project) => project.hash_id === value)

  useEffect(() => {
    if (!open) return
    listRef.current?.focus({ preventScroll: true })
    const closeOutside = (event: PointerEvent) => {
      if (event.target instanceof Node && !rootRef.current?.contains(event.target)) setOpen(false)
    }
    document.addEventListener('pointerdown', closeOutside)
    return () => document.removeEventListener('pointerdown', closeOutside)
  }, [open])

  useEffect(() => {
    if (open) listRef.current?.children[activeIndex]?.scrollIntoView({ block: 'nearest' })
  }, [open, activeIndex])

  const show = () => {
    setActiveIndex(Math.max(0, projects.findIndex((project) => project.hash_id === value)))
    setOpen(true)
  }
  const close = () => {
    setOpen(false)
    buttonRef.current?.focus({ preventScroll: true })
  }
  const select = (index: number) => {
    const project = projects[index]
    if (project && project.hash_id !== value) onChange(project.hash_id)
    close()
  }
  const handleKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    const last = projects.length - 1
    if (event.key === 'Tab') { close(); return }
    if (!['ArrowDown', 'ArrowUp', 'Home', 'End', 'Enter', ' ', 'Escape'].includes(event.key)) return
    event.preventDefault()
    event.stopPropagation()
    if (event.key === 'Escape') close()
    else if (event.key === 'Enter' || event.key === ' ') select(activeIndex)
    else setActiveIndex((index) => event.key === 'Home' ? 0 : event.key === 'End' ? last
      : event.key === 'ArrowDown' ? Math.min(index + 1, last) : Math.max(index - 1, 0))
  }

  return (
    <div className="input-bar__project-select" ref={rootRef} onBlur={(event) => {
      if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setOpen(false)
    }}>
      <Folder className="input-bar__project-icon" size={14} strokeWidth={1.7} aria-hidden="true" />
      <button type="button" className="input-bar__project" ref={buttonRef} disabled={projects.length === 0}
        title={selected?.name} aria-label={`新会话项目：${selected?.name || '暂无可用项目'}`}
        aria-haspopup="listbox" aria-expanded={open} aria-controls={open ? listId : undefined}
        onClick={() => open ? close() : show()} onKeyDown={(event) => {
          if (event.key === 'ArrowDown' || event.key === 'ArrowUp') { event.preventDefault(); show() }
        }}>
        <span className="input-bar__project-size" aria-hidden="true">
          {projects.length ? projects.map((project) => <span key={project.hash_id}>{project.name}</span>)
            : <span>暂无可用项目</span>}
        </span>
        <span>{selected?.name || '暂无可用项目'}</span>
      </button>
      <ChevronDown className="input-bar__project-chevron" size={12} strokeWidth={1.7} aria-hidden="true" />
      {open && <div className="input-bar__project-menu" id={listId} ref={listRef} role="listbox" tabIndex={-1}
        aria-label="选择项目" aria-activedescendant={projects[activeIndex] ? `${listId}-${activeIndex}` : undefined}
        onKeyDown={handleKeyDown}>
        {projects.map((project, index) => (
          <div key={project.hash_id} id={`${listId}-${index}`} role="option" aria-selected={project.hash_id === value}
            className={`input-bar__project-option ${index === activeIndex ? 'input-bar__project-option--active' : ''}`}
            title={project.name} onMouseEnter={() => setActiveIndex(index)}
            onMouseDown={(event) => event.preventDefault()} onClick={() => select(index)}>
            <span>{project.name}</span>
            {project.hash_id === value && <Check size={13} aria-hidden="true" />}
          </div>
        ))}
      </div>}
    </div>
  )
}

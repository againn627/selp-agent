import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { CalendarDays, ChevronLeft, ChevronRight } from 'lucide-react'

// 原生 datetime-local 有两个改不掉的毛病：选完日期不收起、选中高亮用浏览器默认深蓝。
// 这里自己画一个：点完成即收起，选中态用系统主色的浅底。

const WEEKDAYS = ['一', '二', '三', '四', '五', '六', '日']
const PANEL_WIDTH = 264

function pad(value: number): string {
  return String(value).padStart(2, '0')
}

/** 解析 `YYYY-MM-DDTHH:mm`；空值或格式不对返回 null。 */
function parseValue(value: string): Date | null {
  if (!value) return null
  const [datePart, timePart = '00:00'] = value.split('T')
  const [year, month, day] = datePart.split('-').map(Number)
  const [hour, minute] = timePart.split(':').map(Number)
  if (!year || !month || !day) return null
  return new Date(year, month - 1, day, hour || 0, minute || 0)
}

function formatValue(date: Date): string {
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`
    + `T${pad(date.getHours())}:${pad(date.getMinutes())}`
}

function formatLabel(date: Date): string {
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`
    + ` ${pad(date.getHours())}:${pad(date.getMinutes())}`
}

type Props = {
  value: string
  placeholder: string
  onChange: (value: string) => void
}

export default function DateTimePicker({ value, placeholder, onChange }: Props) {
  const [open, setOpen] = useState(false)
  const [month, setMonth] = useState(() => {
    const base = parseValue(value) || new Date()
    return new Date(base.getFullYear(), base.getMonth(), 1)
  })
  const [hour, setHour] = useState(() => (parseValue(value) || new Date()).getHours())
  const [minute, setMinute] = useState(() => (parseValue(value) || new Date()).getMinutes())
  const [position, setPosition] = useState({ left: 0, top: 0 })
  const field = useRef<HTMLButtonElement>(null)
  const panel = useRef<HTMLDivElement>(null)
  const selected = parseValue(value)

  const openPanel = () => {
    const base = selected || new Date()
    setMonth(new Date(base.getFullYear(), base.getMonth(), 1))
    setHour(base.getHours())
    setMinute(base.getMinutes())
    setOpen(true)
  }

  useLayoutEffect(() => {
    if (!open || !field.current) return
    const anchor = field.current.getBoundingClientRect()
    const height = panel.current?.getBoundingClientRect().height || 320
    // 下方放不下就翻到输入框上面，左右不出视口。
    const top = anchor.bottom + height + 8 > window.innerHeight ? anchor.top - height - 6 : anchor.bottom + 6
    setPosition({
      left: Math.max(6, Math.min(anchor.left, window.innerWidth - PANEL_WIDTH - 6)),
      top: Math.max(6, top),
    })
  }, [open])

  useEffect(() => {
    if (!open) return
    const outside = (event: PointerEvent) => {
      const target = event.target as Node
      if (panel.current?.contains(target) || field.current?.contains(target)) return
      setOpen(false)
    }
    const close = () => setOpen(false)
    document.addEventListener('pointerdown', outside, true)
    document.addEventListener('scroll', close, true)
    window.addEventListener('resize', close)
    return () => {
      document.removeEventListener('pointerdown', outside, true)
      document.removeEventListener('scroll', close, true)
      window.removeEventListener('resize', close)
    }
  }, [open])

  const commit = (day: Date, hours: number, minutes: number) => {
    onChange(formatValue(new Date(day.getFullYear(), day.getMonth(), day.getDate(), hours, minutes)))
    setOpen(false)
  }

  // 已经选过日期时，单独改时分也算完成，直接提交收起。
  const changeHour = (next: number) => {
    setHour(next)
    if (selected) commit(selected, next, minute)
  }

  const changeMinute = (next: number) => {
    setMinute(next)
    if (selected) commit(selected, hour, next)
  }

  const year = month.getFullYear()
  const monthIndex = month.getMonth()
  const firstWeekday = (new Date(year, monthIndex, 1).getDay() + 6) % 7 // 周一为第一列
  const daysInMonth = new Date(year, monthIndex + 1, 0).getDate()
  const today = new Date()
  const cells: (number | null)[] = [
    ...Array.from({ length: firstWeekday }, () => null),
    ...Array.from({ length: daysInMonth }, (_, index) => index + 1),
  ]
  while (cells.length % 7 !== 0) cells.push(null)

  return <>
    <button
      type="button"
      ref={field}
      className={`dt-picker__field ${selected ? '' : 'is-empty'}`}
      onClick={() => (open ? setOpen(false) : openPanel())}
      title={placeholder}
      aria-label={placeholder}
      aria-expanded={open}
    >
      <span className="dt-picker__text">{selected ? formatLabel(selected) : placeholder}</span>
      <CalendarDays size={13} strokeWidth={1.8} aria-hidden="true" />
    </button>
    {open && createPortal(<div
      ref={panel}
      className="dt-picker__panel"
      style={{ left: position.left, top: position.top, width: PANEL_WIDTH }}
      role="dialog"
      aria-label={`选择${placeholder}`}
    >
      <div className="dt-picker__head">
        <button type="button" className="dt-picker__nav" onClick={() => setMonth(new Date(year, monthIndex - 1, 1))} aria-label="上个月">
          <ChevronLeft size={14} strokeWidth={1.9} aria-hidden="true" />
        </button>
        <span className="dt-picker__title">{year} 年 {monthIndex + 1} 月</span>
        <button type="button" className="dt-picker__nav" onClick={() => setMonth(new Date(year, monthIndex + 1, 1))} aria-label="下个月">
          <ChevronRight size={14} strokeWidth={1.9} aria-hidden="true" />
        </button>
      </div>
      <div className="dt-picker__weekdays">
        {WEEKDAYS.map((label) => <span key={label}>{label}</span>)}
      </div>
      <div className="dt-picker__grid">
        {cells.map((day, index) => {
          if (day === null) return <span key={`blank-${index}`} />
          const isSelected = !!selected && selected.getFullYear() === year
            && selected.getMonth() === monthIndex && selected.getDate() === day
          const isToday = today.getFullYear() === year && today.getMonth() === monthIndex && today.getDate() === day
          return <button
            key={day}
            type="button"
            className={`dt-picker__day ${isSelected ? 'dt-picker__day--selected' : ''} ${isToday ? 'dt-picker__day--today' : ''}`}
            onClick={() => commit(new Date(year, monthIndex, day), hour, minute)}
            aria-pressed={isSelected}
          >{day}</button>
        })}
      </div>
      <div className="dt-picker__time">
        <span className="dt-picker__time-label">时间</span>
        <select value={hour} onChange={(event) => changeHour(Number(event.target.value))} aria-label="小时">
          {Array.from({ length: 24 }, (_, value) => <option key={value} value={value}>{pad(value)}</option>)}
        </select>
        <span className="dt-picker__time-sep" aria-hidden="true">:</span>
        <select value={minute} onChange={(event) => changeMinute(Number(event.target.value))} aria-label="分钟">
          {Array.from({ length: 60 }, (_, value) => <option key={value} value={value}>{pad(value)}</option>)}
        </select>
      </div>
    </div>, document.body)}
  </>
}

import { useMemo } from 'react'
import './toolDetails.css'

/** Desktop and mobile share the same compact parameter/result card. */
export function ToolDetails({ args, result, resultChars, failed = false }: {
  args?: string
  result?: string
  resultChars?: number
  failed?: boolean
}) {
  const parameters = useMemo(() => {
    if (!args) return null
    try {
      const value = JSON.parse(args)
      return { preview: JSON.stringify(value), full: JSON.stringify(value, null, 2) }
    } catch {
      return { preview: args.replace(/\s+/g, ' '), full: args }
    }
  }, [args])

  const truncated = Boolean(resultChars && resultChars > (result?.length || 0))
  if (!parameters && !result && !truncated) return null
  return (
    <div className={`tool-details${failed ? ' tool-details--error' : ''}`}>
      {parameters && (
        <details className="tool-details__params">
          <summary>
            <span className="tool-details__label">参数</span>
            <code className="tool-details__preview">{parameters.preview}</code>
            <span className="tool-details__chevron" aria-hidden="true" />
          </summary>
          <pre>{parameters.full}</pre>
        </details>
      )}
      {(result || truncated) && (
        <details className="tool-details__result" open>
          <summary>
            <span className="tool-details__label">结果</span>
            <span className="tool-details__chevron" aria-hidden="true" />
          </summary>
          <pre>{result}</pre>
          {truncated && <span className="tool-details__truncated">已截断，共 {resultChars} 字符</span>}
        </details>
      )}
    </div>
  )
}

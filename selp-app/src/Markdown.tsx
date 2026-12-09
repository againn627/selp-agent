import { useMemo, useState } from 'react'
import { marked } from 'marked'
import { normalizeFileLinks, workspaceTarget } from '../../shared/fileTargets'
import { RemoteFileViewer } from './components/RemoteFileViewer'

/** 与桌面端 ChatBubble 保持同一套解析口径：GFM、不把单换行当 <br>。 */
marked.setOptions({ breaks: false, gfm: true, async: false })

function escapeHtml(value: string): string {
  return value.replace(/[&"<>]/g, char => ({ '&': '&amp;', '"': '&quot;', '<': '&lt;', '>': '&gt;' })[char]!)
}

/** No metadata, images or media are requested until the user clicks. */
export function MarkdownContent({ content, className = '', basePath }: { content: string; className?: string; basePath?: string }) {
  const [selected, setSelected] = useState<string | null>(null)
  const html = useMemo(() => {
    const renderer = new marked.Renderer()
    const defaultCodespan = renderer.codespan.bind(renderer)
    let renderingLink = false
    const fileLink = (path: string, label: string) => `<a href="#" class="markdown-file-link" data-desktop-path="${escapeHtml(path)}">${label}</a>`
    renderer.html = token => escapeHtml(token.text)
    renderer.link = token => {
      let href = token.href
      if (basePath && !/^[a-z][a-z\d+.-]*:/i.test(href) && !href.startsWith('#')) {
        try { href = new URL(href.replace(/\\/g, '/'), 'file:///' + encodeURI(basePath.replace(/\\/g, '/'))).href } catch { /* Keep original reference. */ }
      }
      const target = workspaceTarget(href)
      const previous = renderingLink
      renderingLink = true
      let label: string
      try { label = renderer.parser.parseInline(token.tokens) } finally { renderingLink = previous }
      if (target?.kind === 'file') return fileLink(target.target, label)
      if (!/^(https?:|mailto:|#)/i.test(token.href)) return label
      return `<a href="${escapeHtml(token.href)}" target="_blank" rel="noreferrer noopener">${label}</a>`
    }
    renderer.codespan = token => {
      const label = defaultCodespan(token)
      const target = workspaceTarget(token.text)
      return !renderingLink && target?.kind === 'file' ? fileLink(target.target, label) : label
    }
    renderer.image = token => {
      const target = workspaceTarget(token.href)
      const label = `图片：${escapeHtml(token.text || '点击查看')}`
      if (target?.kind === 'file') return fileLink(target.target, label)
      if (target?.kind === 'web') return `<a href="${escapeHtml(target.target)}" target="_blank" rel="noreferrer noopener">${label} · 点击查看</a>`
      return `<span>${label}（路径不可用）</span>`
    }
    return marked.parse(normalizeFileLinks(content), { async: false, renderer }) as string
  }, [content, basePath])
  return <>
    <div className={`markdown-body ${className}`.trim()} dangerouslySetInnerHTML={{ __html: html }}
      onClick={event => {
        if (!(event.target instanceof Element)) return
        const link = event.target.closest<HTMLAnchorElement>('a[data-desktop-path]')
        if (!link || !event.currentTarget.contains(link)) return
        event.preventDefault()
        setSelected(link.dataset.desktopPath || null)
      }} />
    {selected && <RemoteFileViewer key={selected} path={selected} onClose={() => setSelected(null)} />}
  </>
}

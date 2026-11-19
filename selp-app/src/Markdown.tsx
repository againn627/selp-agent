import { useMemo } from 'react'
import { marked } from 'marked'

/** 与桌面端 ChatBubble 保持同一套解析口径：GFM、不把单换行当 <br>。 */
marked.setOptions({ breaks: false, gfm: true, async: false })

const renderer = new marked.Renderer()
const defaultLink = renderer.link.bind(renderer)
// PWA 是整页应用：外链若在当前页面打开会把应用顶掉，统一走新窗口。
renderer.link = (token) => {
  const html = defaultLink(token)
  if (!html.startsWith('<a ')) return html
  return html.replace('<a ', '<a target="_blank" rel="noreferrer noopener" ')
}

/** Markdown 正文。手机端不需要本地图片预览、文件链接跳转这些桌面端能力。 */
export function MarkdownContent({ content, className = '' }: { content: string; className?: string }) {
  const html = useMemo(() => marked.parse(content, { async: false, renderer }) as string, [content])
  return <div className={`markdown-body ${className}`.trim()} dangerouslySetInnerHTML={{ __html: html }} />
}

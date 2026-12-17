import { create } from 'zustand'
import { persist } from 'zustand/middleware'
import type { PathAttachment } from '@/utils/messageAttachments'

/** 混排草稿：text 为可编辑纯文本，quotes 为内联引用块数据，order 为节点顺序标记。 */
export type DraftQuote = {
  id: string
  selected_text: string
  session_id: string | null
  message_id: string | null
  target_path: string | null
  anchor_start: number
  anchor_end: number
  created_at?: number
}
type Draft = {
  text: string
  attachments: PathAttachment[]
  /** HTML 快照，保留引用块与普通文字的混排顺序；无引用时省略。 */
  html?: string
  quotes?: DraftQuote[]
}
interface State {
  drafts: Record<string, Draft>
  save: (key: string, draft: Draft) => void
  clear: (key: string) => void
}
export const useComposerDraftStore = create<State>()(persist((set) => ({
  drafts: {},
  save: (key, draft) => { if (key) set(state => ({ drafts: { ...state.drafts, [key]: {
    text: draft.text,
    attachments: draft.attachments.map(({ preview: _preview, ...item }) => item),
    ...(draft.html !== undefined ? { html: draft.html } : {}),
    ...(draft.quotes !== undefined ? { quotes: draft.quotes } : {}),
  } } })) },
  clear: key => set(state => { const drafts = { ...state.drafts }; delete drafts[key]; return { drafts } }),
}), { name: 'selp-composer-drafts-v1' }))

import { create } from 'zustand'
import { persist } from 'zustand/middleware'
import type { PathAttachment } from '@/utils/messageAttachments'
import type { MessageQuote, QuoteSource } from '@/types'
import type { SelectionCapture } from '@/utils/annotationDom'

// 选区只暂存到输入框挂载，插入后的内容由草稿统一保存。
export const useQuoteStore = create<{
  pendingInsert: QuoteSource | null
  quoteSelection: (capture: SelectionCapture) => void
  consumeInsert: () => void
}>(set => ({
  pendingInsert: null,
  quoteSelection: ({ text, ...source }) => set({
    pendingInsert: { ...source, selected_text: text, id: crypto.randomUUID() },
  }),
  consumeInsert: () => set({ pendingInsert: null }),
}))

type Draft = {
  text: string
  attachments: PathAttachment[]
  quotes?: MessageQuote[]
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
    ...(draft.quotes !== undefined ? { quotes: draft.quotes } : {}),
  } } })) },
  clear: key => set(state => { const drafts = { ...state.drafts }; delete drafts[key]; return { drafts } }),
}), { name: 'selp-composer-drafts-v1' }))

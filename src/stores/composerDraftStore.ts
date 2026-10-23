import { create } from 'zustand'
import { persist } from 'zustand/middleware'
import type { PathAttachment } from '@/utils/messageAttachments'

type Draft = { text: string; attachments: PathAttachment[] }
interface State {
  drafts: Record<string, Draft>
  save: (key: string, draft: Draft) => void
  clear: (key: string) => void
}
export const useComposerDraftStore = create<State>()(persist((set) => ({
  drafts: {},
  save: (key, draft) => { if (key) set(state => ({ drafts: { ...state.drafts, [key]: {
    text: draft.text, attachments: draft.attachments.map(({ preview: _preview, ...item }) => item),
  } } })) },
  clear: key => set(state => { const drafts = { ...state.drafts }; delete drafts[key]; return { drafts } }),
}), { name: 'selp-composer-drafts-v1' }))

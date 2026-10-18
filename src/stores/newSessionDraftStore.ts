import { create } from 'zustand'
import type { PathAttachment } from '@/utils/messageAttachments'

interface NewSessionDraftState {
  active: boolean
  projectId: string
  text: string
  attachments: PathAttachment[]
  open: (projectId: string) => void
  close: () => void
  setProject: (projectId: string) => void
  setText: (text: string) => void
  setAttachments: (attachments: PathAttachment[]) => void
  finish: () => void
}

export const useNewSessionDraftStore = create<NewSessionDraftState>((set) => ({
  active: false,
  projectId: '',
  text: '',
  attachments: [],
  open: (projectId) => set((state) => ({
    active: true,
    projectId: state.text || state.attachments.length ? state.projectId || projectId : projectId,
  })),
  close: () => set({ active: false }),
  setProject: (projectId) => set({ projectId }),
  setText: (text) => set({ text }),
  setAttachments: (attachments) => set({ attachments }),
  finish: () => set({ active: false, projectId: '', text: '', attachments: [] }),
}))

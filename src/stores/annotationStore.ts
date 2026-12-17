import { create } from 'zustand'
import * as api from '@/services/api'
import type { Annotation } from '@/types'
import type { SelectionCapture } from '@/utils/annotationDom'
import { useUIStore } from './uiStore'
import type { DraftQuote } from './composerDraftStore'

type AnnotationInput = {
  session_id: string | null
  message_id: string | null
  target_path: string | null
  anchor_start: number
  anchor_end: number
  selected_text: string
  note_text: string
}

export type AnnotationDialogTarget =
  | { mode: 'create'; capture: SelectionCapture }
  | { mode: 'edit'; annotation: Annotation }
  | null

interface AnnotationState {
  annotations: Annotation[]
  /** 每次增删改自增，供渲染容器重绘高亮。 */
  version: number
  loadedSession: string | null
  loadedFiles: string[]
  dialog: AnnotationDialogTarget
  /** 已经随消息发送过的备注，避免每轮重复进上下文；重新编辑会移出。 */
  sentIds: string[]
  /** 用户手动从本次输入移除的备注，后续新增/编辑后重置。 */
  excludedIds: string[]
  /** 正文角标点击时，需在输入框高亮的引用卡 id。 */
  focusId: string | null
  /** 新引用待插入富文本输入框；InputBar 消费后置空。 */
  pendingInsert: DraftQuote | null
  consumeInsert: () => void
  markSent: (ids: string[]) => void
  exclude: (id: string) => void
  clearExcluded: () => void
  highlight: (id: string) => void
  quoteSelection: (capture: SelectionCapture) => Promise<Annotation | null>
  openCreate: (capture: SelectionCapture) => void
  openEdit: (annotation: Annotation) => void
  closeDialog: () => void
  loadSession: (sessionId: string) => Promise<void>
  loadFile: (targetPath: string) => Promise<void>
  add: (input: AnnotationInput) => Promise<Annotation | null>
  updateNote: (id: string, noteText: string) => Promise<void>
  remove: (id: string) => Promise<void>
  clearSession: () => void
}

function merge(current: Annotation[], incoming: Annotation[]): Annotation[] {
  const byId = new Map(current.map((item) => [item.id, item]))
  for (const item of incoming) byId.set(item.id, item)
  return Array.from(byId.values())
}

export const useAnnotationStore = create<AnnotationState>((set, get) => ({
  annotations: [],
  version: 0,
  loadedSession: null,
  loadedFiles: [],
  dialog: null,
  sentIds: [],
  excludedIds: [],
  focusId: null,
  pendingInsert: null,
  consumeInsert: () => set({ pendingInsert: null }),
  markSent: (ids) => set((state) => ({
    sentIds: Array.from(new Set([...state.sentIds, ...ids])),
    excludedIds: [],
  })),
  exclude: (id) => set((state) => ({ excludedIds: Array.from(new Set([...state.excludedIds, id])) })),
  clearExcluded: () => set({ excludedIds: [] }),
  highlight: (id) => {
    set({ focusId: id })
    window.setTimeout(() => {
      if (get().focusId === id) set({ focusId: null })
    }, 1800)
  },
  /** 引用即备注：建备注并投放待插入信号，由富文本输入框消费。 */
  quoteSelection: async (capture) => {
    const created = await get().add({
      session_id: capture.session_id,
      message_id: capture.message_id,
      target_path: capture.target_path,
      anchor_start: capture.anchor_start,
      anchor_end: capture.anchor_end,
      selected_text: capture.text,
      note_text: '',
    })
    if (created) set({
      pendingInsert: {
        id: created.id, selected_text: created.selected_text,
        session_id: created.session_id, message_id: created.message_id, target_path: created.target_path,
        anchor_start: created.anchor_start, anchor_end: created.anchor_end, created_at: created.created_at,
      },
    })
    return created
  },
  openCreate: (capture) => set({ dialog: { mode: 'create', capture } }),
  openEdit: (annotation) => set({ dialog: { mode: 'edit', annotation } }),
  closeDialog: () => set({ dialog: null }),

  loadSession: async (sessionId) => {
    try {
      const { annotations } = await api.listAnnotations(sessionId)
      // 兼容旧数据：先前版本保存的备注 session_id 为空，按当前会话消息关联补进来，
      // 否则输入框汇总与角标都看不到它们。备注总量很小，这里一并加载。
      const { annotations: orphan } = await api.listAnnotations(undefined)
      const legacy = orphan.filter((a) => !a.session_id)
      const all = merge(annotations, legacy)
      set((state) => ({
        annotations: merge(
          state.annotations.filter((a) => a.session_id !== sessionId && !a.session_id),
          all,
        ),
        loadedSession: sessionId,
        version: state.version + 1,
      }))
    } catch {
      // 备注是辅助功能，加载失败不影响主界面。
    }
  },

  loadFile: async (targetPath) => {
    if (get().loadedFiles.includes(targetPath)) return
    try {
      const { annotations } = await api.listAnnotations(undefined, targetPath)
      set((state) => ({
        annotations: merge(state.annotations, annotations),
        loadedFiles: [...state.loadedFiles, targetPath],
        version: state.version + 1,
      }))
    } catch {
      // 同上。
    }
  },

  add: async (input) => {
    try {
      const created = await api.addAnnotation(input)
      set((state) => ({
        annotations: merge(state.annotations, [created]),
        version: state.version + 1,
      }))
      return created
    } catch (error) {
      useUIStore.getState().showNotice(error instanceof Error ? error.message : '添加备注失败', 'error')
      return null
    }
  },

  updateNote: async (id, noteText) => {
    try {
      const updated = await api.updateAnnotationNote(id, noteText)
      set((state) => ({
        annotations: merge(state.annotations, [updated]),
        // 重新编辑后视为待发送，允许再次带上。
        sentIds: state.sentIds.filter((value) => value !== id),
        excludedIds: state.excludedIds.filter((value) => value !== id),
        version: state.version + 1,
      }))
    } catch (error) {
      useUIStore.getState().showNotice(error instanceof Error ? error.message : '保存备注失败', 'error')
    }
  },

  remove: async (id) => {
    try {
      await api.deleteAnnotation(id)
      set((state) => ({
        annotations: state.annotations.filter((item) => item.id !== id),
        version: state.version + 1,
      }))
    } catch (error) {
      useUIStore.getState().showNotice(error instanceof Error ? error.message : '删除备注失败', 'error')
    }
  },

  clearSession: () => set((state) => ({
    annotations: [],
    loadedSession: null,
    loadedFiles: [],
    sentIds: [],
    excludedIds: [],
    version: state.version + 1,
  })),
}))

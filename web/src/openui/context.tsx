import { createContext, useContext } from 'react'
import type { Citation, GraphData } from '../api/types'
import type { ChartFilter } from '../lib/chart'

export interface AnswerActions {
  citations: Citation[]
  onCitation: (id: string) => void
  onAsk: (question: string) => void
  filter?: ChartFilter | null
  onFilterChange?: (filter: ChartFilter | null) => void
  graph?: GraphData | null
  onOpenGraph?: () => void
}

const AnswerActionsContext = createContext<AnswerActions | null>(null)

export const AnswerActionsProvider = AnswerActionsContext.Provider

export function useAnswerActions(): AnswerActions {
  const ctx = useContext(AnswerActionsContext)
  if (!ctx) throw new Error('OpenUI 答案组件必须在 AnswerActionsProvider 内渲染')
  return ctx
}

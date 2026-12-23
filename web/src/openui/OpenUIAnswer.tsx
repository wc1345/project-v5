import { useEffect, useRef, useState } from 'react'
import { Renderer } from '@openuidev/react-lang'
import type { OpenUIError } from '@openuidev/react-lang'
import type { AgentResult } from '../api/types'
import type { ChartFilter } from '../lib/chart'
import { AnswerView } from '../components/AnswerView'
import { AnswerActionsProvider } from './context'
import { v5Library } from './library'

interface Props {
  result: AgentResult
  ui: string
  streaming: boolean
  onCitation: (id: string) => void
  onAsk: (question: string) => void
  onOpenWorkbench?: () => void
  onOpenGraph?: () => void
  onRegenerate?: () => void
  filter?: ChartFilter | null
  onFilterChange?: (filter: ChartFilter | null) => void
}

export function OpenUIAnswer({
  result,
  ui,
  streaming,
  onCitation,
  onAsk,
  onOpenWorkbench,
  onOpenGraph,
  onRegenerate,
  filter = null,
  onFilterChange,
}: Props) {
  const [failed, setFailed] = useState(false)
  const errorsRef = useRef<OpenUIError[]>([])

  useEffect(() => {
    if (streaming) return
    const hasError = errorsRef.current.some((error) => error.severity !== 'warning')
    if (hasError) setFailed(true)
  }, [streaming])

  if (failed || (!ui && !streaming)) {
    return (
      <AnswerView
        result={result}
        onCitation={onCitation}
        onAsk={onAsk}
        onOpenWorkbench={onOpenWorkbench}
        onRegenerate={onRegenerate}
        filter={filter}
        onFilterChange={onFilterChange}
      />
    )
  }

  const waitingForFirstBlock = streaming && (!ui || !ui.includes('\n'))
  const actions = {
    citations: result.citations,
    onCitation,
    onAsk,
    filter,
    onFilterChange,
    graph: result.graph ?? null,
    onOpenGraph,
  }

  return (
    <AnswerView
      result={result}
      onCitation={onCitation}
      onAsk={onAsk}
      onOpenWorkbench={onOpenWorkbench}
      onRegenerate={onRegenerate}
      filter={filter}
      onFilterChange={onFilterChange}
    >
      <AnswerActionsProvider value={actions}>
        {waitingForFirstBlock ? (
          <div className="openui-streaming-placeholder">
            <div className="openui-streaming-line">
              <span className="thinking-dot" />
              <span>正在生成界面…</span>
            </div>
            <div className="skeleton skeleton-line" />
            <div className="skeleton skeleton-line short" />
          </div>
        ) : (
          <Renderer
            response={ui}
            library={v5Library}
            isStreaming={streaming}
            onError={(errors) => {
              errorsRef.current = errors
              if (!streaming && errors.some((error) => error.severity !== 'warning')) {
                setFailed(true)
              }
            }}
          />
        )}
      </AnswerActionsProvider>
    </AnswerView>
  )
}

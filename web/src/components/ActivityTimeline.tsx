import { useEffect, useState } from 'react'
import { Brain, Check, Loader2, Square, X } from 'lucide-react'
import type { ActivityStep } from '../api/types'

interface Props {
  steps: ActivityStep[]
  live?: boolean
  startedAt?: number
  compact?: boolean
}

function formatMs(value: number): string {
  if (!Number.isFinite(value)) return ''
  if (value < 1000) return `${Math.max(0, Math.round(value))}ms`
  return `${(value / 1000).toFixed(value < 10000 ? 1 : 0)}s`
}

function formatElapsed(value: number): string {
  return `${Math.max(0, value / 1000).toFixed(0)}s`
}

export function ActivityTimeline({ steps, live = false, startedAt, compact = false }: Props) {
  const [now, setNow] = useState(() => Date.now())

  useEffect(() => {
    if (!live || !startedAt) return
    setNow(Date.now())
    const timer = window.setInterval(() => setNow(Date.now()), 500)
    return () => window.clearInterval(timer)
  }, [live, startedAt])

  const active = [...steps].reverse().find((step) => step.status === 'running') || steps[steps.length - 1]
  const elapsed = live && startedAt ? Math.max(0, now - startedAt) : 0

  if (!steps.length && !live) return null

  return (
    <div
      className={`activity-timeline ${live ? 'is-live' : 'is-compact'} ${compact ? 'is-compact' : ''}`}
      role="status"
      aria-live="polite"
    >
      {live && (
        <div className="activity-live-head">
          <span className="thinking-dot" />
          <strong>{active?.label || '正在处理'}</strong>
          {startedAt ? <small className="activity-elapsed">已用 {formatElapsed(elapsed)}</small> : null}
          {elapsed >= 20000 ? (
            <small className="activity-slow-hint">耗时较长，可随时停止</small>
          ) : null}
        </div>
      )}
      {steps.length > 0 && (
        <ol className="activity-list">
          {steps.map((step) => (
            <li key={step.stepId} className={`activity-step is-${step.status} kind-${step.kind}`}>
              <span className="activity-marker" aria-hidden="true">
                {step.status === 'running' ? (
                  <Loader2 size={13} className="activity-spin" />
                ) : step.status === 'cancelled' ? (
                  <Square size={9} fill="currentColor" />
                ) : step.status === 'error' ? (
                  <X size={13} />
                ) : (
                  <Check size={13} />
                )}
              </span>
              <div className="activity-content">
                <div className="activity-title">
                  <span>{step.label}</span>
                  {step.status !== 'running' && step.elapsedMs != null && (
                    <small>{formatMs(step.elapsedMs)}</small>
                  )}
                </div>
                {step.tool && <div className="activity-tool">{step.tool}</div>}
                {step.kind !== 'answer' && step.detail ? (
                  <div className="activity-detail">{step.detail}</div>
                ) : null}
                {step.reasoning && (
                  <details className="activity-reasoning" open={live && step.status === 'running'}>
                    <summary>
                      <Brain size={12} aria-hidden="true" />
                      模型思考（开发视图）
                    </summary>
                    <pre>{step.reasoning}</pre>
                  </details>
                )}
              </div>
            </li>
          ))}
        </ol>
      )}
    </div>
  )
}

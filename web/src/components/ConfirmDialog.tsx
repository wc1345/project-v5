import { useEffect, useId, useRef } from 'react'
import { createPortal } from 'react-dom'
import { Trash2 } from 'lucide-react'

export interface ConfirmDialogPreview {
  label: string
  content: string
  meta?: string
}

interface Props {
  open: boolean
  title: string
  description: string
  confirmLabel?: string
  cancelLabel?: string
  preview?: ConfirmDialogPreview
  onCancel: () => void
  onConfirm: () => void
}

export function ConfirmDialog({
  open,
  title,
  description,
  confirmLabel = '确认删除',
  cancelLabel = '取消',
  preview,
  onCancel,
  onConfirm,
}: Props) {
  const titleId = useId()
  const descriptionId = useId()
  const dialogRef = useRef<HTMLDivElement>(null)
  const cancelRef = useRef<HTMLButtonElement>(null)
  const restoreFocusRef = useRef<HTMLElement | null>(null)
  const handlersRef = useRef({ onCancel, onConfirm })
  handlersRef.current = { onCancel, onConfirm }

  useEffect(() => {
    if (!open) return
    restoreFocusRef.current =
      document.activeElement instanceof HTMLElement ? document.activeElement : null
    const frame = window.requestAnimationFrame(() => cancelRef.current?.focus())

    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault()
        handlersRef.current.onCancel()
        return
      }
      if (event.key !== 'Tab') return
      const focusables = dialogRef.current?.querySelectorAll<HTMLElement>(
        'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
      )
      if (!focusables?.length) return
      const first = focusables[0]
      const last = focusables[focusables.length - 1]
      const active = document.activeElement
      if (event.shiftKey) {
        if (active === first || !dialogRef.current?.contains(active)) {
          event.preventDefault()
          last.focus()
        }
      } else if (active === last || !dialogRef.current?.contains(active)) {
        event.preventDefault()
        first.focus()
      }
    }

    document.addEventListener('keydown', onKeyDown)
    return () => {
      window.cancelAnimationFrame(frame)
      document.removeEventListener('keydown', onKeyDown)
      const target = restoreFocusRef.current
      if (target && document.contains(target)) target.focus({ preventScroll: true })
    }
  }, [open])

  if (!open) return null

  return createPortal(
    <div
      className="confirm-overlay"
      role="presentation"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) handlersRef.current.onCancel()
      }}
    >
      <div
        ref={dialogRef}
        className="confirm-dialog"
        role="alertdialog"
        aria-modal="true"
        aria-labelledby={titleId}
        aria-describedby={descriptionId}
      >
        <div className="confirm-head">
          <span className="confirm-icon" aria-hidden="true">
            <Trash2 size={18} />
          </span>
          <div className="confirm-copy">
            <h2 id={titleId}>{title}</h2>
            <p id={descriptionId}>{description}</p>
          </div>
        </div>

        {preview && (
          <div className="confirm-preview">
            <span className="confirm-preview-label">{preview.label}</span>
            <p className="confirm-preview-content">{preview.content}</p>
            {preview.meta && <span className="confirm-preview-meta">{preview.meta}</span>}
          </div>
        )}

        <div className="confirm-actions">
          <button
            ref={cancelRef}
            type="button"
            className="confirm-button ghost"
            onClick={() => handlersRef.current.onCancel()}
          >
            {cancelLabel}
          </button>
          <button
            type="button"
            className="confirm-button danger"
            onClick={() => handlersRef.current.onConfirm()}
          >
            <Trash2 size={14} aria-hidden="true" />
            {confirmLabel}
          </button>
        </div>
      </div>
    </div>,
    document.body,
  )
}

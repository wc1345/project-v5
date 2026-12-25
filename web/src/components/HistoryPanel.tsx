import { MessagesSquare, Plus, Trash2, X } from 'lucide-react'
import type { StoredSession } from '../lib/sessions'

interface Props {
  sessions: StoredSession[]
  activeSessionId: string
  busy: boolean
  onSelect: (id: string) => void
  onNew: () => void
  onDelete: (id: string) => void
  onClear: () => void
  onClose?: () => void
  variant?: 'popover' | 'modal'
}

const timeFormat = new Intl.DateTimeFormat('zh-CN', {
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  hour12: false,
})

export function HistoryPanel({
  sessions,
  activeSessionId,
  busy,
  onSelect,
  onNew,
  onDelete,
  onClear,
  onClose,
  variant = 'popover',
}: Props) {
  const ordered = [...sessions]
    .filter((session) => session.messages.length > 0)
    .sort((a, b) => b.updatedAt - a.updatedAt)

  return (
    <div className={`history-panel history-panel-${variant}`}>
      <header className="history-panel-head">
        <div>
          <span className="eyebrow">HISTORY</span>
          <strong>历史对话</strong>
        </div>
        <div className="history-panel-actions">
          <button type="button" className="history-new-btn" onClick={onNew} disabled={busy}>
            <Plus size={14} aria-hidden="true" />
            新对话
          </button>
          {onClose && (
            <button type="button" className="icon-button" onClick={onClose} aria-label="关闭历史对话">
              <X size={16} />
            </button>
          )}
        </div>
      </header>

      {ordered.length ? (
        <ul className="history-list">
          {ordered.map((session) => {
            const active = session.id === activeSessionId
            return (
              <li className={`history-item ${active ? 'active' : ''}`} key={session.id}>
                <button
                  type="button"
                  className="history-open"
                  aria-current={active ? 'true' : undefined}
                  disabled={busy}
                  onClick={() => {
                    onSelect(session.id)
                    onClose?.()
                  }}
                >
                  <span className="history-title">{session.title}</span>
                  <time className="history-time" dateTime={new Date(session.updatedAt).toISOString()}>
                    {timeFormat.format(session.updatedAt)}
                  </time>
                </button>
                <button
                  type="button"
                  className="history-delete"
                  aria-label={`删除对话：${session.title}`}
                  disabled={busy}
                  onClick={() => onDelete(session.id)}
                >
                  <Trash2 size={14} aria-hidden="true" />
                </button>
              </li>
            )
          })}
        </ul>
      ) : (
        <div className="history-empty">
          <MessagesSquare size={20} aria-hidden="true" />
          <span>还没有历史对话</span>
        </div>
      )}

      <footer className="history-panel-foot">
        <span>共 {ordered.length} 条记录</span>
        <button type="button" className="history-clear" onClick={onClear} disabled={busy || !ordered.length}>
          <Trash2 size={13} aria-hidden="true" />
          清空历史
        </button>
      </footer>
    </div>
  )
}

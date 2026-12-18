import { MessagesSquare, Plus, Trash2, X } from 'lucide-react'
import type { StoredSession } from '../lib/sessions'

interface Props {
  sessions: StoredSession[]
  activeSessionId: string
  busy: boolean
  width: number
  minWidth: number
  maxWidth: number
  onSelect: (id: string) => void
  onNew: () => void
  onDelete: (id: string) => void
  onClear: () => void
  onClose: () => void
  onResizeStart: (event: React.PointerEvent<HTMLDivElement>) => void
  onResizeKeyDown: (event: React.KeyboardEvent<HTMLDivElement>) => void
  onResizeDoubleClick: () => void
}

const timeFormat = new Intl.DateTimeFormat('zh-CN', {
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  hour12: false,
})

export function SessionSidebar({
  sessions,
  activeSessionId,
  busy,
  width,
  minWidth,
  maxWidth,
  onSelect,
  onNew,
  onDelete,
  onClear,
  onClose,
  onResizeStart,
  onResizeKeyDown,
  onResizeDoubleClick,
}: Props) {
  const ordered = [...sessions]
    .filter((session) => session.messages.length > 0)
    .sort((a, b) => b.updatedAt - a.updatedAt)

  return (
    <nav
      className="session-sidebar"
      id="session-sidebar"
      aria-label="对话历史"
      style={{ ['--sidebar-width' as string]: `${Math.round(width)}px` }}
    >
      <header className="session-head">
        <div>
          <span className="eyebrow">HISTORY</span>
          <strong>对话历史</strong>
        </div>
        <button type="button" className="icon-button" onClick={onClose} aria-label="关闭对话历史">
          <X size={16} />
        </button>
      </header>

      <button
        type="button"
        className="new-session-button"
        onClick={onNew}
        disabled={busy}
      >
        <Plus size={15} aria-hidden="true" />
        新对话
      </button>

      {ordered.length ? (
        <ul className="session-list">
          {ordered.map((session) => {
            const active = session.id === activeSessionId
            return (
              <li
                className={`session-item ${active ? 'active' : ''}`}
                key={session.id}
              >
                <button
                  type="button"
                  className="session-open"
                  aria-current={active ? 'true' : undefined}
                  disabled={busy}
                  onClick={() => onSelect(session.id)}
                >
                  <span className="session-title">{session.title}</span>
                  <time
                    className="session-time"
                    dateTime={new Date(session.updatedAt).toISOString()}
                  >
                    {timeFormat.format(session.updatedAt)}
                  </time>
                </button>
                <button
                  type="button"
                  className="session-delete"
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
        <div className="session-empty">
          <MessagesSquare size={22} aria-hidden="true" />
          <span>还没有历史对话</span>
        </div>
      )}

      <footer className="session-foot">
        <button
          type="button"
          className="clear-history"
          onClick={onClear}
          disabled={busy || !ordered.length}
        >
          <Trash2 size={13} aria-hidden="true" />
          清空历史
        </button>
      </footer>

      <div
        className="sidebar-resize-handle"
        role="separator"
        aria-label="调整对话历史宽度"
        aria-orientation="vertical"
        aria-valuemin={minWidth}
        aria-valuemax={Math.round(maxWidth)}
        aria-valuenow={Math.round(width)}
        tabIndex={0}
        onPointerDown={onResizeStart}
        onKeyDown={onResizeKeyDown}
        onDoubleClick={onResizeDoubleClick}
      >
        <span />
      </div>
    </nav>
  )
}

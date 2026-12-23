import { useEffect, useRef } from 'react'
import { ArrowUp, LoaderCircle, Square } from 'lucide-react'

interface Props {
  id?: string
  value: string
  onChange: (value: string) => void
  onSend: () => void
  onStop?: () => void
  stopping?: boolean
  busy?: boolean
  placeholder?: string
  variant?: 'idle' | 'chat'
}

export function Composer({
  id,
  value,
  onChange,
  onSend,
  onStop,
  stopping = false,
  busy = false,
  placeholder = '问一个关于公司数据的问题…',
  variant = 'chat',
}: Props) {
  const ref = useRef<HTMLTextAreaElement>(null)

  useEffect(() => {
    const el = ref.current
    if (!el) return
    el.style.height = '0px'
    el.style.height = `${Math.min(168, Math.max(48, el.scrollHeight))}px`
  }, [value])

  const submit = () => {
    if (busy || !value.trim()) return
    onSend()
  }

  return (
    <div className={`composer composer-${variant}`}>
      <textarea
        id={id}
        ref={ref}
        rows={1}
        value={value}
        placeholder={placeholder}
        onChange={(event) => onChange(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
            event.preventDefault()
            submit()
          }
        }}
        aria-label="问题输入"
      />
      <div className="composer-actions">
        <span className="composer-hint">
          {busy ? '生成中 · 按 Esc 停止' : 'Enter 发送 · Shift+Enter 换行'}
        </span>
        {busy && onStop ? (
          <button
            type="button"
            className="send-button stop-button"
            onClick={onStop}
            disabled={stopping}
            aria-label={stopping ? '正在停止' : '停止生成'}
            title={stopping ? '正在停止…' : '停止生成 (Esc)'}
          >
            {stopping ? <LoaderCircle size={17} className="spin" /> : <Square size={13} fill="currentColor" />}
          </button>
        ) : (
          <button
            type="button"
            className="send-button"
            onClick={submit}
            disabled={busy || !value.trim()}
            aria-label={busy ? '正在查询' : '发送'}
          >
            {busy ? <LoaderCircle size={17} className="spin" /> : <ArrowUp size={18} />}
          </button>
        )}
      </div>
    </div>
  )
}

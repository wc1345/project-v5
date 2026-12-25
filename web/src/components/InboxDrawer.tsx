import { useEffect, useRef, useState } from 'react'
import { Bell, Check, CheckCheck, ClipboardList, X } from 'lucide-react'
import { useDemoApprovals } from '../lib/demoApprovals'
import { findDemoAccount } from '../lib/demoAccounts'
import { useDialogA11y } from '../lib/useDialogA11y'

interface Props {
  open: boolean
  uid: string
  onClose: () => void
  onOpenApproval: (requestId: string) => void
}

function formatTime(iso: string): string {
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  const p = (n: number) => String(n).padStart(2, '0')
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

export function InboxDrawer({ open, uid, onClose, onOpenApproval }: Props) {
  const { inbox, unread, markInbox } = useDemoApprovals(uid)
  const [tab, setTab] = useState<'all' | 'approval' | 'notice'>('all')
  const [error, setError] = useState('')
  const drawerRef = useRef<HTMLElement>(null)
  useDialogA11y(open, drawerRef, onClose)

  useEffect(() => {
    if (!open) setError('')
  }, [open])

  if (!open) return null
  const items = inbox.filter((item) => (tab === 'all' ? true : item.kind === tab))
  const approvalCount = inbox.filter((item) => item.kind === 'approval' && item.status !== 'done').length

  return (
    <div className="drawer-layer" role="presentation">
      <button type="button" className="drawer-backdrop" aria-label="关闭待办" onClick={onClose} />
      <aside className="side-drawer" ref={drawerRef} tabIndex={-1} role="dialog" aria-modal="true" aria-label="待办与通知">
        <header className="drawer-head">
          <div>
            <span className="eyebrow">
              INBOX <span className={`demo-pill ${findDemoAccount(uid).domain === 'real' ? 'domain-real' : ''}`}>
                {findDemoAccount(uid).domain === 'real' ? '真实企业' : '模拟问答'}
              </span>
            </span>
            <strong>待办与通知</strong>
            <small>{unread} 条未读 · {approvalCount} 条待审批</small>
          </div>
          <button type="button" className="icon-button" onClick={onClose} aria-label="关闭待办与通知">
            <X size={17} />
          </button>
        </header>

        <div className="drawer-tabs" role="tablist" aria-label="筛选待办与通知">
          {([
            ['all', '全部'],
            ['approval', '待审批'],
            ['notice', '通知'],
          ] as const).map(([key, label]) => (
            <button
              type="button"
              role="tab"
              aria-selected={tab === key}
              key={key}
              className={`drawer-tab ${tab === key ? 'active' : ''}`}
              onClick={() => setTab(key)}
            >
              {label}
            </button>
          ))}
        </div>

        <div className="drawer-body">
          {error && <div className="drawer-error">{error}</div>}
          {!items.length ? (
            <div className="drawer-empty">
              {tab === 'notice' ? <Bell size={22} aria-hidden="true" /> : <ClipboardList size={22} aria-hidden="true" />}
              <strong>暂无内容</strong>
              <span>新的审批待办与结果通知会出现在这里。</span>
            </div>
          ) : (
            <ul className="inbox-list">
              {items.map((item) => (
                <li key={item.id} className={`inbox-item status-${item.status}`}>
                  <div className="inbox-item-top">
                    <span className={`inbox-kind kind-${item.kind}`}>
                      {item.kind === 'approval' ? '待审批' : '通知'}
                    </span>
                    <time>{formatTime(item.createdAt)}</time>
                    {item.status === 'new' && <span className="inbox-dot" aria-label="未读" />}
                  </div>
                  <strong className="inbox-title">{item.title}</strong>
                  <p className="inbox-body">{item.body}</p>
                  <div className="inbox-item-actions">
                    {item.refId && (
                      <button
                        type="button"
                        className="btn btn-primary btn-sm"
                        onClick={() => {
                          markInbox(item.id, 'read')
                          onOpenApproval(item.refId)
                          onClose()
                        }}
                      >
                        {item.kind === 'approval' && item.status !== 'done' ? '去处理' : '查看申请'}
                      </button>
                    )}
                    {item.status === 'new' && (
                      <button type="button" className="btn btn-ghost btn-sm" onClick={() => markInbox(item.id, 'read')}>
                        <Check size={13} aria-hidden="true" />
                        标记已读
                      </button>
                    )}
                    {item.status !== 'done' && (
                      <button type="button" className="btn btn-ghost btn-sm" onClick={() => markInbox(item.id, 'done')}>
                        <CheckCheck size={13} aria-hidden="true" />
                        完成
                      </button>
                    )}
                    {item.status === 'done' && <span className="inbox-done">已处理</span>}
                  </div>
                </li>
              ))}
            </ul>
          )}
        </div>
      </aside>
    </div>
  )
}

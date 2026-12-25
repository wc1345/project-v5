import { useRef, useState } from 'react'
import { ShieldAlert, ShieldCheck, X } from 'lucide-react'
import { useDemoApprovals } from '../lib/demoApprovals'
import { findDemoAccount } from '../lib/demoAccounts'
import { useDialogA11y } from '../lib/useDialogA11y'

interface Props {
  open: boolean
  uid: string
  onClose: () => void
}

function formatTime(iso: string): string {
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  const p = (n: number) => String(n).padStart(2, '0')
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

export function AuditDrawer({ open, uid, onClose }: Props) {
  const { store } = useDemoApprovals(uid)
  const [tab, setTab] = useState<'audit' | 'a2a'>('audit')
  const drawerRef = useRef<HTMLElement>(null)
  useDialogA11y(open, drawerRef, onClose)
  const { audit, a2a } = store

  if (!open) return null
  return (
    <div className="drawer-layer" role="presentation">
      <button type="button" className="drawer-backdrop" aria-label="关闭审计" onClick={onClose} />
      <aside className="side-drawer" ref={drawerRef} tabIndex={-1} role="dialog" aria-modal="true" aria-label="审计与 A2A 消息">
        <header className="drawer-head">
          <div>
            <span className="eyebrow">
              GOVERNANCE · 仅管理角色可见{' '}
              <span className={`demo-pill ${findDemoAccount(uid).domain === 'real' ? 'domain-real' : ''}`}>
                {findDemoAccount(uid).domain === 'real' ? '真实企业' : '模拟问答'}
              </span>
            </span>
            <strong>审计 / A2A</strong>
            <small>总经理 / 监事可查看审批动作与 Agent 间消息</small>
          </div>
          <button type="button" className="icon-button" onClick={onClose} aria-label="关闭审计">
            <X size={17} />
          </button>
        </header>

        <div className="drawer-tabs" role="tablist" aria-label="审计内容">
          <button type="button" role="tab" aria-selected={tab === 'audit'} className={`drawer-tab ${tab === 'audit' ? 'active' : ''}`} onClick={() => setTab('audit')}>
            审计日志（{audit.length}）
          </button>
          <button type="button" role="tab" aria-selected={tab === 'a2a'} className={`drawer-tab ${tab === 'a2a' ? 'active' : ''}`} onClick={() => setTab('a2a')}>
            A2A 消息（{a2a.length}）
          </button>
        </div>

        <div className="drawer-body">
          {tab === 'audit' ? (
            <ul className="audit-list">
              {audit.map((item) => (
                <li key={item.id} className={`audit-item ${item.allowed ? 'allowed' : 'denied'}`}>
                  <div className="audit-top">
                    {item.allowed ? <ShieldCheck size={14} aria-hidden="true" /> : <ShieldAlert size={14} aria-hidden="true" />}
                    <strong>{item.action}</strong>
                    <time>{formatTime(item.at)}</time>
                  </div>
                  <div className="audit-meta">
                    <span>操作人：{item.actor}</span>
                    <span>对象：{item.target}</span>
                    <span>{item.allowed ? '允许' : '拒绝'}</span>
                  </div>
                  <p>{item.reason}</p>
                </li>
              ))}
            </ul>
          ) : (
            <ul className="a2a-list">
              {a2a.map((item) => (
                <li key={item.id} className="a2a-item">
                  <div className="a2a-top">
                    <span className={`a2a-intent intent-${item.intent.replace('.', '-')}`}>{item.intent}</span>
                    <time>{formatTime(item.createdAt)}</time>
                  </div>
                  <strong>{item.from} → {item.to}</strong>
                  <p>{item.summary}</p>
                  <small>{item.status === 'denied' ? '已拒绝（已审计）' : '已送达'}</small>
                </li>
              ))}
            </ul>
          )}
        </div>
      </aside>
    </div>
  )
}

import { useEffect, useRef, useState } from 'react'
import { Check, ChevronDown, History, LogOut, RotateCcw, ShieldCheck, UserRound } from 'lucide-react'
import { useDemoAccount } from '../auth/DemoAccountContext'
import { resetDemoApprovals } from '../lib/demoApprovals'

interface Props {
  onOpenHistory?: () => void
  onLogout: () => void
}

export function TopBar({ onOpenHistory, onLogout }: Props) {
  const { account, accounts, switchAccount } = useDemoAccount()
  const [open, setOpen] = useState(false)
  const [infoOpen, setInfoOpen] = useState(false)
  const rootRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!open) return
    const onPointerDown = (event: PointerEvent) => {
      if (!rootRef.current?.contains(event.target as Node)) setOpen(false)
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setOpen(false)
    }
    document.addEventListener('pointerdown', onPointerDown)
    document.addEventListener('keydown', onKeyDown)
    return () => {
      document.removeEventListener('pointerdown', onPointerDown)
      document.removeEventListener('keydown', onKeyDown)
    }
  }, [open])

  return (
    <header className="topbar">
      <div className="brand">
        <span className="brand-mark">ZY</span>
        <span className="brand-copy">
          <strong>智云科技</strong>
          <span>知识工作台</span>
        </span>
        <span className="brand-version">V5</span>
      </div>

      <div className="topbar-right" ref={rootRef}>
        <button
          type="button"
          className={`account-trigger ${open ? 'is-on' : ''}`}
          aria-haspopup="menu"
          aria-expanded={open}
          onClick={() => setOpen((value) => !value)}
        >
          <span className="account-avatar" aria-hidden="true">
            {account.name.slice(0, 1)}
          </span>
          <span className="account-trigger-copy">
            <strong>{account.name}</strong>
            <small>{account.roleLabel}</small>
          </span>
          <ChevronDown size={15} aria-hidden="true" />
        </button>

        {open && (
          <div className="account-menu" role="menu" aria-label="账号与设置">
            <div className="account-menu-head">
              <span className="account-avatar large" aria-hidden="true">
                {account.name.slice(0, 1)}
              </span>
              <div>
                <strong>
                  {account.name}
                  <span className={`demo-pill domain-${account.domain}`}>
                    {account.domain === 'real' ? '真实企业' : '模拟问答'}
                  </span>
                </strong>
                <span>{account.dept} · {account.position}</span>
                <small>
                  <ShieldCheck size={11} aria-hidden="true" />
                  {account.roleLabel}
                </small>
              </div>
            </div>
            <p className="account-menu-hint">{account.hint} · 权限以服务端裁定。</p>

            {([
              ['real', '真实企业演示账号（优先）'],
              ['synthetic', '模拟数据问答账号（兼容）'],
            ] as const).map(([domain, label]) => {
              const group = accounts.filter((item) => item.domain === domain)
              if (!group.length) return null
              return (
                <div className="account-menu-section" key={domain}>
                  <span className="account-menu-label">{label}</span>
                  <div className="account-switch-list">
                    {group.map((item) => {
                      const active = item.uid === account.uid
                      return (
                        <button
                          type="button"
                          key={item.uid}
                          role="menuitemradio"
                          aria-checked={active}
                          className={`account-switch-item ${active ? 'active' : ''}`}
                          onClick={() => {
                            switchAccount(item.uid)
                            setOpen(false)
                          }}
                        >
                          <span className="account-mini-avatar">{item.name.slice(0, 1)}</span>
                          <span className="account-switch-copy">
                            <strong>{item.name}</strong>
                            <small>{item.dept} · {item.position}</small>
                          </span>
                          {active && <Check size={14} aria-hidden="true" />}
                        </button>
                      )
                    })}
                  </div>
                </div>
              )
            })}
            <p className="account-menu-note">
              真实账号按“一岗位一个代表”开放，人员名单脱敏为姓+职位；模拟账号仅用于模拟数据问答，不进入真实审批。
            </p>

            <div className="account-menu-footer">
              {onOpenHistory && (
                <button
                  type="button"
                  role="menuitem"
                  className="account-menu-action"
                  onClick={() => {
                    setOpen(false)
                    onOpenHistory()
                  }}
                >
                  <History size={15} aria-hidden="true" />
                  历史对话管理
                </button>
              )}
              <button
                type="button"
                role="menuitem"
                className="account-menu-action"
                aria-expanded={infoOpen}
                onClick={() => setInfoOpen((value) => !value)}
              >
                <UserRound size={15} aria-hidden="true" />
                账号信息（脱敏）
              </button>
              {infoOpen && (
                <div className="account-info-panel">
                  <div><span>演示账号</span><code>{account.uid}</code></div>
                  <div><span>部门</span><strong>{account.dept}</strong></div>
                  <div><span>岗位</span><strong>{account.position}</strong></div>
                  <div><span>角色</span><strong>{account.roleLabel}</strong></div>
                  <p>演示数据仅保存于本机浏览器；账号切换用于角色链路模拟，不代表真实后端权限。</p>
                </div>
              )}
              <button
                type="button"
                role="menuitem"
                className="account-menu-action"
                onClick={() => {
                  if (window.confirm('重置演示审批/待办数据到初始状态？')) {
                    resetDemoApprovals()
                    setOpen(false)
                  }
                }}
              >
                <RotateCcw size={15} aria-hidden="true" />
                重置演示审批数据
              </button>
              <button type="button" role="menuitem" className="account-menu-action danger" onClick={onLogout}>
                <LogOut size={15} aria-hidden="true" />
                退出登录
              </button>
            </div>
          </div>
        )}
      </div>
    </header>
  )
}

import { History, PanelRight, PanelRightClose, LogOut } from 'lucide-react'
import type { User } from '../api/types'

interface Props {
  user: User
  railOpen: boolean
  sidebarOpen: boolean
  onToggleSidebar: () => void
  onToggleRail: () => void
  onLogout: () => void
}

export function TopBar({
  user,
  railOpen,
  sidebarOpen,
  onToggleSidebar,
  onToggleRail,
  onLogout,
}: Props) {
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

      <div className="topbar-right">
        <span className="role-chip">
          <span className="role-dot" />
          {user.roleLabel}
          <small>{user.display.split(' · ')[1] || user.display}</small>
        </span>
        <button
          type="button"
          className={`topbar-button ${sidebarOpen ? 'is-on' : ''}`}
          onClick={onToggleSidebar}
          aria-label={sidebarOpen ? '收起对话历史' : '展开对话历史'}
          aria-controls="session-sidebar"
          aria-expanded={sidebarOpen}
        >
          <History size={16} aria-hidden="true" />
          <span className="topbar-label">历史</span>
        </button>
        <button
          type="button"
          className={`topbar-button ${railOpen ? 'is-on' : ''}`}
          onClick={onToggleRail}
          aria-label={railOpen ? '收起工作区' : '展开工作区'}
          aria-expanded={railOpen}
        >
          {railOpen ? <PanelRightClose size={16} /> : <PanelRight size={16} />}
          <span className="topbar-label">工作区</span>
        </button>
        <button type="button" className="topbar-button quiet" onClick={onLogout} aria-label="退出登录">
          <LogOut size={15} />
          <span className="topbar-label">退出</span>
        </button>
      </div>
    </header>
  )
}

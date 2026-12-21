import { useState } from 'react'
import { Navigate, useLocation, useNavigate } from 'react-router-dom'
import { ArrowRight } from 'lucide-react'
import { useAuth } from '../auth/AuthContext'
import type { Role } from '../api/types'

const ROLES: { role: Role; label: string; hint: string }[] = [
  { role: 'boss', label: '老板', hint: '全局经营与敏感数据' },
  { role: 'sales', label: '销售', hint: '本人客户、合同、回款' },
  { role: 'rd', label: '研发', hint: '模型、训练、研发层' },
  { role: 'admin', label: '行政', hint: '组织、薪酬、成本、预算' },
]

const DEMO_USERNAMES: Partial<Record<Role, string>> = {
  boss: '342561',
  sales: 'demo_sales',
  rd: 'demo_rd',
  admin: 'demo_hr',
}

export function LoginPage() {
  const { user, login } = useAuth()
  const navigate = useNavigate()
  const location = useLocation()
  const from = (location.state as { from?: string } | null)?.from || '/chat'

  const [role, setRole] = useState<Role>('sales')
  const [username, setUsername] = useState('demo_sales')
  const [password, setPassword] = useState('Demo12345')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  if (user) return <Navigate to={from} replace />

  const chooseRole = (next: Role) => {
    setRole(next)
    setUsername(DEMO_USERNAMES[next] || next)
    setError('')
  }

  const submit = async (event: React.FormEvent) => {
    event.preventDefault()
    if (busy) return
    setBusy(true)
    setError('')
    try {
      await login(username.trim(), password)
      navigate(from, { replace: true })
    } catch (err) {
      setError(err instanceof Error ? err.message : '登录失败，请检查账号')
    } finally {
      setBusy(false)
    }
  }

  const activeRole = ROLES.find((item) => item.role === role) || ROLES[0]

  return (
    <div className="login-page">
      <main className="login-card">
        <header className="login-brand">
          <span className="brand-mark">ZY</span>
          <div>
            <strong>智云科技</strong>
            <small>知识工作台</small>
          </div>
          <span className="brand-version">V5</span>
        </header>

        <div className="login-card-head">
          <h1>进入工作台</h1>
          <p>选择身份登录，数据权限由服务端裁定。</p>
        </div>

        <form onSubmit={submit}>
          <div className="role-picker" role="group" aria-label="选择登录身份">
            {ROLES.map((item) => (
              <button
                type="button"
                key={item.role}
                className={`role-option ${role === item.role ? 'selected' : ''}`}
                aria-pressed={role === item.role}
                onClick={() => chooseRole(item.role)}
              >
                {item.label}
              </button>
            ))}
          </div>
          <p className="role-hint">
            {activeRole.label} · {activeRole.hint}
          </p>

          <label className="field">
            <span>用户名</span>
            <input
              value={username}
              onChange={(event) => setUsername(event.target.value)}
              autoComplete="username"
              required
            />
          </label>

          <label className="field">
            <span>密码</span>
            <input
              type="password"
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              autoComplete="current-password"
              placeholder="演示环境：Demo12345"
              required
            />
          </label>

          {error && <div className="login-error">{error}</div>}

          <button type="submit" className="primary-button" disabled={busy}>
            {busy ? '正在验证…' : '进入工作台'}
            {!busy && <ArrowRight size={16} />}
          </button>

          <p className="login-foot">
            演示账号：老板 <code>342561</code>（密码自留）、销售 <code>demo_sales</code> / <code>Demo12345</code>、
            行政 <code>demo_hr</code> / <code>Demo12345</code>；研发暂未建演示账号。
          </p>
        </form>
      </main>
    </div>
  )
}

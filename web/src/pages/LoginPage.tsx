import { useState } from 'react'
import { Navigate, useLocation, useNavigate } from 'react-router-dom'
import { ArrowRight, Check } from 'lucide-react'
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

  return (
    <div className="login-page">
      <section className="login-story">
        <div className="login-brand">
          <span className="brand-mark">ZY</span>
          <span>
            智云科技 <small>知识工作台</small>
          </span>
        </div>

        <div className="login-copy">
          <span className="eyebrow">V5 · EXPERIENCE LAYER</span>
          <h1>
            把企业的数据，
            <br />
            变成可追问的判断。
          </h1>
          <p>
            一个回答，不只是文字。它带指标、图表、关系图和可回溯的证据。
          </p>
        </div>

        <div className="layer-rail">
          {['数据层', '本体层', '检索层', '智能体层', '体验层'].map((layer, index) => (
            <div
              className={`layer-item ${index === 4 ? 'active' : ''}`}
              key={layer}
            >
              <span>0{index + 1}</span>
              {layer}
              {index === 4 && <Check size={14} />}
            </div>
          ))}
        </div>

        <div className="login-note">
          演示环境：当前连接本地 V5 服务，账号和密钥均为本地数据。
        </div>
      </section>

      <section className="login-panel">
        <form className="login-card" onSubmit={submit}>
          <div className="login-card-head">
            <span className="eyebrow">登录</span>
            <h2>选择身份，进入工作台</h2>
            <p>角色决定可见范围，权限由服务端裁定。</p>
          </div>

          <div className="role-picker">
            {ROLES.map((item) => (
              <button
                type="button"
                key={item.role}
                className={`role-option ${role === item.role ? 'selected' : ''}`}
                onClick={() => chooseRole(item.role)}
              >
                <span className="role-option-title">{item.label}</span>
                <small>{item.hint}</small>
              </button>
            ))}
          </div>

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
      </section>
    </div>
  )
}

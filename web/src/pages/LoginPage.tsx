import { useState } from 'react'
import { Navigate, useLocation, useNavigate } from 'react-router-dom'
import { ArrowRight } from 'lucide-react'
import { useAuth } from '../auth/AuthContext'

const REAL_DEMO = [
  { uid: 'dev_yu', label: '余工程师', hint: '技术部工程师 · 主链路演示' },
  { uid: 'ceo_jiang', label: '蒋总', hint: '执行董事 / 总经理（CEO）' },
  { uid: 'tech_du', label: '杜部长', hint: '技术部部长 / 监事' },
  { uid: 'fin_hu', label: '胡部长', hint: '财务部 / 人事部部长 · 法人' },
  { uid: 'ops_wu', label: '吴部长', hint: '运营部部长' },
  { uid: 'pm_xia', label: '夏经理', hint: '运营部产品经理' },
  { uid: 'sci_hu', label: '胡首席', hint: '首席科学家 · 权限与蒋总一致' },
  { uid: 'adv_tian', label: '田顾问', hint: '技术顾问 · 可查资料，不参与出差审批链' },
] as const

const SYNTHETIC_DEMO = [
  { uid: 'demo_boss', label: '孟霖（老板）', hint: '模拟企业老板' },
  { uid: 'demo_sales', label: '朱洋（销售）', hint: '模拟销售域' },
  { uid: 'demo_rd', label: '研发演示', hint: '模拟研发域' },
  { uid: 'demo_hr', label: '钟亮（人事行政）', hint: '模拟行政/HR 域' },
] as const

export function LoginPage() {
  const { user, login } = useAuth()
  const navigate = useNavigate()
  const location = useLocation()
  const from = (location.state as { from?: string } | null)?.from || '/chat'

  // 演示默认优先真实企业岗位账号（余工程师）
  const [username, setUsername] = useState('dev_yu')
  const [password, setPassword] = useState('Demo12345')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  if (user) return <Navigate to={from} replace />

  const pick = (uid: string) => {
    setUsername(uid)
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
          <p>演示优先真实企业岗位账号；模拟数据问答账号保留在下方，登录后可在右上角切换。</p>
        </div>

        <form onSubmit={submit}>
          <div className="login-domain-group">
            <span className="login-domain-label">真实企业演示账号（优先 · 一岗位一代表）</span>
            <div className="role-picker login-account-picker" role="group" aria-label="真实企业演示账号">
              {REAL_DEMO.map((item) => (
                <button
                  type="button"
                  key={item.uid}
                  className={`role-option ${username === item.uid ? 'selected' : ''}`}
                  aria-pressed={username === item.uid}
                  title={`${item.hint} · ${item.uid}`}
                  onClick={() => pick(item.uid)}
                >
                  {item.label}
                </button>
              ))}
            </div>
          </div>

          <div className="login-domain-group secondary">
            <span className="login-domain-label">模拟数据问答账号（兼容）</span>
            <div className="role-picker login-account-picker" role="group" aria-label="模拟数据问答账号">
              {SYNTHETIC_DEMO.map((item) => (
                <button
                  type="button"
                  key={item.uid}
                  className={`role-option ${username === item.uid ? 'selected' : ''}`}
                  aria-pressed={username === item.uid}
                  title={`${item.hint} · ${item.uid}`}
                  onClick={() => pick(item.uid)}
                >
                  {item.label}
                </button>
              ))}
            </div>
          </div>

          <label className="field">
            <span>登录名（真实岗位账号用 uid）</span>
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
            真实账号（8 个岗位代表）：<code>dev_yu</code>（余工程师）/<code>ceo_jiang</code>（蒋总）/
            <code>tech_du</code>（杜部长）/<code>fin_hu</code>（胡部长·财务/人事）/<code>ops_wu</code>（吴部长）/
            <code>pm_xia</code>（夏经理）/<code>sci_hu</code>（胡首席·首席科学家）/<code>adv_tian</code>（田顾问），密码统一
            <code>Demo12345</code>。模拟问答账号：<code>demo_boss</code> / <code>demo_sales</code> /{' '}
            <code>demo_hr</code> / <code>demo_rd</code>，同样 <code>Demo12345</code>。模拟账号只问模拟数据，不进入真实审批。
          </p>
        </form>
      </main>
    </div>
  )
}

import { useCallback, useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { ArrowLeft, RefreshCw } from 'lucide-react'
import { useAuth } from '../auth/AuthContext'
import { useDemoAccount } from '../auth/DemoAccountContext'
import { TopBar } from '../components/TopBar'
import { ChartView } from '../components/ChartView'
import { fetchRealOverview, type RealOverview } from '../api/overview'
import type { ChartSpec } from '../api/types'

function barSpec(
  title: string,
  categories: string[],
  data: number[],
  unit: string,
  horizontal = false,
): ChartSpec {
  return {
    type: horizontal ? 'horizontalBar' : 'bar',
    title,
    categories,
    series: [{ name: title, data }],
    unit,
    horizontal,
  }
}

export function RealDashboardPage() {
  const { logout } = useAuth()
  const { account } = useDemoAccount()
  const navigate = useNavigate()
  const [data, setData] = useState<RealOverview | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')

  const load = useCallback(() => {
    if (account.domain !== 'real') {
      setData(null)
      setError('')
      return
    }
    setLoading(true)
    setError('')
    fetchRealOverview()
      .then((out) => setData(out))
      .catch((err) => {
        setData(null)
        setError(err instanceof Error ? err.message : '真实数据看板加载失败')
      })
      .finally(() => setLoading(false))
  }, [account.domain])

  useEffect(() => {
    load()
  }, [load, account.uid])

  const org = data?.org
  const policies = data?.policies
  const approvals = data?.approvals
  const deptChart = org
    ? barSpec('各部门在职人数', org.departments.map((d) => d.name), org.departments.map((d) => d.count), '人', true)
    : null
  const statusRows = (approvals?.byStatus || []).filter((x) => x.count > 0)
  const statusChart = approvals && statusRows.length
    ? barSpec('审批申请状态分布', statusRows.map((x) => x.label), statusRows.map((x) => x.count), '份')
    : null
  const kindChart = approvals && approvals.byKind.length
    ? barSpec('审批申请类型分布', approvals.byKind.map((x) => x.label), approvals.byKind.map((x) => x.count), '份', true)
    : null
  const policyChart = policies && policies.categories.length
    ? barSpec('真实制度文档分类', policies.categories.map((x) => x.category), policies.categories.map((x) => x.docs), '份')
    : null

  return (
    <div className="app-shell approval-page-shell">
      <TopBar
        onOpenHistory={() => navigate('/chat', { state: { openHistory: true } })}
        onLogout={async () => {
          await logout()
          navigate('/login', { replace: true })
        }}
      />
      <main className="dashboard-page">
        <header className="approval-page-head">
          <div className="approval-head-left">
            <button type="button" className="btn btn-ghost btn-sm" onClick={() => navigate('/chat')}>
              <ArrowLeft size={14} aria-hidden="true" />
              返回对话
            </button>
            <div>
              <span className="eyebrow">
                REAL DATA BOARD{' '}
                <span className={`demo-pill ${account.domain === 'real' ? 'domain-real' : ''}`}>
                  {account.domain === 'real' ? '真实企业' : '模拟问答'}
                </span>
              </span>
              <h1>真实数据看板</h1>
              <p>
                当前身份：{account.name}（{account.roleLabel}）· 数据来自独立库 v5_real（组织 / 制度 / 审批）
              </p>
            </div>
          </div>
          <div className="approval-head-stats">
            <button type="button" className="btn btn-ghost btn-sm" onClick={load} disabled={loading}>
              <RefreshCw size={14} aria-hidden="true" />
              {loading ? '加载中…' : '刷新'}
            </button>
          </div>
        </header>

        {account.domain !== 'real' ? (
          <div className="approval-empty detail-empty approval-synthetic-tip">
            <strong>模拟数据账号仅用于模拟数据问答</strong>
            <span>真实数据看板属于真实企业域，请在右上角切换到真实岗位演示账号（如余工程师 / 杜部长 / 蒋总）。</span>
          </div>
        ) : error ? (
          <div className="approval-empty detail-empty">
            <strong>看板加载失败</strong>
            <span>{error}</span>
            <button type="button" className="btn btn-ghost btn-sm" onClick={load}>
              重试
            </button>
          </div>
        ) : loading && !data ? (
          <div className="approval-empty detail-empty">
            <strong>正在加载真实数据看板…</strong>
          </div>
        ) : data && org && policies && approvals ? (
          <>
            <section className="dashboard-kpis" aria-label="核心指标">
              <div className="dashboard-kpi">
                <span>在职员工</span>
                <strong>{org.activeEmployees}</strong>
                <small>组织名册共 {org.totalEmployees} 人</small>
              </div>
              <div className="dashboard-kpi">
                <span>部门数</span>
                <strong>{org.departments.length}</strong>
                <small>真实组织架构</small>
              </div>
              <div className="dashboard-kpi">
                <span>真实制度</span>
                <strong>{policies.documents}</strong>
                <small>{policies.chunks} 个条款块</small>
              </div>
              <div className="dashboard-kpi">
                <span>审批申请（{approvals.scope}）</span>
                <strong>{approvals.total}</strong>
                <small>待审批 {approvals.pending} · 已通过 {approvals.approved}</small>
              </div>
              <div className="dashboard-kpi">
                <span>审批通过率</span>
                <strong>{approvals.approvalRate}%</strong>
                <small>已通过 {approvals.approved} / 已驳回 {approvals.rejected}</small>
              </div>
              <div className="dashboard-kpi">
                <span>平均办结耗时</span>
                <strong>{approvals.avgHours}h</strong>
                <small>待我审批 {approvals.todoCount} · 我提交 {approvals.mineCount}</small>
              </div>
            </section>

            <section className="dashboard-grid" aria-label="图表看板">
              {deptChart && (
                <div className="dashboard-card">
                  <h2>各部门在职人数</h2>
                  <ChartView spec={deptChart} height={260} />
                </div>
              )}
              {statusChart ? (
                <div className="dashboard-card">
                  <h2>审批申请状态分布</h2>
                  <ChartView spec={statusChart} height={260} />
                </div>
              ) : (
                <div className="dashboard-card">
                  <h2>审批申请状态分布</h2>
                  <p className="dashboard-empty">当前可见范围内暂无审批数据；发起并提交申请后这里会出现统计。</p>
                </div>
              )}
              {kindChart && (
                <div className="dashboard-card">
                  <h2>审批申请类型分布</h2>
                  <ChartView spec={kindChart} height={260} />
                </div>
              )}
              {policyChart && (
                <div className="dashboard-card">
                  <h2>真实制度文档分类</h2>
                  <ChartView spec={policyChart} height={260} />
                </div>
              )}
            </section>

            <section className="dashboard-grid" aria-label="明细看板">
              <div className="dashboard-card">
                <h2>部门与负责人</h2>
                <table className="dashboard-table">
                  <thead>
                    <tr>
                      <th>部门</th>
                      <th>在职人数</th>
                      <th>负责人</th>
                    </tr>
                  </thead>
                  <tbody>
                    {org.departments.map((d) => (
                      <tr key={d.name}>
                        <td>{d.name}</td>
                        <td>{d.count}</td>
                        <td>{d.head || '—'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>

              <div className="dashboard-card">
                <h2>制度分类</h2>
                <table className="dashboard-table">
                  <thead>
                    <tr>
                      <th>分类</th>
                      <th>文档数</th>
                      <th>条款块</th>
                    </tr>
                  </thead>
                  <tbody>
                    {policies.categories.map((c) => (
                      <tr key={c.category}>
                        <td>{c.category}</td>
                        <td>{c.docs}</td>
                        <td>{c.chunks}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>

              <div className="dashboard-card">
                <h2>最近审批申请</h2>
                {approvals.recent.length ? (
                  <ul className="dashboard-recent">
                    {approvals.recent.map((item) => (
                      <li key={item.id}>
                        <button type="button" onClick={() => navigate(`/approvals?id=${encodeURIComponent(item.id)}`)}>
                          <strong>
                            {item.title}
                            <span className={`approval-status status-${item.status}`}>
                              {item.statusLabel || item.status}
                            </span>
                          </strong>
                          <small>
                            {item.id} · {item.kindName || item.kind} · {item.applicantName}
                            {item.applicantDept ? `（${item.applicantDept}）` : ''}
                            {item.amount != null ? ` · ¥${Number(item.amount).toLocaleString()}` : ''}
                          </small>
                        </button>
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p className="dashboard-empty">当前可见范围内暂无审批申请。</p>
                )}
              </div>
            </section>
          </>
        ) : null}
      </main>
    </div>
  )
}

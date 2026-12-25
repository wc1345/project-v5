import { useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import {
  ArrowLeft,
  BarChart3,
  Check,
  Clock,
  FileText,
  Link2,
  Paperclip,
  Plus,
  Upload,
  X,
} from 'lucide-react'
import { useAuth } from '../auth/AuthContext'
import { useDemoAccount } from '../auth/DemoAccountContext'
import { TopBar } from '../components/TopBar'
import {
  missingAttachments,
  useDemoApprovals,
  type ApprovalRecord,
  type ApprovalStatus,
  type StepStatus,
} from '../lib/demoApprovals'

type TabKey = 'todo' | 'mine' | 'done' | 'all'

const STATUS_LABEL: Record<ApprovalStatus, string> = {
  draft: '草稿',
  submitted: '审批中',
  approved: '已通过',
  rejected: '已驳回',
  cancelled: '已取消',
}

const STEP_LABEL: Record<StepStatus, string> = {
  pending: '待审批',
  approved: '已通过',
  rejected: '已驳回',
  skipped: '已跳过',
}

const TAB_DEFS: { key: TabKey; label: string }[] = [
  { key: 'todo', label: '待我审批' },
  { key: 'mine', label: '我提交的' },
  { key: 'done', label: '我已审批' },
  { key: 'all', label: '全部' },
]

function formatTime(iso?: string): string {
  if (!iso) return ''
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`
}

export function ApprovalCenterPage() {
  const { logout } = useAuth()
  const { account } = useDemoAccount()
  const navigate = useNavigate()
  const [params, setParams] = useSearchParams()
  const { approvals, todo, mine, done, decide, addAttachment } = useDemoApprovals(account.uid)
  const [tab, setTab] = useState<TabKey>('todo')
  const [selectedId, setSelectedId] = useState<string>(() => params.get('id') || '')
  const [comment, setComment] = useState('')
  const [attachmentName, setAttachmentName] = useState('')
  const [message, setMessage] = useState<{ tone: 'success' | 'error'; text: string } | null>(null)
  const fileInputRef = useRef<HTMLInputElement>(null)

  const visibleTabs = useMemo(
    () => TAB_DEFS.filter((item) => item.key !== 'all' || account.canAudit),
    [account.canAudit],
  )

  /** 当前账号可见的申请集合：普通账号仅本人/待办/已办；全部仅管理角色可见。 */
  const visibleAll = useMemo(() => {
    if (account.canAudit) return approvals
    const map = new Map<string, ApprovalRecord>()
    for (const item of [...mine, ...todo, ...done]) map.set(item.id, item)
    return Array.from(map.values())
  }, [account.canAudit, approvals, done, mine, todo])

  const tabForRequest = (target: ApprovalRecord): TabKey => {
    if (todo.some((item) => item.id === target.id)) return 'todo'
    if (mine.some((item) => item.id === target.id)) return 'mine'
    if (done.some((item) => item.id === target.id)) return 'done'
    return account.canAudit ? 'all' : tab
  }

  const listFor = (key: TabKey): ApprovalRecord[] => {
    if (key === 'todo') return todo
    if (key === 'mine') return mine
    if (key === 'done') return done
    return account.canAudit ? visibleAll : []
  }

  const list = listFor(tab)
  // 详情只允许从可见集合里取；URL 指定了不可见 id 时不显示任何申请详情
  const selected = selectedId ? visibleAll.find((item) => item.id === selectedId) || null : list[0] || null
  const hiddenSelected = Boolean(selectedId && !selected)

  useEffect(() => {
    if (tab === 'all' && !account.canAudit) setTab('todo')
  }, [account.canAudit, tab])

  useEffect(() => {
    // 切换账号时清理上一账号的选中态与提示
    setSelectedId(params.get('id') || '')
    setTab('todo')
    setMessage(null)
    setComment('')
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [account.uid])

  useEffect(() => {
    const fromQuery = params.get('id')
    if (!fromQuery || fromQuery === selectedId) return
    const target = visibleAll.find((item) => item.id === fromQuery)
    if (!target) {
      setSelectedId(fromQuery)
      setMessage({ tone: 'error', text: '无权查看该申请，或申请不存在。' })
      return
    }
    setSelectedId(fromQuery)
    setTab(tabForRequest(target))
    setMessage(null)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [params, visibleAll])

  useEffect(() => {
    setComment('')
    setAttachmentName('')
  }, [selectedId])

  const openRequest = (id: string): boolean => {
    const target = visibleAll.find((item) => item.id === id)
    if (!target) {
      setMessage({ tone: 'error', text: '无权查看该申请，或申请不存在。' })
      return false
    }
    setSelectedId(id)
    setTab(tabForRequest(target))
    setMessage(null)
    setParams((prev) => {
      const next = new URLSearchParams(prev)
      next.set('id', id)
      return next
    }, { replace: true })
    return true
  }

  const currentStep = selected?.steps.find((step) => step.seq === selected.currentSeq)
  const canDecide = Boolean(
    selected &&
      selected.status === 'submitted' &&
      currentStep &&
      currentStep.status === 'pending' &&
      currentStep.approverUid === account.uid &&
      selected.applicantUid !== account.uid,
  )
  const canAddAttachment = Boolean(
    selected &&
      selected.applicantUid === account.uid &&
      (selected.status === 'draft' || selected.status === 'submitted'),
  )
  const missing = selected ? missingAttachments(selected) : []

  const handleDecide = async (action: 'approve' | 'reject') => {
    if (!selected) return
    const out = await decide(selected.id, action, comment.trim())
    if (!out.ok) {
      setMessage({ tone: 'error', text: out.message || '操作失败' })
      return
    }
    setMessage({ tone: 'success', text: action === 'approve' ? '已通过，已通知下一节点/申请人' : '已驳回，已通知申请人' })
    setComment('')
  }

  const handleAddAttachmentByName = async (name: string, kind?: string) => {
    if (!selected) return
    const out = await addAttachment(selected.id, name, kind)
    if (!out.ok) {
      setMessage({ tone: 'error', text: out.message || '添加失败' })
      return
    }
    setAttachmentName('')
    setMessage({ tone: 'success', text: '已补充附件记录' })
  }

  const handleFilePicked = (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0]
    event.target.value = ''
    if (!file || !selected) return
    const kind = `${file.type || '文件'} · ${formatSize(file.size)}`
    void handleAddAttachmentByName(file.name, kind)
  }

  return (
    <div className="app-shell approval-page-shell">
      <TopBar
        onOpenHistory={() => navigate('/chat', { state: { openHistory: true } })}
        onLogout={async () => {
          await logout()
          navigate('/login', { replace: true })
        }}
      />
      <main className="approval-page">
        <header className="approval-page-head">
          <div className="approval-head-left">
            <button type="button" className="btn btn-ghost btn-sm" onClick={() => navigate('/chat')}>
              <ArrowLeft size={14} aria-hidden="true" />
              返回对话
            </button>
            <button type="button" className="btn btn-ghost btn-sm" onClick={() => navigate('/dashboard')}>
              <BarChart3 size={14} aria-hidden="true" />
              真实看板
            </button>
            <div>
              <span className="eyebrow">
                APPROVAL CENTER{' '}
                <span className={`demo-pill ${account.domain === 'real' ? 'domain-real' : ''}`}>
                  {account.domain === 'real' ? '真实企业' : '模拟问答'}
                </span>
              </span>
              <h1>审批中心</h1>
              <p>
                当前身份：{account.name}（{account.roleLabel}）· 真实企业域，权限以服务端裁定
              </p>
            </div>
          </div>
          <div className="approval-head-stats">
            <span><strong>{todo.length}</strong> 待我审批</span>
            <span><strong>{mine.length}</strong> 我提交的</span>
            <span><strong>{done.length}</strong> 我已审批</span>
          </div>
        </header>

        {account.domain === 'synthetic' ? (
          <div className="approval-empty detail-empty approval-synthetic-tip">
            <FileText size={26} aria-hidden="true" />
            <strong>模拟数据账号仅用于模拟数据问答</strong>
            <span>审批中心、待办和真实制度均属于真实企业域，请在右上角切换到真实岗位演示账号（如余工程师 / 杜部长 / 蒋总）。</span>
          </div>
        ) : (
        <div className="approval-layout">
          <section className="approval-list-pane" aria-label="申请列表">
            <div className="approval-tabs" role="tablist" aria-label="审批筛选">
              {visibleTabs.map((item) => (
                <button
                  type="button"
                  role="tab"
                  key={item.key}
                  aria-selected={tab === item.key}
                  className={`approval-tab ${tab === item.key ? 'active' : ''}`}
                  onClick={() => {
                    setTab(item.key)
                    setMessage(null)
                  }}
                >
                  {item.label}
                  <span>{listFor(item.key).length}</span>
                </button>
              ))}
            </div>

            {!list.length ? (
              <div className="approval-empty">
                <FileText size={24} aria-hidden="true" />
                <strong>暂无申请</strong>
                <span>当前分类下没有可见的申请单。</span>
              </div>
            ) : (
              <ul className="approval-list">
                {list.map((item) => {
                  const step = item.steps.find((s) => s.seq === item.currentSeq)
                  return (
                    <li key={item.id}>
                      <button
                        type="button"
                        className={`approval-card ${selected?.id === item.id ? 'active' : ''}`}
                        onClick={() => openRequest(item.id)}
                      >
                        <div className="approval-card-top">
                          <span className="approval-kind">{item.kindName}</span>
                          <span className={`approval-status status-${item.status}`}>{STATUS_LABEL[item.status]}</span>
                        </div>
                        <strong>{item.title}</strong>
                        <div className="approval-card-meta">
                          <span>{item.applicantName} · {item.applicantDept}</span>
                          {item.amount != null && <span>¥{item.amount.toLocaleString()}</span>}
                        </div>
                        <div className="approval-card-foot">
                          <span>{item.id}</span>
                          {item.status === 'submitted' && step && (
                            <span>当前：{step.approverName}（{step.roleLabel}）</span>
                          )}
                        </div>
                      </button>
                    </li>
                  )
                })}
              </ul>
            )}
          </section>

          <section className="approval-detail-pane" aria-label="申请详情">
            {!selected ? (
              <div className="approval-empty detail-empty">
                <FileText size={26} aria-hidden="true" />
                <strong>{hiddenSelected || message?.tone === 'error' ? '无法查看该申请' : '选择一条申请查看详情'}</strong>
                <span>
                  {hiddenSelected
                    ? '无权查看该申请，或申请不存在。'
                    : message?.tone === 'error'
                      ? message.text
                      : '审批链、制度依据、附件与关联单据会在这里展示。'}
                </span>
              </div>
            ) : (
              <article className="approval-detail">
                <header className="approval-detail-head">
                  <div>
                    <div className="approval-detail-badges">
                      <span className="approval-kind">{selected.kindName}</span>
                      <span className={`approval-status status-${selected.status}`}>{STATUS_LABEL[selected.status]}</span>
                      <span className="demo-pill domain-real">真实企业</span>
                    </div>
                    <h2>{selected.title}</h2>
                    <p>
                      {selected.applicantName}（{selected.applicantDept}）· {selected.id} · 提交于 {formatTime(selected.submittedAt)}
                    </p>
                  </div>
                  {selected.amount != null && <strong className="approval-amount">¥{selected.amount.toLocaleString()}</strong>}
                </header>

                {message && <div className={`approval-message ${message.tone}`}>{message.text}</div>}

                <section className="detail-block">
                  <h3>申请信息</h3>
                  <dl className="field-grid">
                    {Object.entries(selected.fields).map(([label, value]) => (
                      <div key={label} className="field-item">
                        <dt>{label}</dt>
                        <dd>{String(value)}</dd>
                      </div>
                    ))}
                  </dl>
                </section>

                <section className="detail-block">
                  <h3>审批链与意见</h3>
                  <ol className="step-timeline">
                    {selected.steps.map((step) => {
                      const active = selected.status === 'submitted' && step.seq === selected.currentSeq
                      return (
                        <li key={step.seq} className={`step-item step-${step.status} ${active ? 'current' : ''}`}>
                          <span className="step-index">{step.seq}</span>
                          <div className="step-main">
                            <div className="step-title">
                              <strong>{step.approverName}</strong>
                              <span>{step.roleLabel}</span>
                              <em>{STEP_LABEL[step.status]}</em>
                            </div>
                            {step.comment && <p className="step-comment">意见：{step.comment}</p>}
                            {step.decidedAt && <time>{formatTime(step.decidedAt)}</time>}
                          </div>
                        </li>
                      )
                    })}
                  </ol>
                </section>

                {canDecide && (
                  <section className="detail-block decide-block">
                    <h3>您的审批意见</h3>
                    <textarea
                      value={comment}
                      onChange={(event) => setComment(event.target.value)}
                      placeholder="填写审批意见（可选）：同意 / 补充说明 / 驳回原因…"
                      rows={3}
                    />
                    <div className="decide-actions">
                      <button type="button" className="btn btn-primary" onClick={() => handleDecide('approve')}>
                        <Check size={15} aria-hidden="true" />
                        通过
                      </button>
                      <button type="button" className="btn btn-danger" onClick={() => handleDecide('reject')}>
                        <X size={15} aria-hidden="true" />
                        驳回
                      </button>
                    </div>
                  </section>
                )}

                <section className="detail-block">
                  <h3>制度依据</h3>
                  <ul className="basis-list">
                    {selected.basis.map((basis, index) => (
                      <li key={`${basis.doc}-${basis.clause}-${index}`}>
                        <strong>《{basis.doc}》{basis.clause}</strong>
                        <p>“{basis.quote}”</p>
                      </li>
                    ))}
                  </ul>
                </section>

                <section className="detail-block">
                  <h3>
                    附件资料
                    {missing.length > 0 ? (
                      <span className="missing-pill">缺少：{missing.join('、')}</span>
                    ) : (
                      <span className="ok-pill">资料齐全</span>
                    )}
                  </h3>
                  {selected.attachments.length ? (
                    <ul className="attachment-list">
                      {selected.attachments.map((att) => (
                        <li key={att.id}>
                          <Paperclip size={13} aria-hidden="true" />
                          <span>{att.name}</span>
                          <small>{att.kind || '附件'}</small>
                        </li>
                      ))}
                    </ul>
                  ) : (
                    <p className="muted-line">暂未上传附件</p>
                  )}
                  {canAddAttachment ? (
                    <>
                      <div className="attachment-add-row">
                        <input
                          ref={fileInputRef}
                          type="file"
                          className="visually-hidden-file"
                          accept=".pdf,.png,.jpg,.jpeg,.doc,.docx,.xlsx"
                          onChange={handleFilePicked}
                          aria-label="选择附件文件"
                        />
                        <button
                          type="button"
                          className="btn btn-ghost btn-sm"
                          onClick={() => fileInputRef.current?.click()}
                        >
                          <Upload size={14} aria-hidden="true" />
                          选择文件上传
                        </button>
                        <input
                          value={attachmentName}
                          onChange={(event) => setAttachmentName(event.target.value)}
                          placeholder="或填写资料名称，例如：差旅费用报销单"
                          aria-label="附件名称"
                        />
                        <button
                          type="button"
                          className="btn btn-ghost btn-sm"
                          onClick={() => handleAddAttachmentByName(attachmentName)}
                          disabled={!attachmentName.trim()}
                        >
                          <Plus size={14} aria-hidden="true" />
                          添加
                        </button>
                      </div>
                      <p className="muted-line">仅申请人可在草稿或审批中补充资料；演示环境只记录文件元数据。</p>
                    </>
                  ) : (
                    <p className="muted-line">仅申请人可以在草稿/审批中补充资料。</p>
                  )}
                  {selected.requiredAttachments.length > 0 && (
                    <p className="muted-line">必备资料：{selected.requiredAttachments.join('、')}</p>
                  )}
                </section>

                {selected.links.length > 0 && (
                  <section className="detail-block">
                    <h3>关联单据</h3>
                    <div className="link-list">
                      {selected.links.map((link) => (
                        <button
                          type="button"
                          key={link.requestId}
                          className="linked-request"
                          onClick={() => openRequest(link.requestId)}
                        >
                          <Link2 size={14} aria-hidden="true" />
                          {link.type === 'reimbursement_for_travel' || link.type === 'prepayment_for_travel'
                            ? '关联出差申请'
                            : '关联单据'}
                          ：{link.requestId}
                        </button>
                      ))}
                    </div>
                  </section>
                )}

                <section className="detail-block">
                  <h3>处理记录</h3>
                  <ul className="event-list">
                    {selected.events.map((event, index) => (
                      <li key={`${event.at}-${index}`}>
                        <Clock size={12} aria-hidden="true" />
                        <span>{formatTime(event.at)}</span>
                        <strong>{event.actor}</strong>
                        <span>{event.action}</span>
                        {event.detail && <em>{event.detail}</em>}
                      </li>
                    ))}
                  </ul>
                </section>
              </article>
            )}
          </section>
        </div>
        )}
      </main>
    </div>
  )
}

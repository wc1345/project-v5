import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { Check, ClipboardList, Send } from 'lucide-react'
import type { ApprovalDraft } from '../api/types'
import { postSubmitted } from '../api/approvals'

interface Props {
  draft: ApprovalDraft
}

const STATUS_LABEL: Record<string, string> = {
  draft: '待确认提交',
  submitted: '已提交审批中',
  approved: '已通过',
  rejected: '已驳回',
  cancelled: '已取消',
}

export function ApprovalDraftCard({ draft }: Props) {
  const navigate = useNavigate()
  const [status, setStatus] = useState(draft.status || 'draft')
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState<{ tone: 'success' | 'error'; text: string } | null>(null)
  if (!draft?.id) return null

  const submit = async () => {
    if (busy || status !== 'draft') return
    setBusy(true)
    setMessage(null)
    try {
      const out = await postSubmitted(draft.id)
      if (out?.error) {
        setMessage({ tone: 'error', text: String(out.error) })
        return
      }
      setStatus('submitted')
      setMessage({ tone: 'success', text: '草稿已提交，进入审批链；可在审批中心查看进度。' })
    } catch (err) {
      setMessage({ tone: 'error', text: err instanceof Error ? err.message : '提交失败' })
    } finally {
      setBusy(false)
    }
  }

  const fields = Object.entries(draft.fields || {})
  const basis = draft.basis || []
  const steps = draft.steps || []

  return (
    <div className="approval-draft-card" role="region" aria-label="审批草稿卡片">
      <header className="draft-head">
        <div>
          <span className="eyebrow">APPROVAL DRAFT · 真实企业</span>
          <strong>{draft.title || '审批申请草稿'}</strong>
          <small>
            {draft.id}
            {draft.applicantName ? ` · 申请人 ${draft.applicantName}` : ''}
            {draft.amount != null ? ` · 金额 ¥${Number(draft.amount).toLocaleString()}` : ''}
          </small>
        </div>
        <span className={`draft-status status-${status}`}>{STATUS_LABEL[status] || status}</span>
      </header>

      {fields.length > 0 && (
        <dl className="draft-fields">
          {fields.map(([label, value]) => (
            <div key={label}>
              <dt>{label}</dt>
              <dd>{String(value)}</dd>
            </div>
          ))}
        </dl>
      )}

      {steps.length > 0 && (
        <div className="draft-steps">
          <span className="draft-section-label">审批链</span>
          <ol>
            {steps.map((step, index) => (
              <li key={`${step.seq}-${index}`}>
                <span className="step-index">{step.seq}</span>
                <strong>{step.approverName || step.approverUid || '待定'}</strong>
                <span>{step.roleLabel || '审批人'}</span>
              </li>
            ))}
          </ol>
        </div>
      )}

      {basis.length > 0 && (
        <div className="draft-basis">
          <span className="draft-section-label">制度依据</span>
          {basis.map((b, index) => (
            <p key={index}>
              <strong>《{b.doc || '真实制度'}》</strong>
              {b.quote ? `“${b.quote}”` : ''}
            </p>
          ))}
        </div>
      )}

      {message && <div className={`draft-message ${message.tone}`}>{message.text}</div>}

      <footer className="draft-actions">
        {status === 'draft' && (
          <button type="button" className="btn btn-primary" onClick={() => void submit()} disabled={busy}>
            {busy ? <Send size={14} aria-hidden="true" /> : <Check size={14} aria-hidden="true" />}
            {busy ? '提交中…' : '确认提交'}
          </button>
        )}
        <button
          type="button"
          className="btn btn-ghost btn-sm"
          onClick={() => navigate(`/approvals?id=${encodeURIComponent(draft.id)}`)}
        >
          <ClipboardList size={14} aria-hidden="true" />
          查看审批详情
        </button>
        {status === 'submitted' && <span className="draft-hint">等待审批人处理，进度会同步到审批中心</span>}
      </footer>
    </div>
  )
}

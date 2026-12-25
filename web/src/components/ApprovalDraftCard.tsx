import { useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { Check, ClipboardList, Save, Send } from 'lucide-react'
import type { ApprovalDraft } from '../api/types'
import { postDraftUpdate, postSubmitted } from '../api/approvals'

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

function isBlankValue(value: unknown): boolean {
  const s = String(value ?? '').trim()
  return !s || s.includes('待补')
}

function initialEditFields(draft: ApprovalDraft): Record<string, string | number> {
  const raw = { ...(draft.fields || {}) } as Record<string, string | number>
  const spec = draft.fieldSpec || []
  const out: Record<string, string | number> = {}
  const used = new Set<string>()
  for (const item of spec) {
    used.add(item.key)
    let value = raw[item.key]
    if (value == null || value === '') {
      for (const alias of item.aliases || []) {
        if (raw[alias] != null && raw[alias] !== '') {
          value = raw[alias]
          used.add(alias)
          break
        }
      }
    }
    if (value != null && value !== '') out[item.key] = value
  }
  for (const [key, value] of Object.entries(raw)) {
    if (!used.has(key)) out[key] = value
  }
  return out
}

function fieldInputValue(value: string | number | undefined): string {
  if (value == null || isBlankValue(value)) return ''
  return String(value)
}

export function ApprovalDraftCard({ draft }: Props) {
  const navigate = useNavigate()
  const [status, setStatus] = useState(draft.status || 'draft')
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState<{ tone: 'success' | 'error'; text: string } | null>(null)
  const [editFields, setEditFields] = useState<Record<string, string | number>>(() =>
    initialEditFields(draft),
  )
  const [amount, setAmount] = useState<string>(() =>
    draft.amount != null ? String(draft.amount) : '',
  )

  const spec = draft.fieldSpec || []
  const missing = useMemo(
    () =>
      spec
        .filter((item) => item.required && isBlankValue(editFields[item.key]))
        .map((item) => item.label),
    [editFields, spec],
  )
  const coveredKeys = useMemo(() => {
    const keys = new Set<string>()
    for (const item of spec) {
      keys.add(item.key)
      for (const alias of item.aliases || []) keys.add(alias)
    }
    return keys
  }, [spec])
  const extraFields = Object.entries(editFields).filter(([key]) => !coveredKeys.has(key))
  if (!draft?.id) return null
  const isDraft = status === 'draft'

  const setField = (key: string, value: string | number) => {
    setEditFields((current) => ({ ...current, [key]: value }))
  }

  const parseAmount = (): number | null | 'invalid' => {
    const text = amount.trim()
    if (!text) return null
    const num = Number(text)
    return Number.isFinite(num) ? num : 'invalid'
  }

  const persistDraft = async (): Promise<boolean> => {
    const parsed = parseAmount()
    if (parsed === 'invalid') {
      setMessage({ tone: 'error', text: '金额请输入数字' })
      return false
    }
    const out = await postDraftUpdate(draft.id, editFields, parsed)
    if (out?.error) {
      setMessage({ tone: 'error', text: String(out.error) })
      return false
    }
    return true
  }

  const save = async () => {
    if (busy || !isDraft) return
    setBusy(true)
    setMessage(null)
    try {
      const ok = await persistDraft()
      if (ok) setMessage({ tone: 'success', text: '草稿已保存；可继续填写，确认无误后点击「确认提交」。' })
    } catch (err) {
      setMessage({ tone: 'error', text: err instanceof Error ? err.message : '保存失败' })
    } finally {
      setBusy(false)
    }
  }

  const submit = async () => {
    if (busy || !isDraft) return
    setBusy(true)
    setMessage(null)
    try {
      const saved = await persistDraft()
      if (!saved) return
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

      {isDraft ? (
        <div className="draft-form-wrap">
          <div className={`draft-missing ${missing.length ? 'has-missing' : 'all-done'}`}>
            {missing.length
              ? `待补项：${missing.join('、')}。可直接在下面填写/选择，保存后提交。`
              : '必填项已填写完整，可保存草稿或直接确认提交。'}
          </div>
          <div className="draft-form">
            {spec.map((item) => {
              const rawValue = editFields[item.key]
              const inputValue = fieldInputValue(rawValue)
              const requiredMark = item.required ? ' *' : ''
              const missingThis = item.required && isBlankValue(rawValue)
              if (item.type === 'select') {
                const options = item.options || []
                const current = String(rawValue ?? '')
                const extraOption =
                  current && !isBlankValue(current) && !options.includes(current) ? current : ''
                return (
                  <label
                    key={item.key}
                    className={`draft-field-row ${missingThis ? 'is-missing' : ''}`}
                  >
                    <span>
                      {item.label}
                      {requiredMark}
                    </span>
                    <select
                      value={isBlankValue(current) ? '' : current}
                      onChange={(event) => setField(item.key, event.target.value)}
                      aria-label={item.label}
                    >
                      <option value="">请选择</option>
                      {options.map((option) => (
                        <option key={option} value={option}>
                          {option}
                        </option>
                      ))}
                      {extraOption && <option value={extraOption}>{extraOption}</option>}
                    </select>
                  </label>
                )
              }
              return (
                <label
                  key={item.key}
                  className={`draft-field-row ${missingThis ? 'is-missing' : ''}`}
                >
                  <span>
                    {item.label}
                    {requiredMark}
                  </span>
                  <input
                    type={item.type === 'number' ? 'number' : item.type === 'date' ? 'date' : 'text'}
                    value={inputValue}
                    placeholder={item.placeholder || '待补'}
                    aria-label={item.label}
                    onChange={(event) => {
                      const next = event.target.value
                      if (item.type === 'number') {
                        setField(item.key, next === '' ? '' : Number(next))
                      } else {
                        setField(item.key, next)
                      }
                    }}
                  />
                </label>
              )
            })}
            <label className="draft-field-row draft-amount-row">
              <span>金额（元，可选）</span>
              <input
                type="number"
                value={amount}
                placeholder="如 2000"
                aria-label="金额（元，可选）"
                onChange={(event) => setAmount(event.target.value)}
              />
            </label>
          </div>
          {extraFields.length > 0 && (
            <div className="draft-extra">
              <span className="draft-section-label">其他字段（可继续修改）</span>
              <div className="draft-form">
                {extraFields.map(([key, value]) => (
                  <label key={key} className="draft-field-row">
                    <span>{key}</span>
                    <input
                      value={String(value ?? '')}
                      aria-label={key}
                      onChange={(event) => setField(key, event.target.value)}
                    />
                  </label>
                ))}
              </div>
            </div>
          )}
        </div>
      ) : (
        fields.length > 0 && (
          <dl className="draft-fields">
            {fields.map(([label, value]) => (
              <div key={label}>
                <dt>{label}</dt>
                <dd>{String(value)}</dd>
              </div>
            ))}
          </dl>
        )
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
        {isDraft && (
          <>
            <button type="button" className="btn btn-ghost btn-sm" onClick={() => void save()} disabled={busy}>
              <Save size={14} aria-hidden="true" />
              {busy ? '处理中…' : '保存草稿'}
            </button>
            <button type="button" className="btn btn-primary" onClick={() => void submit()} disabled={busy}>
              {busy ? <Send size={14} aria-hidden="true" /> : <Check size={14} aria-hidden="true" />}
              {busy ? '处理中…' : '确认提交'}
            </button>
          </>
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

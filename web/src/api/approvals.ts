import { apiFetch } from './client'
import type {
  ApprovalBasis,
  ApprovalRecord,
  ApprovalStatus,
  ApprovalStep,
  AuditLog,
  A2AMessage,
  InboxItem,
  StepStatus,
} from '../lib/demoApprovals'

const KIND_LABELS: Record<string, string> = {
  travel_application: '出差申请',
  expense: '费用报销',
  travel_advance: '差旅请款',
  advance: '差旅请款',
  expense_claim: '日常费用报销/请款',
  reimbursement: '费用报销',
  payment: '采购/非采购付款',
  fund_transfer: '资金调拨',
  meeting_application: '会议申请',
  meeting: '会议申请',
  seal_use: '财务印鉴使用',
  document_lost: '票据丢失/无据支出',
  training_application: '培训申请',
  training: '培训申请',
  onboarding_contract: '入职/合同签署',
  onboarding: '入职/合同签署',
  offboarding_handover: '离职交接',
  offboarding: '离职交接',
}

export function approvalKindLabel(kind: string, title = ''): string {
  if (kind === 'expense' && /差旅|出差/.test(title)) return '差旅费用报销'
  if (kind === 'meeting_application' && /会议/.test(title)) return '会议申请'
  return KIND_LABELS[kind] || kind || '审批申请'
}

export function requiredAttachmentsFor(kind: string, title = ''): string[] {
  const k = String(kind || '').toLowerCase()
  if (k === 'travel_application') return ['出差申请单']
  if (k === 'expense') return /差旅|出差/.test(title) ? ['差旅费用报销单', '发票/行程单'] : ['报销单', '发票']
  if (k === 'travel_advance' || k === 'advance') return ['请款单', '出差申请单']
  if (k === 'expense_claim') return ['报销单', '发票']
  if (k === 'payment') return ['付款申请单', '合同/发票']
  if (k === 'fund_transfer') return ['调拨申请单']
  if (k === 'meeting_application' || k === 'meeting') return ['会议申请表']
  if (k === 'seal_use') return ['用印申请单']
  if (k === 'document_lost') return ['无据支出审批单', '情况说明']
  if (k === 'training_application' || k === 'training') return ['培训通知']
  if (k === 'onboarding_contract' || k === 'onboarding') return ['合同/协议文本', '入职审批单']
  if (k === 'offboarding_handover' || k === 'offboarding') return ['离职交接单', '保密确认书', '权限回收清单']
  return []
}

function mapBasis(raw: unknown): ApprovalBasis[] {
  if (!Array.isArray(raw)) return []
  return raw
    .filter((item): item is Record<string, unknown> => Boolean(item) && typeof item === 'object')
    .map((item) => ({
      doc: String(item.doc || item.title || '真实制度'),
      clause: String(item.clause || item.chunkId || '原文'),
      quote: String(item.quote || ''),
    }))
}

function mapSteps(raw: unknown): ApprovalStep[] {
  if (!Array.isArray(raw)) return []
  return raw.map((item) => {
    const s = item as Record<string, unknown>
    return {
      seq: Number(s.seq || 0),
      approverUid: String(s.approverUid || ''),
      approverName: String(s.approverName || s.approverUid || ''),
      roleLabel: String(s.roleLabel || '审批人'),
      status: String(s.status || 'pending') as StepStatus,
      comment: s.comment ? String(s.comment) : undefined,
      decidedAt: s.decidedAt ? String(s.decidedAt) : undefined,
    }
  })
}

export function mapApprovalDetail(raw: Record<string, unknown>): ApprovalRecord {
  const kind = String(raw.kind || '')
  const title = String(raw.title || '')
  const steps = mapSteps(raw.steps)
  const status = String(raw.status || 'draft') as ApprovalStatus
  const pending = steps.find((step) => step.status === 'pending')
  const maxSeq = steps.reduce((max, step) => Math.max(max, step.seq), 0)
  const currentSeq = pending?.seq ?? (status === 'submitted' ? maxSeq + 1 : undefined)
  const linkId = raw.linkRequestId ? String(raw.linkRequestId) : ''
  const eventsRaw = Array.isArray(raw.events) ? raw.events : []
  return {
    id: String(raw.id || ''),
    kind,
    kindName: approvalKindLabel(kind, title),
    title,
    applicantUid: String(raw.applicantUid || ''),
    applicantName: String(raw.applicantName || raw.applicantUid || ''),
    applicantDept: String(raw.applicantDept || ''),
    amount: raw.amount == null ? undefined : Number(raw.amount),
    status,
    currentSeq: currentSeq || undefined,
    fields: (raw.fields && typeof raw.fields === 'object' ? raw.fields : {}) as Record<string, string | number>,
    basis: mapBasis(raw.basis),
    steps,
    attachments: Array.isArray(raw.attachments)
      ? raw.attachments.map((item, idx) => {
          const a = item as Record<string, unknown>
          return {
            id: String(a.id || `att-${idx}`),
            name: String(a.name || '附件'),
            kind: a.kind ? String(a.kind) : '附件',
            addedBy: a.addedBy ? String(a.addedBy) : undefined,
            addedAt: a.addedAt ? String(a.addedAt) : undefined,
          }
        })
      : [],
    requiredAttachments: Array.isArray(raw.requiredAttachments)
      ? raw.requiredAttachments.map((x) => String(x))
      : requiredAttachmentsFor(kind, title),
    links: linkId ? [{ type: 'related', requestId: linkId }] : [],
    events: eventsRaw.map((item) => {
      const e = item as Record<string, unknown>
      return {
        at: String(e.at || ''),
        actor: String(e.actor || ''),
        action: String(e.action || ''),
        detail: e.detail ? String(e.detail) : undefined,
      }
    }),
    createdAt: String(raw.createdAt || ''),
    submittedAt: raw.submittedAt ? String(raw.submittedAt) : undefined,
    finishedAt: raw.finishedAt ? String(raw.finishedAt) : undefined,
  }
}

function mapInbox(raw: unknown): InboxItem[] {
  const items = (raw as { items?: unknown[] } | null)?.items
  if (!Array.isArray(items)) return []
  return items.map((item) => {
    const r = item as Record<string, unknown>
    return {
      id: String(r.id ?? ''),
      toUid: '',
      fromUid: r.fromUid ? String(r.fromUid) : undefined,
      kind: r.kind === 'approval' ? 'approval' : 'notice',
      refKind: String(r.refKind || 'approval_request'),
      refId: String(r.refId || ''),
      title: String(r.title || ''),
      body: String(r.body || ''),
      status: r.status === 'done' ? 'done' : r.status === 'read' ? 'read' : 'new',
      createdAt: String(r.createdAt || ''),
    }
  })
}

export interface RealWorkspaceData {
  approvals: ApprovalRecord[]
  inbox: InboxItem[]
  audit: AuditLog[]
  a2a: A2AMessage[]
}

export async function fetchRealApprovalWorkspace(canAudit: boolean): Promise<RealWorkspaceData> {
  const [meRes, inboxRes, mineRes, todoRes, doneRes] = await Promise.all([
    apiFetch<{ uid?: string; inboxNew?: number }>('/api/agent/me'),
    apiFetch<{ items?: unknown[] }>('/api/agent/inbox?status=all'),
    apiFetch<{ items?: { id: string }[] }>('/api/approvals?box=mine'),
    apiFetch<{ items?: { id: string }[] }>('/api/approvals?box=todo'),
    apiFetch<{ items?: { id: string }[] }>('/api/approvals?box=done'),
  ])
  let allIds: string[] = []
  if (canAudit) {
    try {
      const allRes = await apiFetch<{ items?: { id: string }[] }>('/api/approvals?box=all')
      allIds = (allRes.items || []).map((item) => item.id)
    } catch {
      allIds = []
    }
  }
  const ids = Array.from(
    new Set([
      ...(mineRes.items || []).map((item) => item.id),
      ...(todoRes.items || []).map((item) => item.id),
      ...(doneRes.items || []).map((item) => item.id),
      ...allIds,
    ]),
  )
  const details = await Promise.all(
    ids.map((id) => apiFetch<Record<string, unknown>>(`/api/approvals/${encodeURIComponent(id)}`).catch(() => null)),
  )
  const approvals = details.filter((item): item is Record<string, unknown> => Boolean(item)).map(mapApprovalDetail)
  const inbox = mapInbox(inboxRes)
  const uid = String(meRes.uid || '')
  const mappedInbox = inbox.map((item) => ({ ...item, toUid: uid }))

  let audit: AuditLog[] = []
  let a2a: A2AMessage[] = []
  if (canAudit) {
    try {
      const gov = await apiFetch<{ audit?: unknown[]; a2a?: unknown[] }>('/api/audit?limit=100')
      if (Array.isArray(gov.audit)) {
        audit = gov.audit.map((item) => {
          const a = item as Record<string, unknown>
          return {
            id: String(a.id || ''),
            at: String(a.at || ''),
            actor: String(a.actor || ''),
            action: String(a.action || ''),
            target: String(a.target || ''),
            allowed: a.allowed !== false,
            reason: String(a.reason || ''),
          }
        })
      }
      if (Array.isArray(gov.a2a)) {
        a2a = gov.a2a.map((item) => {
          const m = item as Record<string, unknown>
          return {
            id: String(m.id || ''),
            from: String(m.from || ''),
            to: String(m.to || ''),
            intent: String(m.intent || ''),
            summary: String(m.summary || ''),
            status: m.status === 'denied' ? 'denied' : 'delivered',
            createdAt: String(m.createdAt || m.at || ''),
          }
        })
      }
    } catch {
      // 老版本后端没有 /api/audit 时退回下方派生展示
    }
  }
  if (!audit.length || !a2a.length) for (const req of approvals) {
    if (!audit.length && (req.status === 'rejected' || req.status === 'approved')) {
      // 审计视角只暴露审批动作本身；A2A 从已送达任务模拟展示
      for (const step of req.steps) {
        if (step.status === 'approved' || step.status === 'rejected') {
          audit.push({
            id: `AU-${req.id}-${step.seq}`,
            at: step.decidedAt || req.submittedAt || req.createdAt,
            actor: step.approverName,
            action: 'approval.decide',
            target: req.id,
            allowed: true,
            reason: `${step.status === 'approved' ? '通过' : '驳回'}（${step.roleLabel}）`,
          })
        }
      }
    }
    const pending = req.steps.find((step) => step.seq === req.currentSeq && step.status === 'pending')
    if (!a2a.length && pending) {
      a2a.push({
        id: `M-${req.id}-${pending.seq}`,
        from: req.applicantName,
        to: pending.approverName,
        intent: 'approval.task',
        summary: `${req.id} 待 ${pending.approverName} 审批（${pending.roleLabel}）`,
        status: 'delivered',
        createdAt: req.submittedAt || req.createdAt,
      })
    }
  }
  return { approvals, inbox: mappedInbox, audit, a2a }
}

export async function postApprovalDecision(id: string, action: 'approve' | 'reject', comment: string) {
  return apiFetch<{ ok?: boolean; error?: string }>(`/api/approvals/${encodeURIComponent(id)}/decision`, {
    method: 'POST',
    body: JSON.stringify({ action, comment }),
  })
}

export async function postInboxAction(id: string, action: 'read' | 'done') {
  return apiFetch<{ ok?: boolean }>('/api/agent/inbox', {
    method: 'POST',
    body: JSON.stringify({ id: Number(id), action }),
  })
}

export async function postAttachment(id: string, name: string, kind?: string) {
  return apiFetch<{ ok?: boolean; error?: string; id?: number }>(
    `/api/approvals/${encodeURIComponent(id)}/attachments`,
    { method: 'POST', body: JSON.stringify({ name, kind: kind || '补充资料' }) },
  )
}

export async function postDraft(body: Record<string, unknown>) {
  return apiFetch<{ ok?: boolean; id?: string; error?: string }>('/api/approvals', {
    method: 'POST',
    body: JSON.stringify(body),
  })
}

export async function postDraftUpdate(
  id: string,
  fields: Record<string, string | number>,
  amount?: number | null,
) {
  const body: Record<string, unknown> = { fields }
  if (amount !== undefined) body.amount = amount
  return apiFetch<Record<string, unknown> & { error?: string }>(
    `/api/approvals/${encodeURIComponent(id)}/draft`,
    { method: 'POST', body: JSON.stringify(body) },
  )
}

export async function postSubmitted(id: string) {
  return apiFetch<{ ok?: boolean; error?: string }>(`/api/approvals/${encodeURIComponent(id)}/submit`, {
    method: 'POST',
    body: JSON.stringify({}),
  })
}

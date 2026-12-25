import { useCallback, useEffect, useState, useSyncExternalStore } from 'react'
import { DEMO_ACCOUNTS, REAL_ACCOUNTS, findDemoAccount } from './demoAccounts'
import { getToken } from '../api/client'
import {
  fetchRealApprovalWorkspace,
  postApprovalDecision,
  postAttachment,
  postInboxAction,
  type RealWorkspaceData,
} from '../api/approvals'

export type ApprovalStatus = 'draft' | 'submitted' | 'approved' | 'rejected' | 'cancelled'
export type StepStatus = 'pending' | 'approved' | 'rejected' | 'skipped'

export interface ApprovalStep {
  seq: number
  approverUid: string
  approverName: string
  roleLabel: string
  status: StepStatus
  comment?: string
  decidedAt?: string
}

export interface ApprovalAttachment {
  id: string
  name: string
  kind?: string
  addedBy?: string
  addedAt?: string
}

export interface ApprovalBasis {
  doc: string
  clause: string
  quote: string
}

export interface ApprovalRecord {
  id: string
  kind: string
  kindName: string
  title: string
  applicantUid: string
  applicantName: string
  applicantDept: string
  amount?: number
  status: ApprovalStatus
  currentSeq?: number
  fields: Record<string, string | number>
  basis: ApprovalBasis[]
  steps: ApprovalStep[]
  attachments: ApprovalAttachment[]
  requiredAttachments: string[]
  links: { type: string; requestId: string }[]
  events: { at: string; actor: string; action: string; detail?: string }[]
  createdAt: string
  submittedAt?: string
  finishedAt?: string
}

export interface InboxItem {
  id: string
  toUid: string
  fromUid?: string
  kind: 'approval' | 'notice'
  refKind: string
  refId: string
  title: string
  body: string
  status: 'new' | 'read' | 'done'
  createdAt: string
}

export interface A2AMessage {
  id: string
  from: string
  to: string
  intent: string
  summary: string
  status: 'delivered' | 'denied'
  createdAt: string
}

export interface AuditLog {
  id: string
  at: string
  actor: string
  action: string
  target: string
  allowed: boolean
  reason: string
}

export interface DemoApprovalStore {
  version: number
  approvals: ApprovalRecord[]
  inbox: InboxItem[]
  a2a: A2AMessage[]
  audit: AuditLog[]
}

const STORE_KEY = 'v5_demo_approvals_v1'
const STORE_VERSION = 2
const listeners = new Set<() => void>()
let memoryStore: DemoApprovalStore | null = null

function ts(day: string, time: string) {
  return `2026-12-${day}T${time}:00+08:00`
}

const NAME = Object.fromEntries(DEMO_ACCOUNTS.map((item) => [item.uid, item.name]))

function seedStore(): DemoApprovalStore {
  const du = findDemoAccount('tech_du')
  const gm = findDemoAccount('ceo_jiang')
  const yu = findDemoAccount('dev_yu')
  const hu = findDemoAccount('fin_hu')
  const wu = findDemoAccount('ops_wu')
  const pm = findDemoAccount('pm_xia')

  const approvals: ApprovalRecord[] = [
    {
      id: 'AP-20261224-0001',
      kind: 'travel_application',
      kindName: '出差申请',
      title: '出差申请 · 北京 · 客户现场交付',
      applicantUid: yu.uid,
      applicantName: yu.name,
      applicantDept: yu.dept,
      amount: 3000,
      status: 'submitted',
      currentSeq: 1,
      fields: {
        目的地: '北京',
        开始日期: '2026-12-25',
        结束日期: '2026-12-27',
        出差天数: 3,
        出差事由: '客户现场交付',
        预计费用: '3000 元',
      },
      basis: [
        {
          doc: '差旅费用管理办法',
          clause: '5.1.2',
          quote: '一般员工出差应经部门负责人审批同意，总经理进行审批。',
        },
        {
          doc: '差旅费用管理办法',
          clause: '6.7',
          quote: '员工出差应当提前通过公司线上审批系统提交出差申请，经审批同意后方可出差。',
        },
      ],
      steps: [
        { seq: 1, approverUid: du.uid, approverName: du.name, roleLabel: '部门负责人', status: 'pending' },
        { seq: 2, approverUid: gm.uid, approverName: gm.name, roleLabel: '总经理', status: 'pending' },
      ],
      attachments: [{ id: 'att-1', name: '出差申请单', kind: '系统生成', addedBy: yu.uid, addedAt: ts('24', '09:10') }],
      requiredAttachments: ['出差申请单'],
      links: [],
      events: [
        { at: ts('24', '09:10'), actor: yu.name, action: '创建草稿', detail: '生成出差申请草稿' },
        { at: ts('24', '09:12'), actor: yu.name, action: '提交申请', detail: '提交至技术部负责人审批' },
      ],
      createdAt: ts('24', '09:10'),
      submittedAt: ts('24', '09:12'),
    },
    {
      id: 'AP-20261224-0002',
      kind: 'travel_reimbursement',
      kindName: '差旅费用报销',
      title: '差旅费用报销 · 北京 3 天',
      applicantUid: yu.uid,
      applicantName: yu.name,
      applicantDept: yu.dept,
      amount: 2340,
      status: 'approved',
      currentSeq: 4,
      fields: {
        目的地: '北京',
        出差天数: 3,
        住宿费: '1500 元（上限 900，超标 600 自理）',
        城市间交通费: '1200 元',
        伙食补助: '150 元（50×3 天）',
        市内交通: '90 元（30×3 天）',
        '制度内可报合计': '2340 元',
      },
      basis: [
        {
          doc: '差旅费用管理办法',
          clause: '5.1.5',
          quote: '住宿费以住宿标准为上限凭票据实报销。一次出差不同地点的住宿费可按个人住宿费总额标准控制。超过标准部分自行承担。',
        },
        {
          doc: '差旅费用管理办法',
          clause: '5.1.6',
          quote: '出差人员的伙食补助费、市内交通费，按出差自然（日历）天数计算，实行定额包干使用，不再凭票报销相关费用。',
        },
        {
          doc: '费用报销管理办法',
          clause: '4.5(2)',
          quote: '资金审批：单笔请款金额1000元以下的，由财务管理部门负责人审批；1000元以上（含1000元）的，由财务管理部门负责人、总经理逐级审批。',
        },
      ],
      steps: [
        { seq: 1, approverUid: du.uid, approverName: du.name, roleLabel: '部门负责人（业务审批）', status: 'approved', comment: '同意', decidedAt: ts('24', '14:20') },
        { seq: 2, approverUid: gm.uid, approverName: gm.name, roleLabel: '总经理（业务审批）', status: 'approved', comment: '同意', decidedAt: ts('24', '15:00') },
        { seq: 3, approverUid: hu.uid, approverName: hu.name, roleLabel: '财务负责人（资金审批）', status: 'approved', comment: '票据齐全', decidedAt: ts('24', '15:30') },
        { seq: 4, approverUid: gm.uid, approverName: gm.name, roleLabel: '总经理（资金审批·金额≥1000元）', status: 'approved', comment: '同意支付', decidedAt: ts('24', '16:00') },
      ],
      attachments: [
        { id: 'att-2', name: '差旅费用报销单', kind: '报销单', addedBy: yu.uid, addedAt: ts('23', '18:00') },
        { id: 'att-3', name: '高铁票发票', kind: '发票', addedBy: yu.uid, addedAt: ts('23', '18:01') },
        { id: 'att-4', name: '酒店住宿发票', kind: '发票', addedBy: yu.uid, addedAt: ts('23', '18:02') },
      ],
      requiredAttachments: ['差旅费用报销单', '发票/行程单'],
      links: [{ type: 'reimbursement_for_travel', requestId: 'AP-20261224-0001' }],
      events: [
        { at: ts('23', '18:10'), actor: yu.name, action: '提交申请', detail: '关联出差申请 AP-20261224-0001' },
        { at: ts('24', '14:20'), actor: du.name, action: '通过', detail: '业务审批通过' },
        { at: ts('24', '15:00'), actor: gm.name, action: '通过', detail: '业务审批通过' },
        { at: ts('24', '15:30'), actor: hu.name, action: '通过', detail: '资金审批通过' },
        { at: ts('24', '16:00'), actor: gm.name, action: '通过', detail: '资金审批通过，申请通过' },
      ],
      createdAt: ts('23', '18:00'),
      submittedAt: ts('23', '18:10'),
      finishedAt: ts('24', '16:00'),
    },
    {
      id: 'AP-20261224-0003',
      kind: 'meeting_application',
      kindName: '会议申请',
      title: '会议申请 · 年度产品评审会',
      applicantUid: pm.uid,
      applicantName: pm.name,
      applicantDept: pm.dept,
      amount: 600,
      status: 'submitted',
      currentSeq: 1,
      fields: {
        会议名称: '年度产品评审会',
        会议日期: '2026-12-31',
        会议天数: 1,
        会议地点: '会议室 A',
        参会人数: 3,
        费用预算: '600 元（200 元/人/天）',
        会议主题: '年度产品规划评审',
      },
      basis: [
        {
          doc: '费用报销管理办法',
          clause: '5.3.2',
          quote: '会议费标准为每人每天200元以内（不含参加会议人员的住宿费和城市间交通费）。',
        },
        {
          doc: '费用报销管理办法',
          clause: '附件1',
          quote: '本表用于会议室及会议资源的申请与审批，请于会议召开前 3 个工作日提交人事部门。',
        },
      ],
      steps: [
        { seq: 1, approverUid: wu.uid, approverName: wu.name, roleLabel: '部门负责人', status: 'pending' },
        { seq: 2, approverUid: hu.uid, approverName: hu.name, roleLabel: '人事部门 / 财务审核', status: 'pending' },
        { seq: 3, approverUid: gm.uid, approverName: gm.name, roleLabel: '公司领导（总经理）审批', status: 'pending' },
      ],
      attachments: [{ id: 'att-5', name: '会议申请表', kind: '申请表', addedBy: pm.uid, addedAt: ts('24', '10:00') }],
      requiredAttachments: ['会议申请表'],
      links: [],
      events: [
        { at: ts('24', '10:02'), actor: pm.name, action: '提交申请', detail: '提交至运营部负责人审批' },
      ],
      createdAt: ts('24', '10:00'),
      submittedAt: ts('24', '10:02'),
    },
    {
      id: 'AP-20261224-0004',
      kind: 'fund_transfer',
      kindName: '资金调拨',
      title: '资金调拨 · 50,000 元',
      applicantUid: hu.uid,
      applicantName: hu.name,
      applicantDept: hu.dept,
      amount: 50000,
      status: 'submitted',
      currentSeq: 1,
      fields: {
        调拨金额: '50,000 元',
        转出账户: '基本户',
        转入账户: '一般户',
        用途: '季度资金安排',
      },
      basis: [
        {
          doc: '资金支付管理办法',
          clause: '5.1',
          quote: '10万元以下资金调拨由财务管理部门负责人审批；10 万元以上（含 10 万元）由财务管理部门负责人、总经理逐级审批。',
        },
      ],
      steps: [
        {
          seq: 1,
          approverUid: gm.uid,
          approverName: gm.name,
          roleLabel: '总经理（财务负责人自审回避后升级）',
          status: 'pending',
        },
      ],
      attachments: [],
      requiredAttachments: ['调拨申请单'],
      links: [],
      events: [
        { at: ts('24', '11:00'), actor: hu.name, action: '提交申请', detail: '申请人即财务负责人，自动跳过后升级总经理' },
      ],
      createdAt: ts('24', '10:58'),
      submittedAt: ts('24', '11:00'),
    },
  ]

  const inbox: InboxItem[] = [
    {
      id: 'IN-0001',
      toUid: du.uid,
      fromUid: yu.uid,
      kind: 'approval',
      refKind: 'approval_request',
      refId: 'AP-20261224-0001',
      title: '待审批 · 出差申请 · 北京 · 客户现场交付',
      body: '余工程师（技术部）提交的出差申请需要您审批（部门负责人，第 1 步）',
      status: 'new',
      createdAt: ts('24', '09:12'),
    },
    {
      id: 'IN-0002',
      toUid: gm.uid,
      fromUid: hu.uid,
      kind: 'approval',
      refKind: 'approval_request',
      refId: 'AP-20261224-0004',
      title: '待审批 · 资金调拨 · 50,000 元',
      body: '胡部长提交的资金调拨需要您审批（财务负责人自审回避后升级，第 1 步）',
      status: 'new',
      createdAt: ts('24', '11:00'),
    },
    {
      id: 'IN-0003',
      toUid: wu.uid,
      fromUid: pm.uid,
      kind: 'approval',
      refKind: 'approval_request',
      refId: 'AP-20261224-0003',
      title: '待审批 · 会议申请 · 年度产品评审会',
      body: '夏产品经理（运营部）提交的会议申请需要您审批（部门负责人，第 1 步）',
      status: 'new',
      createdAt: ts('24', '10:02'),
    },
    {
      id: 'IN-0004',
      toUid: yu.uid,
      fromUid: gm.uid,
      kind: 'notice',
      refKind: 'approval_request',
      refId: 'AP-20261224-0002',
      title: '审批通过 · 差旅费用报销 · 北京 3 天',
      body: '您提交的差旅费用报销已全部审批通过，制度内可报 2340 元（住宿超标 600 元自理）。',
      status: 'new',
      createdAt: ts('24', '16:00'),
    },
    {
      id: 'IN-0005',
      toUid: hu.uid,
      fromUid: undefined,
      kind: 'notice',
      refKind: 'approval_request',
      refId: 'AP-20261224-0002',
      title: '已办结 · 差旅费用报销',
      body: '余工程师的差旅费用报销已终审通过，关联出差申请 AP-20261224-0001。',
      status: 'read',
      createdAt: ts('24', '16:01'),
    },
  ]

  const a2a: A2AMessage[] = [
    { id: 'M-001', from: yu.uid, to: du.uid, intent: 'approval.task', summary: '出差申请 AP-20261224-0001 待部门负责人审批', status: 'delivered', createdAt: ts('24', '09:12') },
    { id: 'M-002', from: pm.uid, to: wu.uid, intent: 'approval.task', summary: '会议申请 AP-20261224-0003 待部门负责人审批', status: 'delivered', createdAt: ts('24', '10:02') },
    { id: 'M-003', from: hu.uid, to: gm.uid, intent: 'approval.task', summary: '资金调拨 AP-20261224-0004 自审回避后升级总经理', status: 'delivered', createdAt: ts('24', '11:00') },
    { id: 'M-004', from: gm.uid, to: yu.uid, intent: 'approval.result', summary: '差旅费用报销 AP-20261224-0002 终审通过', status: 'delivered', createdAt: ts('24', '16:00') },
  ]

  const audit: AuditLog[] = [
    { id: 'AU-001', at: ts('24', '11:00'), actor: hu.name, action: 'approval.submit', target: 'AP-20261224-0004', allowed: true, reason: '财务负责人自审回避，升级总经理' },
    { id: 'AU-002', at: ts('24', '16:00'), actor: gm.name, action: 'approval.decide', target: 'AP-20261224-0002', allowed: true, reason: '终审通过' },
  ]

  return { version: STORE_VERSION, approvals, inbox, a2a, audit }
}

function loadRaw(): DemoApprovalStore {
  if (memoryStore) return memoryStore
  try {
    const raw = localStorage.getItem(STORE_KEY)
    if (raw) {
      const parsed = JSON.parse(raw) as DemoApprovalStore
      if (parsed && parsed.version === STORE_VERSION && Array.isArray(parsed.approvals)) {
        memoryStore = parsed
        return parsed
      }
    }
  } catch {
    // ignore
  }
  memoryStore = seedStore()
  persist()
  return memoryStore
}

export function resetDemoApprovals(): void {
  memoryStore = seedStore()
  persist()
  listeners.forEach((fn) => fn())
}

function reloadFromStorage(): void {
  memoryStore = null
  loadRaw()
  listeners.forEach((fn) => fn())
}

if (typeof window !== 'undefined') {
  window.addEventListener('storage', (event) => {
    if (event.key === STORE_KEY) reloadFromStorage()
  })
}

function persist() {
  if (!memoryStore) return
  try {
    localStorage.setItem(STORE_KEY, JSON.stringify(memoryStore))
  } catch {
    // ignore storage errors
  }
}

function emit(next: DemoApprovalStore) {
  memoryStore = next
  persist()
  listeners.forEach((fn) => fn())
}

export function subscribeDemoApprovals(fn: () => void): () => void {
  listeners.add(fn)
  return () => listeners.delete(fn)
}

export function getDemoApprovals(): DemoApprovalStore {
  return loadRaw()
}

export function useDemoApprovals(uid: string) {
  const localStore = useSyncExternalStore(subscribeDemoApprovals, getDemoApprovals, getDemoApprovals)
  const account = findDemoAccount(uid)
  const isReal = REAL_ACCOUNTS.some((item) => item.uid === uid)
  const [remote, setRemote] = useState<RealWorkspaceData | null>(null)

  useEffect(() => {
    const onStorage = (event: StorageEvent) => {
      if (event.key === STORE_KEY) reloadFromStorage()
    }
    window.addEventListener('storage', onStorage)
    return () => window.removeEventListener('storage', onStorage)
  }, [])

  const refreshRemote = useCallback(async () => {
    if (!isReal || !getToken()) return false
    try {
      const data = await fetchRealApprovalWorkspace(Boolean(account.canAudit))
      setRemote(data)
      return true
    } catch {
      return false
    }
  }, [isReal, account.canAudit])

  useEffect(() => {
    let alive = true
    setRemote(null)
    if (!isReal || !getToken()) return
    fetchRealApprovalWorkspace(Boolean(account.canAudit))
      .then((data) => {
        if (alive) setRemote(data)
      })
      .catch(() => {
        // 后端审批接口不可用时回退本地演示数据（mock/E2E）
      })
    return () => {
      alive = false
    }
  }, [uid, isReal, account.canAudit])

  const store: DemoApprovalStore = remote
    ? { version: localStore.version, approvals: remote.approvals, inbox: remote.inbox, a2a: remote.a2a, audit: remote.audit }
    : localStore
  const approvals = store.approvals
  const inbox = store.inbox.filter((item) => item.toUid === uid)
  const todo = approvals.filter(
    (item) =>
      item.status === 'submitted' &&
      item.steps.some((step) => step.seq === item.currentSeq && step.approverUid === uid && step.status === 'pending'),
  )
  const mine = approvals.filter((item) => item.applicantUid === uid)
  const done = approvals.filter((item) =>
    item.steps.some((step) => step.approverUid === uid && (step.status === 'approved' || step.status === 'rejected')),
  )
  const unread = inbox.filter((item) => item.status === 'new').length
  const noticeUnread = inbox.filter((item) => item.kind === 'notice' && item.status === 'new').length

  return {
    store,
    account,
    approvals,
    inbox,
    todo,
    mine,
    done,
    unread,
    noticeUnread,
    todoCount: todo.length,
    markInbox: async (id: string, action: 'read' | 'done') => {
      if (remote) {
        try {
          await postInboxAction(id, action)
          await refreshRemote()
          return
        } catch {
          // 失败时回退本地演示 store（mock 环境）
        }
      }
      markInbox(uid, id, action)
    },
    decide: async (id: string, action: 'approve' | 'reject', comment: string) => {
      if (remote) {
        try {
          const out = await postApprovalDecision(id, action, comment)
          if (out?.error) return { ok: false, message: String(out.error) }
          await refreshRemote()
          return { ok: true }
        } catch (err) {
          return { ok: false, message: err instanceof Error ? err.message : '审批操作失败' }
        }
      }
      return decideApproval(id, uid, action, comment)
    },
    addAttachment: async (id: string, name: string, kind?: string) => {
      if (remote) {
        try {
          const out = await postAttachment(id, name, kind)
          if (out?.error) return { ok: false, message: String(out.error) }
          await refreshRemote()
          return { ok: true }
        } catch (err) {
          return { ok: false, message: err instanceof Error ? err.message : '附件添加失败' }
        }
      }
      return addAttachment(id, uid, name, kind)
    },
  }
}

function nowLabel() {
  return new Date().toISOString()
}

export function markInbox(uid: string, id: string, action: 'read' | 'done') {
  const store = loadRaw()
  const inbox = store.inbox.map((item) => {
    if (item.id !== id || item.toUid !== uid) return item
    if (action === 'read') return { ...item, status: item.status === 'new' ? ('read' as const) : item.status }
    return { ...item, status: 'done' as const }
  })
  emit({ ...store, inbox })
}

export function decideApproval(
  id: string,
  actorUid: string,
  action: 'approve' | 'reject',
  comment: string,
): { ok: boolean; message?: string } {
  const store = loadRaw()
  const idx = store.approvals.findIndex((item) => item.id === id)
  if (idx < 0) return { ok: false, message: '申请不存在' }
  const req = store.approvals[idx]
  const actor = findDemoAccount(actorUid)
  if (req.status !== 'submitted') return { ok: false, message: '当前状态不可审批' }
  if (req.applicantUid === actorUid) return { ok: false, message: '申请人不能审批自己的申请' }
  const step = req.steps.find((item) => item.seq === req.currentSeq && item.status === 'pending')
  if (!step || step.approverUid !== actorUid) {
    return { ok: false, message: `当前应由 ${req.steps.find((s) => s.seq === req.currentSeq)?.approverName || '指定审批人'} 审批` }
  }
  const at = nowLabel()
  const steps = req.steps.map((item) =>
    item.seq === step.seq
      ? { ...item, status: action === 'approve' ? ('approved' as const) : ('rejected' as const), comment: comment || (action === 'approve' ? '同意' : '不同意'), decidedAt: at }
      : action === 'reject' && item.seq > step.seq && item.status === 'pending'
        ? { ...item, status: 'skipped' as const }
        : item,
  )
  const events = [
    ...req.events,
    { at, actor: actor.name, action: action === 'approve' ? '通过' : '驳回', detail: `${step.roleLabel}${comment ? `：${comment}` : ''}` },
  ]
  let status: ApprovalStatus = req.status
  let currentSeq = req.currentSeq
  let finishedAt = req.finishedAt
  const nextSteps = [...steps]
  const inbox = [...store.inbox]
  const a2a = [...store.a2a]
  const audit = [...store.audit]
  if (action === 'reject') {
    status = 'rejected'
    finishedAt = at
    inbox.unshift({
      id: `IN-${Date.now()}-R`,
      toUid: req.applicantUid,
      fromUid: actorUid,
      kind: 'notice',
      refKind: 'approval_request',
      refId: req.id,
      title: `审批驳回 · ${req.title}`,
      body: `您提交的申请已被 ${actor.name} 驳回${comment ? `：${comment}` : '。'}`,
      status: 'new',
      createdAt: at,
    })
    a2a.unshift({ id: `M-${Date.now()}`, from: actorUid, to: req.applicantUid, intent: 'approval.result', summary: `${req.id} 被驳回`, status: 'delivered', createdAt: at })
  } else {
    const next = nextSteps.find((item) => item.seq > step.seq && item.status === 'pending')
    if (next) {
      currentSeq = next.seq
      events.push({ at, actor: actor.name, action: '流转', detail: `流转至 ${next.approverName}（${next.roleLabel}）` })
      inbox.unshift({
        id: `IN-${Date.now()}-T`,
        toUid: next.approverUid,
        fromUid: actorUid,
        kind: 'approval',
        refKind: 'approval_request',
        refId: req.id,
        title: `待审批 · ${req.title}`,
        body: `${req.applicantName} 的申请需要您审批（${next.roleLabel}，第 ${next.seq} 步）`,
        status: 'new',
        createdAt: at,
      })
      a2a.unshift({ id: `M-${Date.now()}`, from: actorUid, to: next.approverUid, intent: 'approval.task', summary: `${req.id} 转交 ${next.approverName} 审批`, status: 'delivered', createdAt: at })
    } else {
      status = 'approved'
      finishedAt = at
      events.push({ at, actor: actor.name, action: '办结', detail: '全部审批通过' })
      inbox.unshift({
        id: `IN-${Date.now()}-A`,
        toUid: req.applicantUid,
        fromUid: actorUid,
        kind: 'notice',
        refKind: 'approval_request',
        refId: req.id,
        title: `审批通过 · ${req.title}`,
        body: `您提交的「${req.title}」已全部审批通过。`,
        status: 'new',
        createdAt: at,
      })
      a2a.unshift({ id: `M-${Date.now()}`, from: actorUid, to: req.applicantUid, intent: 'approval.result', summary: `${req.id} 终审通过`, status: 'delivered', createdAt: at })
    }
  }
  audit.unshift({
    id: `AU-${Date.now()}`,
    at,
    actor: actor.name,
    action: 'approval.decide',
    target: req.id,
    allowed: true,
    reason: action === 'approve' ? `通过（${step.roleLabel}）` : `驳回（${step.roleLabel}）`,
  })
  const updatedInbox = inbox.map((item) =>
    item.toUid === actorUid && item.refId === req.id && item.kind === 'approval'
      ? { ...item, status: 'done' as const }
      : item,
  )
  const nextApprovals = store.approvals.map((item, i) =>
    i === idx ? { ...req, steps: nextSteps, events, status, currentSeq, finishedAt } : item,
  )
  emit({ version: store.version, approvals: nextApprovals, inbox: updatedInbox, a2a, audit })
  return { ok: true }
}

export function addAttachment(id: string, actorUid: string, name: string, kind?: string) {
  const store = loadRaw()
  const clean = name.trim()
  if (!clean) return { ok: false, message: '请选择文件或填写资料名称' }
  const req = store.approvals.find((item) => item.id === id)
  if (!req) return { ok: false, message: '申请不存在' }
  if (req.applicantUid !== actorUid) return { ok: false, message: '仅申请人可以补充申请资料' }
  if (req.status !== 'draft' && req.status !== 'submitted') return { ok: false, message: '当前状态不能补充资料' }
  const actor = findDemoAccount(actorUid)
  const at = nowLabel()
  const approvals = store.approvals.map((item) => {
    if (item.id !== id) return item
    return {
      ...item,
      attachments: [
        ...item.attachments,
        { id: `att-${Date.now()}`, name: clean, kind: kind || '补充资料', addedBy: actorUid, addedAt: at },
      ],
      events: [...item.events, { at, actor: actor.name, action: '补充附件', detail: clean }],
    }
  })
  emit({ ...store, approvals })
  return { ok: true }
}

export function missingAttachments(req: ApprovalRecord): string[] {
  const names = req.attachments.map((item) => item.name).join(' ')
  return req.requiredAttachments.filter((reqName) => {
    const alts = reqName.split('/')
    return !alts.some((alt) => names.includes(alt.trim()))
  })
}

export function findApprovalLabel(uid: string): string {
  return NAME[uid] || uid
}

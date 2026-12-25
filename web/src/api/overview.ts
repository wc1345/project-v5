import { apiFetch } from './client'

export interface ApprovalStats {
  box: string
  scope: string
  total: number
  pending: number
  draft: number
  approved: number
  rejected: number
  cancelled: number
  approvalRate: number
  avgHours: number
  totalAmount: number
  todoCount: number
  mineCount: number
  byStatus: { status: string; label: string; count: number }[]
  byKind: { kind: string; label: string; count: number }[]
  byDept: { dept: string; count: number }[]
  recent: {
    id: string
    kind: string
    kindName?: string
    title: string
    status: string
    statusLabel?: string
    amount?: number | null
    applicantName?: string
    applicantDept?: string
    currentApprover?: string | null
    createdAt?: string
  }[]
}

export interface RealOverview {
  domain: 'real'
  org: {
    totalEmployees: number
    activeEmployees: number
    departments: { name: string; count: number; head: string }[]
    positions: { name: string; count: number }[]
  }
  policies: {
    documents: number
    chunks: number
    categories: { category: string; docs: number; chunks: number }[]
  }
  approvals: ApprovalStats
}

export function fetchRealOverview(): Promise<RealOverview> {
  return apiFetch<RealOverview>('/api/real/overview')
}

export function fetchApprovalStats(box = ''): Promise<ApprovalStats> {
  const qs = box ? `?box=${encodeURIComponent(box)}` : ''
  return apiFetch<ApprovalStats>(`/api/approvals/stats${qs}`)
}

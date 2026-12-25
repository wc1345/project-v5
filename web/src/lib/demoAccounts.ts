import type { Role } from '../api/types'

export type DataDomain = 'real' | 'synthetic'

export interface DemoAccount {
  uid: string
  name: string
  role: Role
  roleLabel: string
  dept: string
  position: string
  hint: string
  domain: DataDomain
  canAudit?: boolean
  canDecide?: boolean
}

/**
 * 双数据域演示账号：
 *  - real：真实企业 8 个岗位代表账号（默认优先；登录名=uid，演示密码 Demo12345）
 *  - synthetic：旧模拟数据问答账号（兼容；仅用于模拟数据问答，不含审批）
 * 真实企业底层组织仍保留 17 人，仅这 8 个岗位代表开登录账号。
 */
export const DEMO_ACCOUNTS: DemoAccount[] = [
  {
    uid: 'ceo_jiang',
    name: '蒋总',
    role: 'boss',
    roleLabel: '总经理 / CEO',
    dept: '总经办',
    position: '执行董事 / 总经理',
    hint: '真实企业 · 终审、全局视图、审计与 A2A',
    domain: 'real',
    canAudit: true,
    canDecide: true,
  },
  {
    uid: 'tech_du',
    name: '杜部长',
    role: 'rd',
    roleLabel: '技术部部长 / 监事',
    dept: '技术部',
    position: '部长 / 监事',
    hint: '真实企业 · 技术部审批、监事只读监督',
    domain: 'real',
    canAudit: true,
    canDecide: true,
  },
  {
    uid: 'dev_yu',
    name: '余工程师',
    role: 'rd',
    roleLabel: '技术部工程师',
    dept: '技术部',
    position: 'AI 应用开发工程师（代表）',
    hint: '真实企业 · 发起出差/报销等申请',
    domain: 'real',
  },
  {
    uid: 'fin_hu',
    name: '胡部长',
    role: 'admin',
    roleLabel: '财务部 / 人事部部长',
    dept: '财务部、人事部',
    position: '部长 / 法人',
    hint: '真实企业 · 财务、人事审批；资金调拨发起',
    domain: 'real',
    canDecide: true,
  },
  {
    uid: 'ops_wu',
    name: '吴部长',
    role: 'sales',
    roleLabel: '运营部部长',
    dept: '运营部',
    position: '部长',
    hint: '真实企业 · 运营部审批',
    domain: 'real',
    canDecide: true,
  },
  {
    uid: 'pm_xia',
    name: '夏经理',
    role: 'sales',
    roleLabel: '运营部产品经理',
    dept: '运营部',
    position: '产品经理（代表）',
    hint: '真实企业 · 发起会议申请等',
    domain: 'real',
  },
  {
    uid: 'sci_hu',
    name: '胡首席',
    role: 'boss',
    roleLabel: '总经办首席科学家',
    dept: '总经办',
    position: '首席科学家',
    hint: '真实企业 · 权限与总经理蒋总一致（全局审批可见、审计/A2A、制度与资料）',
    domain: 'real',
    canAudit: true,
    canDecide: true,
  },
  {
    uid: 'adv_tian',
    name: '田顾问',
    role: 'rd',
    roleLabel: '总经办技术顾问',
    dept: '总经办',
    position: '技术顾问',
    hint: '真实企业 · 顾问权限：可查看真实制度/组织资料与制度检索，不参与出差等审批链',
    domain: 'real',
  },
  {
    uid: 'demo_boss',
    name: '孟霖（老板）',
    role: 'boss',
    roleLabel: '模拟企业老板',
    dept: '总经办',
    position: '老板 / superadmin',
    hint: '模拟数据问答（兼容）· 仅用于模拟公司数据问答，不含审批',
    domain: 'synthetic',
  },
  {
    uid: 'demo_sales',
    name: '朱洋（销售）',
    role: 'sales',
    roleLabel: '销售部',
    dept: '销售部',
    position: '销售',
    hint: '模拟数据问答（兼容）· 仅用于模拟公司数据问答',
    domain: 'synthetic',
  },
  {
    uid: 'demo_hr',
    name: '钟亮（人事行政）',
    role: 'admin',
    roleLabel: '人事行政部',
    dept: '人事行政部',
    position: '人事行政',
    hint: '模拟数据问答（兼容）· 仅用于模拟公司数据问答',
    domain: 'synthetic',
  },
  {
    uid: 'demo_rd',
    name: '研发演示（研发）',
    role: 'rd',
    roleLabel: '研发部',
    dept: '研发部',
    position: '研发',
    hint: '模拟数据问答（兼容）· 仅用于模拟公司数据问答',
    domain: 'synthetic',
  },
]

export const REAL_ACCOUNTS = DEMO_ACCOUNTS.filter((item) => item.domain === 'real')
export const SYNTHETIC_ACCOUNTS = DEMO_ACCOUNTS.filter((item) => item.domain === 'synthetic')

export const DEFAULT_REAL_ACCOUNT_UID = 'dev_yu'

export const DEFAULT_ACCOUNT_BY_ROLE: Partial<Record<Role, string>> = {
  boss: 'ceo_jiang',
  rd: 'dev_yu',
  admin: 'fin_hu',
  sales: 'ops_wu',
}

export function findDemoAccount(uid: string): DemoAccount {
  return DEMO_ACCOUNTS.find((item) => item.uid === uid) || DEMO_ACCOUNTS[0]
}

export function findAccountByLogin(username: string, role?: Role): DemoAccount | undefined {
  const key = (username || '').trim()
  if (!key) return undefined
  const direct = DEMO_ACCOUNTS.find((item) => item.uid === key || item.name === key)
  if (direct) return direct
  if (role) return DEMO_ACCOUNTS.find((item) => item.uid === DEFAULT_ACCOUNT_BY_ROLE[role])
  return undefined
}

const KEY_PREFIX = 'v5_demo_account_uid:'

export function loadDemoAccountUid(username: string): string {
  try {
    return localStorage.getItem(KEY_PREFIX + username) || ''
  } catch {
    return ''
  }
}

export function saveDemoAccountUid(username: string, uid: string): void {
  try {
    localStorage.setItem(KEY_PREFIX + username, uid)
  } catch {
    // ignore storage errors
  }
}

export const REQUEST_MENU: { kind: string; label: string; prompt: string }[] = [
  {
    kind: 'travel_application',
    label: '出差申请',
    prompt: '我要去北京出差3天，事由是客户现场交付，预计费用3000元',
  },
  {
    kind: 'expense',
    label: '差旅报销',
    prompt: '帮我办差旅费报销：上周去北京出差3天，住了2晚住宿花了1500元，高铁往返1200元，出差申请已批。',
  },
  {
    kind: 'travel_advance',
    label: '差旅请款',
    prompt: '差旅请款：去北京出差3天，请款金额2000元，用途：客户现场交付，出差申请已批',
  },
  {
    kind: 'expense_claim',
    label: '日常费用报销/请款',
    prompt: '费用报销：办公费，金额500元，事由：购买办公用品',
  },
  {
    kind: 'payment',
    label: '采购/非采购付款',
    prompt: '付款申请：金额5000元，收款方：某供应商，用途：采购服务器配件，有合同',
  },
  {
    kind: 'fund_transfer',
    label: '资金调拨',
    prompt: '资金调拨：金额50000元，转出账户基本户，转入账户一般户，用途：资金安排',
  },
  {
    kind: 'meeting_application',
    label: '会议申请',
    prompt: '会议申请：产品评审会，2026-12-31，3人，预算600元，地点会议室A',
  },
  {
    kind: 'seal_use',
    label: '财务印鉴使用',
    prompt: '用印申请：财务专用章，事由：银行询证函，带离办公场所',
  },
  {
    kind: 'document_lost',
    label: '票据丢失/无据支出',
    prompt: '票据丢失：车票，金额200元，原因：途中遗失',
  },
  {
    kind: 'training_application',
    label: '培训申请',
    prompt: '培训申请：AI安全培训，2026-12-30，3天，费用2000元，目的：提升安全能力，已签批',
  },
  {
    kind: 'onboarding_contract',
    label: '入职/合同签署',
    prompt: '入职审批：合同签署，候选人：新员工，岗位：AI应用开发工程师，劳动合同，2027-01-05',
  },
  {
    kind: 'offboarding_handover',
    label: '离职交接',
    prompt: '离职交接：员工：技术部同事，最后工作日2027-01-15，交接完成，已签保密确认书，权限：代码仓库/VPN',
  },
]

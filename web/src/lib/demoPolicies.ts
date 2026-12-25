export interface PolicyHit {
  doc: string
  clause: string
  quote: string
  source?: string
  score?: number
}

/** 真实制度原文摘录（已脱敏）；后端 /api/policies/search 未接入时的本地兜底。 */
const POLICY_ENTRIES: (PolicyHit & { keywords: string[] })[] = [
  {
    doc: '差旅费用管理办法',
    clause: '5.1.5',
    quote: '住宿费以住宿标准为上限凭票据实报销。一次出差不同地点的住宿费可按个人住宿费总额标准控制。超过标准部分自行承担。',
    keywords: ['住宿', '住宿费', '酒店', '标准', '超标', '差旅', '出差'],
  },
  {
    doc: '差旅费用管理办法',
    clause: '5.1.6',
    quote: '出差人员的伙食补助费、市内交通费，按出差自然（日历）天数计算，实行定额包干使用，不再凭票报销相关费用。',
    keywords: ['伙食', '补助', '餐补', '市内交通', '差旅', '出差'],
  },
  {
    doc: '差旅费用管理办法',
    clause: '5.1.2',
    quote: '一般员工出差应经部门负责人审批同意，总经理进行审批。',
    keywords: ['出差', '审批', '流程', '申请', '部门负责人', '总经理'],
  },
  {
    doc: '差旅费用管理办法',
    clause: '6.7',
    quote: '员工出差应当提前通过公司线上审批系统提交出差申请，经审批同意后方可出差。未按规定完成线上审批或审批未通过的出差事项，所产生的差旅费不予报销。',
    keywords: ['出差', '申请', '审批', '未批', '不予报销'],
  },
  {
    doc: '费用报销管理办法',
    clause: '4.5(1)',
    quote: '差旅费个人单次请款不得超过3,000元；其他费用(不含业务招待费)请款单笔（次）金额1000元以内的，业务审批由部门负责人审批。单笔（次）金额1000元(含1000元)及以上，业务审批由部门负责人、公司总经理逐级审批。',
    keywords: ['请款', '差旅', '上限', '3000', '1000', '备用金'],
  },
  {
    doc: '资金支付管理办法',
    clause: '5.1',
    quote: '10万元以下资金调拨由财务管理部门负责人审批；10 万元以上（含 10 万元）由财务管理部门负责人、总经理逐级审批。',
    keywords: ['资金', '调拨', '审批', '10万', '划转'],
  },
  {
    doc: '费用报销管理办法',
    clause: '4.2',
    quote: '日常费用报销的审批应遵循先业务审批、后财务审批的原则。',
    keywords: ['报销', '审批', '业务', '财务', '费用'],
  },
]

export function demoPolicySearch(query: string, limit = 3): PolicyHit[] {
  const q = (query || '').trim().toLowerCase()
  if (!q) return []
  const scored = POLICY_ENTRIES.map((item) => {
    let score = 0
    const hay = `${item.doc} ${item.clause} ${item.quote}`.toLowerCase()
    for (const kw of item.keywords) {
      if (q.includes(kw.toLowerCase()) || kw.toLowerCase().includes(q)) score += 3
    }
    for (let size = 2; size <= 4; size += 1) {
      for (let i = 0; i <= q.length - size; i += 1) {
        const gram = q.slice(i, i + size)
        if (hay.includes(gram)) score += size - 1
      }
    }
    return { ...item, score }
  })
    .filter((item) => item.score > 0)
    .sort((a, b) => b.score - a.score)
  return scored.slice(0, limit).map(({ keywords: _keywords, ...hit }) => ({
    ...hit,
    source: '真实制度（脱敏公开片段）',
  }))
}

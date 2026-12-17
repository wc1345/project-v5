const ROLE_META = {
  boss: { display: '老板 · 王总', roleLabel: '老板' },
  sales: { display: '销售 · 张经理', roleLabel: '销售' },
  rd: { display: '研发 · 李工', roleLabel: '研发' },
  admin: { display: '行政 · 刘主管', roleLabel: '行政' },
}

export const USERS = Object.fromEntries(
  Object.entries(ROLE_META).map(([role, meta]) => [
    role,
    {
      username: role,
      password: 'demo',
      role,
      ...meta,
    },
  ]),
)

const CITATION_LIBRARY = {
  revenue: [
    {
      id: 'c1',
      title: '月度营收（合并口径）',
      source: 'revenue_monthly',
      snippet:
        '2026-07 至 2026-09 合计营收 4,964.5 万元；2026 Q2 合计 4,168.2 万元，环比 +19.1%。',
      rows: 23,
      effectiveDate: '2026-09-30',
      kind: 'table',
    },
    {
      id: 'c2',
      title: '分线营收明细',
      source: 'revenue_detail',
      snippet:
        '解决方案 1,886.5 万元、GPU 算力 1,588.7 万元、大模型 API 744.7 万元、Agent 平台 496.4 万元。',
      rows: 1957,
      effectiveDate: '2026-09-30',
      kind: 'table',
    },
    {
      id: 'c3',
      title: '成本与毛利口径',
      source: 'cost_record',
      snippet:
        '毛利率按（营收 − 人力/GPU/交付/市场等成本）/ 营收 计算；Q3 合并毛利率 34.2%。',
      rows: 23,
      effectiveDate: '2026-09-30',
      kind: 'metric',
    },
  ],
  customers: [
    {
      id: 'c1',
      title: '客户主数据',
      source: 'customer',
      snippet: '客户 60 家；覆盖 12 个一级行业、7 个区域；含合作状态与等级。',
      rows: 60,
      effectiveDate: '2026-11-30',
      kind: 'table',
    },
    {
      id: 'c2',
      title: '客户维度营收',
      source: 'revenue_detail',
      snippet: '2026 年累计营收 16,671.2 万元；Top 5 客户合计 7,194.3 万元，占 43.2%。',
      rows: 1957,
      effectiveDate: '2026-11-30',
      kind: 'table',
    },
    {
      id: 'c3',
      title: '合同覆盖',
      source: 'contract',
      snippet: '147 份合同；执行中 27 份、生效 2 份；客户与合同按 customer_id 关联。',
      rows: 147,
      effectiveDate: '2026-11-30',
      kind: 'table',
    },
  ],
  org: [
    {
      id: 'c1',
      title: '员工名册',
      source: 'employee',
      snippet: '名册 150 人，在职 148 人；含 department、team_id、manager_id、level。',
      rows: 150,
      effectiveDate: '2026-11-30',
      kind: 'table',
    },
    {
      id: 'c2',
      title: '部门编制',
      source: 'department',
      snippet: '12 个部门，编制合计 148，与在职名册一致。',
      rows: 12,
      effectiveDate: '2026-11-30',
      kind: 'table',
    },
    {
      id: 'c3',
      title: '小组与汇报关系',
      source: 'team',
      snippet: '23 个小组、23 名组长；122 人入组，28 人为部门负责人/职能人员。',
      rows: 23,
      effectiveDate: '2026-11-30',
      kind: 'table',
    },
  ],
  contracts: [
    {
      id: 'c1',
      title: '合同主表',
      source: 'contract',
      snippet:
        '合同 147 份：已到期 84、验收中 31、执行中 27、生效 2、已终止 2、草签 1。',
      rows: 147,
      effectiveDate: '2026-11-30',
      kind: 'table',
    },
    {
      id: 'c2',
      title: '客户与合同关系',
      source: 'customer',
      snippet: '合同按 customer_id 关联客户；可按客户、行业、区域聚合。',
      rows: 60,
      effectiveDate: '2026-11-30',
      kind: 'graph',
    },
  ],
  salary: [
    {
      id: 'c1',
      title: '月度薪酬记录',
      source: 'salary_record',
      snippet:
        '2026-11 共 144 条薪酬记录，total_cost 合计 555.8 万元，人均 3.86 万元。',
      rows: 2745,
      effectiveDate: '2026-11-30',
      kind: 'table',
    },
    {
      id: 'c2',
      title: '在职员工',
      source: 'employee',
      snippet: '在职 148 人；2026-11 有薪酬记录的 144 人（不含当月未发薪人员）。',
      rows: 150,
      effectiveDate: '2026-11-30',
      kind: 'table',
    },
    {
      id: 'c3',
      title: '考勤月报',
      source: 'attendance_monthly',
      snippet: '2026-11 共 144 条考勤记录，work_days=21。',
      rows: 2745,
      effectiveDate: '2026-11-30',
      kind: 'table',
    },
  ],
  docs: [
    {
      id: 'c1',
      title: '机房故障深度复盘 · 张北掉卡 47 卡',
      source: 'reviews/2026-06-25_机房故障深度复盘_张北掉卡47卡.md',
      section: '故障影响',
      snippet:
        '张北集群累计掉卡 47 张，影响 3 个训练任务；直接损失约 86 万元，客户赔付 24 万元。',
      effectiveDate: '2026-06-25',
      kind: 'document',
    },
    {
      id: 'c2',
      title: 'API 容量与限流管理规范',
      source: 'SOP-OPS-002',
      section: '故障分级',
      snippet: '单集群掉卡超过 10 张为 P1；超过 30 张为 P0，需 30 分钟内升级到运维负责人。',
      effectiveDate: '2026-06-01',
      kind: 'document',
    },
    {
      id: 'c3',
      title: '硬件故障记录',
      source: 'hardware_failure',
      section: '张北 · 2026-06',
      snippet: '故障类型：GPU 掉卡；涉及卡数 47；恢复时长 52 小时。',
      effectiveDate: '2026-06-25',
      kind: 'graph',
    },
  ],
  denied: [],
  clarify: [],
}

const CITATION_MAP = Object.fromEntries(
  Object.values(CITATION_LIBRARY)
    .flat()
    .map((c) => [c.id, c]),
)

function baseResult(partial) {
  return {
    id: `ans-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
    status: 'verified',
    blocks: [],
    citations: [],
    followUps: [],
    ...partial,
  }
}

function debug(trace, requestId) {
  return {
    trace,
    answerSource: 'plan',
    mode: 'agent',
    requestId,
  }
}

function revenueResult(requestId) {
  return baseResult({
    status: 'verified',
    citations: CITATION_LIBRARY.revenue,
    scope: {
      period: '2026-Q3',
      metric: '营收',
      grain: '月',
      source: 'revenue_monthly',
      note: '合并口径，含税后调整',
    },
    blocks: [
      {
        type: 'headline',
        text: '2026 Q3 营收 4,964.5 万元，环比增长 19.1%[[c1]]',
      },
      {
        type: 'metrics',
        items: [
          { label: '季度营收', value: '4,964.5', unit: '万元', delta: '+19.1%', trend: 'up', refs: ['c1'] },
          { label: '毛利率', value: '34.2', unit: '%', delta: '+1.4pt', trend: 'up', refs: ['c3'] },
          { label: '解决方案占比', value: '38.0', unit: '%', delta: '+2.1pt', trend: 'up', refs: ['c2'] },
        ],
      },
      {
        type: 'chart',
        spec: {
          type: 'bar',
          title: '2026 Q3 分产品线营收',
          categories: ['解决方案', 'GPU算力', '大模型API', 'Agent平台', '其他'],
          series: [{ name: '营收', data: [1886.5, 1588.7, 744.7, 496.4, 248.3] }],
          unit: '万元',
          refs: ['c2'],
        },
      },
      {
        type: 'paragraph',
        text: '增长主要由解决方案和 GPU 算力拉动；Agent 平台环比增长 5.1%，大模型 API 受降价影响增速较平。',
      },
      {
        type: 'caveat',
        title: '口径',
        text: '合并营收，含税后调整；统计期为 2026-07-01 至 2026-09-30；分线之和与合计差异小于 0.1 万元。',
        refs: ['c1'],
      },
    ],
    followUps: ['对比 2026 Q2', '看各产品线毛利率', '谁贡献最多营收'],
    graph: buildGraph('2026 Q3 营收', 2),
    debug: debug(
      [
        { step: 1, tool: 'kg_search', rows: 1, ms: 31 },
        { step: 2, tool: 'kg_metric', rows: 3, ms: 44 },
        { step: 3, tool: 'kg_evidence', rows: 3, ms: 18 },
      ],
      requestId,
    ),
  })
}

function customerResult(requestId) {
  return baseResult({
    status: 'verified',
    citations: CITATION_LIBRARY.customers,
    scope: {
      period: '2026 年累计',
      metric: '客户营收',
      grain: '客户',
      source: 'revenue_detail / customer',
      note: '按客户名称汇总，未含税',
    },
    blocks: [
      {
        type: 'headline',
        text: 'Top 5 客户合计贡献 7,194.3 万元，占 2026 年营收的 43.2%[[c2]]',
      },
      {
        type: 'metrics',
        items: [
          { label: 'Top 5 营收', value: '7,194.3', unit: '万元', delta: '占全年 43.2%', trend: 'up', refs: ['c2'] },
          { label: '客户总数', value: '60', unit: '家', delta: '12 个行业', trend: 'flat', refs: ['c1'] },
          { label: '覆盖合同', value: '147', unit: '份', delta: '29 份在执行', trend: 'flat', refs: ['c3'] },
        ],
      },
      {
        type: 'table',
        spec: {
          title: '2026 年 Top 5 客户',
          columns: ['客户', '营收（万元）', '占全年', '主要产品线'],
          rows: [
            ['美团', '2,469.5', '14.8%', 'GPU 算力 / 解决方案'],
            ['字节跳动', '1,939.3', '11.6%', '大模型 API / 解决方案'],
            ['中国移动', '1,142.5', '6.9%', 'GPU 算力'],
            ['国家电网', '858.3', '5.1%', '解决方案'],
            ['东软医疗', '784.7', '4.7%', '解决方案 / API'],
          ],
          refs: ['c2'],
        },
      },
      {
        type: 'paragraph',
        text: '客户集中度较高，Top 5 贡献超过四成营收；其中美团和字节跳动两家合计占 26.4%，续约与扩容风险需要单独跟踪。',
      },
      {
        type: 'caveat',
        title: '口径',
        text: '按客户名称汇总 2026 年 revenue_detail；占比分母为 2026 年合并营收 16,671.2 万元。',
        refs: ['c2'],
      },
    ],
    followUps: ['看客户行业分布', '哪些客户 Q4 到期', '字节跳动的合同'],
    graph: buildGraph('字节跳动', 2),
    debug: debug(
      [
        { step: 1, tool: 'kg_rank', rows: 5, ms: 52 },
        { step: 2, tool: 'kg_evidence', rows: 3, ms: 20 },
      ],
      requestId,
    ),
  })
}

function orgResult(requestId) {
  return baseResult({
    status: 'verified',
    citations: CITATION_LIBRARY.org,
    scope: {
      period: '2026-11-30',
      metric: '组织规模',
      grain: '部门 / 小组',
      source: 'employee / department / team',
      note: '在职口径',
    },
    blocks: [
      {
        type: 'headline',
        text: '当前在职 148 人，分布在 12 个部门、23 个小组[[c1]]',
      },
      {
        type: 'metrics',
        items: [
          { label: '在职人数', value: '148', unit: '人', delta: '名册 150', trend: 'flat', refs: ['c1'] },
          { label: '部门', value: '12', unit: '个', delta: '编制 148', trend: 'flat', refs: ['c2'] },
          { label: '小组', value: '23', unit: '个', delta: '122 人入组', trend: 'flat', refs: ['c3'] },
        ],
      },
      {
        type: 'chart',
        spec: {
          type: 'bar',
          title: '各部门在职人数',
          categories: ['总经办', '产品部', '平台研发部', '算法研究部', '售前方案部', '销售部', '市场部', '客户成功部', '人事行政部', '财务部', '交付一部', '交付二部'],
          series: [{ name: '在职人数', data: [5, 6, 38, 33, 8, 18, 5, 7, 6, 5, 11, 6] }],
          unit: '人',
          horizontal: true,
          refs: ['c1', 'c2'],
        },
      },
      {
        type: 'paragraph',
        text: '平台研发部 38 人、算法研究部 33 人，两个研发部门合计占在职人数的 48.0%；交付一部 11 人、交付二部 6 人。',
      },
      {
        type: 'caveat',
        title: '口径',
        text: '在职 = status=在职；名册含 2 名 2026-05-31 离职人员；编制合计与在职名册一致。',
        refs: ['c1'],
      },
    ],
    followUps: ['看各部门编制变化', '谁向 CEO 汇报', '研发部门有多少小组'],
    graph: buildGraph('组织架构', 2),
    debug: debug(
      [
        { step: 1, tool: 'kg_count', rows: 1, ms: 33 },
        { step: 2, tool: 'kg_group', rows: 12, ms: 27 },
      ],
      requestId,
    ),
  })
}

function contractResult(requestId) {
  return baseResult({
    status: 'verified',
    citations: CITATION_LIBRARY.contracts,
    scope: {
      period: '2026-11-30',
      metric: '合同状态',
      grain: '合同',
      source: 'contract',
      note: '按合同状态统计',
    },
    blocks: [
      {
        type: 'headline',
        text: '合同总数 147 份，其中执行中 27 份、生效 2 份[[c1]]',
      },
      {
        type: 'metrics',
        items: [
          { label: '合同总数', value: '147', unit: '份', delta: '含 2 份已终止', trend: 'flat', refs: ['c1'] },
          { label: '执行中', value: '27', unit: '份', delta: '生效 2 份', trend: 'flat', refs: ['c1'] },
          { label: '验收中', value: '31', unit: '份', delta: '已到期 84 份', trend: 'down', refs: ['c1'] },
        ],
      },
      {
        type: 'table',
        spec: {
          title: '合同状态分布',
          columns: ['状态', '数量（份）', '说明'],
          rows: [
            ['已到期', '84', '需要续约或关闭'],
            ['验收中', '31', '交付验收窗口'],
            ['执行中', '27', '当前有效执行'],
            ['生效', '2', '新签已生效'],
            ['已终止', '2', '提前终止'],
            ['草签', '1', '待正式签署'],
          ],
          refs: ['c1'],
        },
      },
      {
        type: 'paragraph',
        text: '已到期合同占比 57.1%，是续约动作的主要来源；验收中合同集中在交付一部、交付二部，建议按客户逐单核对验收节点。',
      },
      {
        type: 'caveat',
        title: '口径',
        text: '合同状态取 contract.status；同一客户的多份合同不合并。',
        refs: ['c1'],
      },
    ],
    followUps: ['哪些客户合同最多', '看 Q4 验收节点', '已到期合同按客户排名'],
    graph: buildGraph('合同', 2),
    debug: debug(
      [
        { step: 1, tool: 'kg_count', rows: 1, ms: 29 },
        { step: 2, tool: 'kg_group', rows: 6, ms: 24 },
      ],
      requestId,
    ),
  })
}

function docResult(requestId) {
  return baseResult({
    status: 'analysis',
    citations: CITATION_LIBRARY.docs,
    scope: {
      period: '2026-06',
      metric: '故障影响',
      grain: '事件',
      source: '复盘文档 / hardware_failure',
      note: '文档与表交叉核对',
    },
    blocks: [
      {
        type: 'headline',
        text: '张北集群掉卡 47 张，直接损失约 86 万元[[c1]]',
      },
      {
        type: 'metrics',
        items: [
          { label: '掉卡数量', value: '47', unit: '张', delta: 'P0 事件', trend: 'down', refs: ['c1'] },
          { label: '直接损失', value: '86', unit: '万元', delta: '客户赔付 24 万', trend: 'down', refs: ['c1'] },
          { label: '恢复时长', value: '52', unit: '小时', delta: '影响 3 个训练任务', trend: 'flat', refs: ['c3'] },
        ],
      },
      {
        type: 'paragraph',
        text: '复盘结论：直接原因是张北集群一批 GPU 的供电模块批次性故障；间接原因是备件库存不足、故障分级升级不及时。SOP 要求单集群掉卡超过 30 张按 P0 处理，30 分钟内升级到运维负责人。',
      },
      {
        type: 'caveat',
        title: '口径',
        text: '损失金额来自复盘文档；掉卡数量与 hardware_failure 表交叉一致；客户赔付单独列示，不冲减直接损失。',
        refs: ['c1', 'c3'],
      },
    ],
    followUps: ['看张北集群的故障记录', 'SOP 怎么定义 P0', '其他集群有没有类似问题'],
    graph: buildGraph('张北掉卡', 2),
    debug: debug(
      [
        { step: 1, tool: 'kg_text_search', rows: 2, ms: 61 },
        { step: 2, tool: 'kg_evidence', rows: 2, ms: 23 },
      ],
      requestId,
    ),
  })
}

function salaryResult(requestId) {
  return baseResult({
    status: 'verified',
    citations: CITATION_LIBRARY.salary,
    scope: {
      period: '2026-11',
      metric: '人力成本',
      grain: '月',
      source: 'salary_record',
      note: 'total_cost，含社保与奖金',
    },
    blocks: [
      {
        type: 'headline',
        text: '2026 年 11 月人力成本 555.8 万元，环比增长 2.8%[[c1]]',
      },
      {
        type: 'metrics',
        items: [
          { label: '月度总额', value: '555.8', unit: '万元', delta: '+2.8%', trend: 'up', refs: ['c1'] },
          { label: '人均成本', value: '3.86', unit: '万元', delta: '144 人', trend: 'flat', refs: ['c1', 'c2'] },
          { label: '覆盖人数', value: '144', unit: '人', delta: '在职 148', trend: 'flat', refs: ['c2'] },
        ],
      },
      {
        type: 'chart',
        spec: {
          type: 'line',
          title: '2026 年月度人力成本',
          categories: ['01', '02', '03', '04', '05', '06', '07', '08', '09', '10', '11'],
          series: [{ name: '人力成本', data: [466.1, 475.2, 489.7, 509.5, 516.6, 509.1, 531.8, 532.9, 537.7, 540.7, 555.8] }],
          unit: '万元',
          refs: ['c1'],
        },
      },
      {
        type: 'paragraph',
        text: '人力成本随在职人数和薪酬结构调整持续上升；11 月环比增加 15.1 万元，主要来自 10 月入职人员的整月计薪和年度调薪。',
      },
      {
        type: 'caveat',
        title: '敏感数据',
        text: '薪酬记录仅对老板和行政角色开放；这里展示的是月度汇总，不展示个人明细。',
        refs: ['c1'],
      },
    ],
    followUps: ['看各部门人力成本', '在职人数变化', '本月考勤异常'],
    debug: debug(
      [
        { step: 1, tool: 'kg_metric', rows: 1, ms: 36 },
        { step: 2, tool: 'kg_group', rows: 11, ms: 28 },
      ],
      requestId,
    ),
  })
}

function deniedResult(requestId) {
  return baseResult({
    status: 'denied',
    citations: [],
    blocks: [
      {
        type: 'headline',
        text: '当前角色无权查看薪酬数据',
      },
      {
        type: 'paragraph',
        text: '薪酬记录仅对老板和行政角色开放。你可以问组织人数、部门编制、招聘计划，或换一个有权限的角色登录。',
      },
    ],
    followUps: ['当前有多少在职员工', '各部门人数', '招聘计划'],
    debug: debug([], requestId),
  })
}

function clarifyResult(requestId) {
  return baseResult({
    status: 'clarify',
    citations: [],
    blocks: [
      {
        type: 'headline',
        text: '你想看哪一类营收？',
      },
      {
        type: 'clarify',
        question: '问题里的“营收”可以指几种不同口径，选一个我继续查：',
        options: [
          { label: '2026 Q3 分产品线营收', value: '2026 Q3 各产品线营收', description: '2026-07 至 2026-09' },
          { label: '2026 年 Top 客户营收', value: '2026 年 Top 5 客户营收', description: '按客户汇总' },
          { label: '最近 12 个月营收趋势', value: '最近 12 个月营收趋势', description: '2025-12 至 2026-11' },
        ],
      },
    ],
    followUps: ['2026 Q3 各产品线营收', '2026 年 Top 5 客户营收'],
    debug: debug([], requestId),
  })
}

function fallbackResult(question, requestId) {
  return baseResult({
    status: 'verified',
    citations: CITATION_LIBRARY.customers,
    scope: { period: '2026-11-30', source: 'customer / contract / revenue_detail' },
    blocks: [
      {
        type: 'headline',
        text: `已找到与“${question}”相关的记录[[c1]]`,
      },
      {
        type: 'table',
        spec: {
          title: '相关记录',
          columns: ['对象', '类型', '关键信息'],
          rows: [
            ['字节跳动', '客户', '2026 年营收 1,939.3 万元'],
            ['美团', '客户', '2026 年营收 2,469.5 万元'],
            ['中国移动', '客户', '2026 年营收 1,142.5 万元'],
          ],
          refs: ['c2'],
        },
      },
      {
        type: 'paragraph',
        text: '这是 mock 的兜底回答。真实智能体层接入后，这里会显示工具检索到的实体、指标和引用。',
      },
    ],
    followUps: ['看 Top 5 客户', '2026 Q3 营收', '当前组织规模'],
    graph: buildGraph('字节跳动', 2),
    debug: debug([{ step: 1, tool: 'kg_search', rows: 3, ms: 40 }], requestId),
  })
}

export function buildResult(question, role, requestId) {
  const q = String(question || '').trim()
  const asksSalary = /薪资|工资|薪酬|薪水|月薪|人力成本/.test(q)
  if (asksSalary) {
    return role === 'boss' || role === 'admin'
      ? salaryResult(requestId)
      : deniedResult(requestId)
  }
  if (/^营收$|营收怎么样|收入怎么样|经营情况/.test(q) || (q.includes('营收') && q.length <= 6)) {
    return clarifyResult(requestId)
  }
  if (/top\s*5|top5|客户.*排名|客户.*营收|大客户|客户是谁/i.test(q)) {
    return customerResult(requestId)
  }
  if (/员工|人数|组织|部门|小组|编制|在职/.test(q)) {
    return orgResult(requestId)
  }
  if (/合同|续约|到期|验收/.test(q)) {
    return contractResult(requestId)
  }
  if (/掉卡|故障|复盘|SOP|文档|制度|流程/.test(q)) {
    return docResult(requestId)
  }
  if (/营收|收入|利润|毛利|Q3|季度/.test(q)) {
    return revenueResult(requestId)
  }
  if (q.length < 3 || /怎么样|如何|好不好/.test(q)) {
    return clarifyResult(requestId)
  }
  return fallbackResult(q, requestId)
}

const TYPE_LABELS = {
  customer: '客户',
  contract: '合同',
  order: '订单',
  invoice: '发票',
  project: '项目',
  task: '任务',
  employee: '员工',
  department: '部门',
  team: '小组',
  product_line: '产品线',
  gpu_cluster: 'GPU 集群',
  hardware_failure: '硬件故障',
  metric: '指标',
  doc: '文档',
}

function node(id, label, type, depth = 1, props = {}) {
  return { id, label, type, typeLabel: TYPE_LABELS[type] || type, depth, props }
}

function edge(source, target, label) {
  return { id: `e-${source}-${target}-${label}`, source, target, label }
}

export function buildGraph(focus = '字节跳动', depth = 2) {
  const f = String(focus || '')
  const nodes = []
  const edges = []
  let center

  if (/员工|组织|部门|小组|架构/.test(f)) {
    center = node('org:center', '智云科技 · 组织', 'department', 0, { 在职: '148 人', 部门: '12 个' })
    nodes.push(center)
    const depts = [
      ['DEP-003', '平台研发部', '38'],
      ['DEP-004', '算法研究部', '33'],
      ['DEP-006', '销售部', '18'],
      ['DEP-011', '交付一部', '11'],
      ['DEP-009', '人事行政部', '6'],
      ['DEP-002', '产品部', '6'],
    ]
    depts.forEach(([id, label, count]) => {
      const n = node(id, label, 'department', 1, { 在职: `${count} 人` })
      nodes.push(n)
      edges.push(edge(center.id, n.id, '下设'))
    })
    if (depth >= 2) {
      const teams = [
        ['TEAM-01', '平台一组', 'DEP-003', '8'],
        ['TEAM-03', '推理优化组', 'DEP-003', '8'],
        ['TEAM-05', '预训练组', 'DEP-004', '8'],
        ['TEAM-06', '后训练组', 'DEP-004', '8'],
        ['TEAM-16', '华东销售组', 'DEP-006', '6'],
        ['TEAM-09', '交付一组', 'DEP-011', '4'],
      ]
      teams.forEach(([id, label, parent, count]) => {
        nodes.push(node(id, label, 'team', 2, { 人数: `${count} 人` }))
        edges.push(edge(parent, id, '下辖'))
      })
      const people = [
        ['EMP-0010', '潘丽', '研发总监 · M6', 'DEP-003'],
        ['EMP-0048', '熊明', '首席科学家 · M8', 'DEP-004'],
        ['EMP-0090', '钟勇', '销售 VP · M7', 'DEP-006'],
        ['EMP-0133', '武涛', '交付总监 · M6', 'DEP-011'],
      ]
      people.forEach(([id, label, role, dept]) => {
        nodes.push(node(id, label, 'employee', 2, { 岗位: role }))
        edges.push(edge(dept, id, '任职'))
      })
    }
    if (depth >= 3) {
      const projects = [
        ['PRJ-0007', '国家电网巡检一期', '验收中'],
        ['PRJ-0014', '同泰医疗多模态扩容', '交付中'],
        ['PRJ-0021', '字节跳动合同审查二期', '执行中'],
      ]
      projects.forEach(([id, label, status]) => {
        nodes.push(node(id, label, 'project', 3, { 状态: status }))
        edges.push(edge('DEP-011', id, '承接'))
      })
    }
  } else if (/掉卡|故障|张北|硬件|复盘/.test(f)) {
    center = node('HF-0047', '张北掉卡事件', 'hardware_failure', 0, {
      集群: '张北 A100',
      掉卡: '47 张',
      损失: '86 万元',
    })
    nodes.push(center)
    const cluster = node('GPU-01', '张北 A100 集群', 'gpu_cluster', 1, {
      状态: '在运',
      卡数: '392',
    })
    nodes.push(cluster)
    edges.push(edge(cluster.id, center.id, '发生故障'))
    const doc = node('DOC-0625', '张北掉卡深度复盘', 'doc', 1, {
      日期: '2026-06-25',
      结论: '供电模块批次故障',
    })
    nodes.push(doc)
    edges.push(edge(center.id, doc.id, '复盘'))
    if (depth >= 2) {
      const tasks = [
        ['TRAIN-031', '多模态预训练任务', '受影响'],
        ['TRAIN-047', '推理优化实验', '受影响'],
        ['TRAIN-052', '后训练任务', '受影响'],
      ]
      tasks.forEach(([id, label, status]) => {
        nodes.push(node(id, label, 'task', 2, { 状态: status }))
        edges.push(edge(center.id, id, '影响'))
      })
      const sop = node('SOP-OPS-002', 'API 容量与限流管理规范', 'doc', 2, {
        版本: 'v1.1',
        分级: 'P0：掉卡 > 30 张',
      })
      nodes.push(sop)
      edges.push(edge(doc.id, sop.id, '引用'))
    }
  } else if (/字节|美团|客户/.test(f)) {
    center = node('CUS-0001', '字节跳动', 'customer', 0, {
      行业: '互联网',
      区域: '华北',
      '2026营收': '1,939.3 万元',
    })
    nodes.push(center)
    const contracts = [
      ['HT-0002', '字节跳动 · 订阅合同 2025', '680,000 元'],
      ['HT-0005', '字节跳动 · 订阅合同 2026', '1,250,000 元'],
      ['HT-0003', '字节跳动 · 交付合同 2026', '420,000 元'],
    ]
    contracts.forEach(([id, label, amount]) => {
      nodes.push(node(id, label, 'contract', 1, { 金额: amount }))
      edges.push(edge(center.id, id, '签约'))
    })
    if (depth >= 2) {
      const projects = [
        ['PRJ-0021', '合同审查二期', '执行中'],
        ['PRJ-0034', '智能客服扩容', '交付中'],
      ]
      projects.forEach(([id, label, status]) => {
        nodes.push(node(id, label, 'project', 2, { 状态: status }))
        edges.push(edge(center.id, id, '项目'))
      })
      const orders = [
        ['ORD-0005', '订单 245,472 元'],
        ['ORD-0013', '订单 1,032,680 元'],
        ['ORD-0014', '订单 217,320 元'],
      ]
      orders.forEach(([id, label], i) => {
        nodes.push(node(id, label, 'order', 2, { 状态: i === 2 ? '执行中' : '已执行' }))
        edges.push(edge('HT-0002', id, '订单'))
      })
      const invoices = [
        ['INV-0102', '发票 380,000 元'],
        ['INV-0117', '发票 420,000 元'],
      ]
      invoices.forEach(([id, label]) => {
        nodes.push(node(id, label, 'invoice', 3, { 状态: '已开票' }))
        edges.push(edge('HT-0005', id, '开票'))
      })
    }
    if (depth >= 3) {
      const more = [
        ['CUS-0002', '美团', 'customer'],
        ['CUS-0003', '中国移动', 'customer'],
        ['CUS-0004', '国家电网', 'customer'],
      ]
      more.forEach(([id, label, type]) => {
        nodes.push(node(id, label, type, 2, { 关系: '同行业 / 同区域' }))
        edges.push(edge(center.id, id, '同区域'))
      })
    }
  } else if (/合同|续约|到期|验收/.test(f)) {
    center = node('contract:portfolio', '合同组合', 'contract', 0, {
      总数: '147 份',
      执行中: '27 份',
      已到期: '84 份',
    })
    nodes.push(center)
    const statuses = [
      ['已到期', '84', '需要续约或关闭'],
      ['验收中', '31', '交付验收窗口'],
      ['执行中', '27', '当前有效执行'],
      ['生效', '2', '新签已生效'],
      ['已终止', '2', '提前终止'],
      ['草签', '1', '待正式签署'],
    ]
    statuses.forEach(([label, count, note]) => {
      const n = node(`status:${label}`, `${label} ${count} 份`, 'contract', 1, {
        数量: `${count} 份`,
        说明: note,
      })
      nodes.push(n)
      edges.push(edge(center.id, n.id, '状态'))
    })
    if (depth >= 2) {
      const customers = [
        ['CUS-0001', '字节跳动'],
        ['CUS-0002', '美团'],
        ['CUS-0003', '中国移动'],
        ['CUS-0004', '国家电网'],
      ]
      customers.forEach(([id, label]) => {
        nodes.push(node(id, label, 'customer', 2, { 合同数: '多份' }))
        edges.push(edge(center.id, id, '签约'))
      })
    }
  } else {
    center = node('metric:q3-revenue', f || '2026 Q3 营收', 'metric', 0, {
      期间: '2026-Q3',
      口径: '合并营收',
    })
    nodes.push(center)
    const lines = [
      ['BL-01', '解决方案', '1,886.5 万'],
      ['BL-02', 'GPU 算力', '1,588.7 万'],
      ['BL-03', '大模型 API', '744.7 万'],
      ['BL-04', 'Agent 平台', '496.4 万'],
      ['BL-05', '其他', '248.3 万'],
    ]
    lines.forEach(([id, label, amount]) => {
      nodes.push(node(id, label, 'product_line', 1, { 营收: amount }))
      edges.push(edge(center.id, id, '分线'))
    })
    if (depth >= 2) {
      const customers = [
        ['CUS-0002', '美团', '2,469.5 万'],
        ['CUS-0001', '字节跳动', '1,939.3 万'],
        ['CUS-0003', '中国移动', '1,142.5 万'],
        ['CUS-0004', '国家电网', '858.3 万'],
      ]
      customers.forEach(([id, label, amount]) => {
        nodes.push(node(id, label, 'customer', 2, { '2026营收': amount }))
        edges.push(edge(center.id, id, '贡献'))
      })
      const clusters = [
        ['GPU-01', '张北 A100 集群', '在运'],
        ['GPU-02', '庆阳 H100 集群', '在运'],
      ]
      clusters.forEach(([id, label, status]) => {
        nodes.push(node(id, label, 'gpu_cluster', 2, { 状态: status }))
        edges.push(edge('BL-02', id, '承载'))
      })
    }
    if (depth >= 3) {
      const contracts = ['HT-0002', 'HT-0005', 'HT-0011']
      contracts.forEach((id, i) => {
        nodes.push(node(id, `合同 ${id}`, 'contract', 3, { 状态: i === 1 ? '执行中' : '已到期' }))
        edges.push(edge('CUS-0001', id, '合同'))
      })
    }
  }

  return {
    center,
    nodes,
    edges,
    stats: {
      nodes: nodes.length,
      edges: edges.length,
      depth,
    },
  }
}

const SEARCH_ENTITIES = [
  { id: 'CUS-0001', label: '字节跳动', type: 'customer', typeLabel: '客户' },
  { id: 'CUS-0002', label: '美团', type: 'customer', typeLabel: '客户' },
  { id: 'CUS-0003', label: '中国移动', type: 'customer', typeLabel: '客户' },
  { id: 'CUS-0004', label: '国家电网', type: 'customer', typeLabel: '客户' },
  { id: 'EMP-0010', label: '潘丽', type: 'employee', typeLabel: '员工' },
  { id: 'EMP-0048', label: '熊明', type: 'employee', typeLabel: '员工' },
  { id: 'HT-0002', label: '字节跳动 · 订阅合同 2025', type: 'contract', typeLabel: '合同' },
  { id: 'PRJ-0021', label: '合同审查二期', type: 'project', typeLabel: '项目' },
]

export function searchEntities(q) {
  const low = String(q || '').toLowerCase()
  return SEARCH_ENTITIES.filter(
    (item) => !low || item.label.toLowerCase().includes(low) || item.id.toLowerCase().includes(low),
  )
}

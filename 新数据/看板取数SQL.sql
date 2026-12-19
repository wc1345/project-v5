-- ============================================================================
-- 看板取数 SQL · 智云科技新数据（四角色看板）
-- 版本：v1.0（2026-12-14）· 对应 新数据/指标字典.yaml
-- 方言：DuckDB / PostgreSQL 通用（日期用 date 类型；月份为 'YYYY-MM' 文本）
-- 约定：逻辑表名 ↔ CSV 文件（中文名）映射见文末；:month = '2026-11'，:year = 2026
-- 数据右端点 2026-12-13：12 月只有日用量，账单/营收/成本到 2026-11
-- ============================================================================

-- ============================== 经营看板 (boss) ==============================

-- BIZ_REV_M / BIZ_REV_LINE：月度营收与分线
SELECT month,
       SUM(CASE WHEN business_line = '合计' THEN revenue END) AS revenue_total,
       SUM(CASE WHEN business_line <> '合计' THEN revenue END) AS revenue_lines
FROM revenue_monthly
WHERE month = :month
GROUP BY month;

SELECT business_line, revenue, direct_cost, gross_margin
FROM revenue_monthly
WHERE month = :month AND business_line <> '合计'
ORDER BY revenue DESC;

-- BIZ_GM：经营毛利（税前，成本排除所得税）；BIZ_GM_DIRECT 用 revenue_monthly.gross_profit
WITH c AS (
  SELECT month, SUM(CASE WHEN cost_center <> '所得税费用' THEN amount ELSE 0 END) AS cost
  FROM cost_record GROUP BY month
)
SELECT r.month, r.revenue AS revenue, c.cost,
       r.revenue - c.cost AS gross_profit,
       ROUND((r.revenue - c.cost) / NULLIF(r.revenue, 0), 4) AS gross_margin
FROM revenue_monthly r JOIN c USING (month)
WHERE r.business_line = '合计' AND r.month = :month;

-- BIZ_NET：净利润（含所得税费用）
SELECT r.month, r.revenue AS revenue, SUM(c.amount) AS total_cost,
       r.revenue - SUM(c.amount) AS net_profit,
       ROUND((r.revenue - SUM(c.amount)) / NULLIF(r.revenue, 0), 4) AS net_margin
FROM revenue_monthly r JOIN cost_record c USING (month)
WHERE r.business_line = '合计' AND r.month = :month
GROUP BY r.month, r.revenue;

-- BIZ_BILL_COVER：开票覆盖（累计口径）
SELECT SUM(CASE WHEN status = '已开票' THEN amount END) AS billed,
       (SELECT SUM(revenue) FROM revenue_monthly WHERE business_line = '合计') AS revenue,
       ROUND(SUM(CASE WHEN status = '已开票' THEN amount END)
             / (SELECT SUM(revenue) FROM revenue_monthly WHERE business_line = '合计'), 4) AS cover_rate
FROM invoice;

-- BIZ_CASH / BIZ_OVERDUE：回款与逾期
SELECT SUM(amount) AS cash,
       SUM(CASE WHEN status = '逾期' THEN amount ELSE 0 END) AS overdue,
       ROUND(SUM(CASE WHEN status = '逾期' THEN amount ELSE 0 END) / NULLIF(SUM(amount), 0), 4) AS overdue_rate,
       COUNT(*) FILTER (WHERE status = '逾期') AS overdue_count
FROM receipt
WHERE received >= :year || '-01-01' AND received < ((:year + 1)::text) || '-01-01';

-- BIZ_PROJ：项目交付与延期率（已验收项目的终期节点）
SELECT status, COUNT(*) AS projects FROM project GROUP BY status;
WITH m AS (
  SELECT ms.*, p.status AS pstatus
  FROM milestone ms JOIN project p USING (project_id)
  WHERE p.status = '已验收' AND ms.name IN ('上线试运行', '终验')
)
SELECT COUNT(*) AS final_nodes,
       COUNT(*) FILTER (WHERE status = '已延期') AS delayed,
       ROUND(COUNT(*) FILTER (WHERE status = '已延期')::DECIMAL / NULLIF(COUNT(*), 0), 4) AS delay_rate
FROM m;

-- ============================== 研发看板 (rd) ==============================

-- RD_API_TOKENS / RD_API_ERR：用量、错误率
SELECT SUM(requests) AS requests,
       SUM(tokens_in + tokens_out) AS tokens,
       SUM(error_count) AS errors,
       ROUND(SUM(error_count)::DECIMAL / NULLIF(SUM(requests), 0), 4) AS error_rate
FROM api_usage_daily
WHERE date >= :month || '-01' AND date < date_trunc('month', date(:month || '-01') + INTERVAL 1 MONTH);

-- RD_GPU_UTIL：GPU 利用率（按卡时）
SELECT cluster_id,
       SUM(card_hours) AS card_hours,
       SUM(utilized_hours) AS utilized_hours,
       ROUND(SUM(utilized_hours) / NULLIF(SUM(card_hours), 0), 4) AS utilization
FROM gpu_usage_daily
WHERE date >= :month || '-01'
GROUP BY cluster_id
ORDER BY utilization DESC;

-- RD_DEPLOY：发布成功率与回滚率
SELECT result, COUNT(*) AS cnt,
       ROUND(COUNT(*)::DECIMAL / (SELECT COUNT(*) FROM deploy_record), 4) AS share
FROM deploy_record
GROUP BY result;

-- RD_BUG：缺陷结构与密度
SELECT severity, status, COUNT(*) AS bugs
FROM bug
GROUP BY severity, status
ORDER BY severity;

-- ============================== 销售看板 (sales) ==============================

-- SL_TOP：客户营收排名
SELECT customer_name, SUM(amount) AS revenue
FROM revenue_detail
WHERE month >= :year || '-01' AND month <= :year || '-12'
GROUP BY customer_name
ORDER BY revenue DESC
LIMIT 10;

-- SL_CUST / SL_CUST360：客户结构 + 健康度
SELECT industry, scale, cooperation_status, COUNT(*) AS customers
FROM customer GROUP BY industry, scale, cooperation_status;
SELECT c.name, c.industry, c.scale, c.region, h.month, h.risk, h.tokens_trend
FROM customer c LEFT JOIN customer_health h
  ON h.tenant_id IN (SELECT tenant_id FROM api_tenant WHERE customer_name = c.name)
 AND h.month >= :year || '-01'
ORDER BY c.name, h.month;

-- SL_PIPE：销售漏斗（线索阶段）
SELECT stage, COUNT(*) AS leads,
       ROUND(COUNT(*)::DECIMAL / (SELECT COUNT(*) FROM lead), 4) AS share
FROM lead GROUP BY stage ORDER BY share DESC;

-- SL_COMMISSION：销售佣金
SELECT sales, COUNT(*) AS orders, SUM(base_amount) AS base,
       SUM(amount) AS commission,
       SUM(CASE WHEN status = '已结算' THEN amount ELSE 0 END) AS settled
FROM sales_commission
WHERE settled_month >= :year || '-01' OR settled_month = ''
GROUP BY sales ORDER BY commission DESC;

-- SL_CASH：客户回款与账期
SELECT r.customer_name, SUM(r.amount) AS cash,
       SUM(CASE WHEN r.status = '逾期' THEN r.amount ELSE 0 END) AS overdue,
       AVG(date_diff('day', i.issued, r.received)) AS avg_days
FROM receipt r JOIN invoice i USING (invoice_id)
WHERE r.received >= :year || '-01-01'
GROUP BY r.customer_name ORDER BY cash DESC;

-- SL_RENEW：订阅续约率
SELECT COUNT(*) FILTER (WHERE status = '续订') AS renewed,
       COUNT(*) FILTER (WHERE status = '到期') AS expired,
       ROUND(COUNT(*) FILTER (WHERE status = '续订')::DECIMAL
             / NULLIF(COUNT(*) FILTER (WHERE status IN ('续订', '到期')), 0), 4) AS renew_rate
FROM subscription;

-- ============================== 行政财务看板 (admin) ==============================

-- AD_HEAD：在职人数 vs 部门编制
SELECT d.name AS department, d.headcount AS quota,
       COUNT(e.employee_id) AS active,
       d.headcount - COUNT(e.employee_id) AS gap
FROM department d
LEFT JOIN employee e ON e.department = d.name AND e.status = '在职'
GROUP BY d.name, d.headcount ORDER BY gap DESC;

-- AD_PAYROLL：薪酬总额与人均
SELECT month, SUM(total_cost) AS payroll,
       ROUND(SUM(total_cost) / NULLIF((SELECT COUNT(*) FROM employee WHERE status = '在职'), 0), 2) AS per_capita
FROM salary_record WHERE month = :month GROUP BY month;

-- AD_ASSET：资产结构
SELECT category, usage_type, SUM(quantity) AS qty
FROM asset GROUP BY category, usage_type ORDER BY category;

-- AD_PROCURE：采购申请
SELECT status, COUNT(*) AS requests, SUM(amount) AS amount
FROM purchase_request
WHERE submit_date >= :year || '-01-01'
GROUP BY status;

-- AD_TRAIN：培训完成率与学时
SELECT status, COUNT(*) AS records, SUM(hours) AS hours,
       ROUND(AVG(score), 1) AS avg_score
FROM training_record
WHERE date >= :year || '-01-01'
GROUP BY status;

-- AD_EXPENSE：费用报销与报销周期
SELECT type, status, COUNT(*) AS claims, SUM(amount) AS amount,
       ROUND(AVG(date_diff('day', submit_date, paid_date)), 1) AS avg_days
FROM expense_claim
WHERE submit_date >= :year || '-01-01'
GROUP BY type, status;

-- PJ_MARGIN：项目直接成本毛利（G1，admin/sales 看板复用）
WITH c AS (
  SELECT project_id, SUM(amount) AS cost FROM project_cost GROUP BY project_id
)
SELECT p.project_id, p.customer_name, p.status,
       p.recognized_amount AS revenue, COALESCE(c.cost, 0) AS direct_cost,
       ROUND((p.recognized_amount - COALESCE(c.cost, 0)) / NULLIF(p.recognized_amount, 0), 4) AS margin
FROM project p LEFT JOIN c USING (project_id)
WHERE p.recognized_amount > 0
ORDER BY margin;

-- ============================================================================
-- 补充查询（覆盖指标字典全部指标；:year/:month 参数同上）
-- ============================================================================

-- BIZ_REV_FY：年度累计营收
SELECT :year AS year, SUM(revenue) AS revenue_fy
FROM revenue_monthly
WHERE business_line = '合计' AND month BETWEEN :year || '-01' AND :year || '-12';

-- BIZ_GM_DIRECT：直接毛利率（分线/整体）
SELECT month, business_line, revenue, direct_cost, gross_profit, gross_margin
FROM revenue_monthly
WHERE month = :month
ORDER BY business_line = '合计' DESC, revenue DESC;

-- BIZ_TOP5：客户集中度
WITH c AS (
  SELECT customer_name, SUM(amount) AS revenue FROM revenue_detail
  WHERE month BETWEEN :year || '-01' AND :year || '-12' GROUP BY customer_name
)
SELECT COUNT(*) AS customers,
       SUM(revenue) AS revenue_total,
       (SELECT SUM(revenue) FROM (SELECT revenue FROM c ORDER BY revenue DESC LIMIT 5)) AS top5,
       ROUND((SELECT SUM(revenue) FROM (SELECT revenue FROM c ORDER BY revenue DESC LIMIT 5))
             / NULLIF(SUM(revenue), 0), 4) AS top5_share
FROM c;

-- BIZ_ARPU：客户 ARPU
SELECT ROUND(SUM(amount) / NULLIF(COUNT(DISTINCT customer_name), 0), 2) AS arpu
FROM revenue_detail
WHERE month BETWEEN :year || '-01' AND :year || '-12';

-- BIZ_BUDGET / AD_BUDGET：预算执行（季度 × 部门）
SELECT quarter, department, SUM(budget_amount) AS budget, SUM(actual_amount) AS actual,
       ROUND(SUM(actual_amount) / NULLIF(SUM(budget_amount), 0), 4) AS usage_rate
FROM budget
WHERE quarter >= :year || 'Q1'
GROUP BY quarter, department
ORDER BY quarter, department;

-- BIZ_TARGET：收入目标达成率（需先把 数据字典.yaml 的 targets 落成 target_revenue(month, business_line, target)）
SELECT r.month, r.business_line, r.revenue, t.target,
       ROUND((r.revenue - t.target) / NULLIF(t.target, 0), 4) AS deviation
FROM revenue_monthly r
JOIN target_revenue t USING (month, business_line)
WHERE r.month = :month AND r.business_line <> '合计';

-- RD_API_LAT：时延 P50/P95（按请求数加权）
SELECT model_name,
       ROUND(SUM(p50_latency_ms * requests) / NULLIF(SUM(requests), 0), 1) AS p50_ms,
       ROUND(SUM(p95_latency_ms * requests) / NULLIF(SUM(requests), 0), 1) AS p95_ms
FROM api_usage_daily
WHERE date >= :month || '-01'
GROUP BY model_name ORDER BY p95_ms DESC;

-- RD_MODEL：模型版本与月性能
SELECT p.model_name, MAX(v.version) AS latest_version, p.month, p.avg_p95_latency, p.error_rate, p.eval_score, p.uptime
FROM model_perf_month p
LEFT JOIN model_version v ON v.model_name = p.model_name
WHERE p.month = :month
GROUP BY p.model_name, p.month, p.avg_p95_latency, p.error_rate, p.eval_score, p.uptime;

-- RD_GPU_COST：GPU 成本与单卡时成本
SELECT c.cluster_id, SUM(c.total_cost) AS cost,
       (SELECT SUM(card_hours) FROM gpu_usage_daily u WHERE u.cluster_id = c.cluster_id AND u.date >= :month || '-01') AS card_hours,
       ROUND(SUM(c.total_cost) / NULLIF((SELECT SUM(card_hours) FROM gpu_usage_daily u
              WHERE u.cluster_id = c.cluster_id AND u.date >= :month || '-01'), 0), 2) AS cost_per_card_hour
FROM gpu_cost_month c
WHERE c.month = :month
GROUP BY c.cluster_id;

-- RD_JOB：训练任务与失败率
SELECT cluster_id, status, COUNT(*) AS jobs, SUM(cards * duration_hours) AS card_hours, SUM(cost) AS cost
FROM training_job
WHERE started >= :month || '-01'
GROUP BY cluster_id, status;

-- RD_FAIL：硬件故障与 MTTR
SELECT cluster_id, type, COUNT(*) AS failures, SUM(affected_cards) AS affected_cards,
       ROUND(AVG(downtime_hours), 2) AS mttr_hours
FROM hardware_failure
WHERE date >= :month || '-01'
GROUP BY cluster_id, type;

-- RD_TEST：测试通过率
SELECT project_id,
       COUNT(*) AS runs,
       ROUND(COUNT(*) FILTER (WHERE result = '通过')::DECIMAL / NULLIF(COUNT(*), 0), 4) AS pass_rate
FROM test_run
WHERE run_date >= :month || '-01'
GROUP BY project_id ORDER BY pass_rate;

-- RD_EXP：实验与数据集
SELECT status, COUNT(*) AS experiments FROM experiment GROUP BY status;
SELECT d.dataset_id, d.name, COUNT(e.exp_id) AS used_by
FROM dataset d LEFT JOIN experiment e USING (dataset_id)
GROUP BY d.dataset_id, d.name ORDER BY used_by DESC;

-- SL_CONTRACT：合同额与结构
SELECT type, status, COUNT(*) AS contracts, SUM(total_amount) AS amount
FROM contract
WHERE sign_date >= :year || '-01-01'
GROUP BY type, status;

-- SL_ORDER：订单额
SELECT product_line, SUM(amount) AS amount, COUNT(*) AS orders
FROM "order"
WHERE order_date >= :year || '-01-01'
GROUP BY product_line ORDER BY amount DESC;

-- SL_BILL：客户开票额（按开票阶段）
SELECT customer_name, billing_stage, SUM(amount) AS billed
FROM invoice
WHERE issued >= :year || '-01-01' AND status = '已开票'
GROUP BY customer_name, billing_stage;

-- SL_RISK：流失风险清单
WITH h AS (
  SELECT tenant_id, month, risk FROM customer_health
  WHERE month = (SELECT MAX(month) FROM customer_health)
),
od AS (
  SELECT i.customer_name, SUM(r.amount) AS overdue
  FROM receipt r JOIN invoice i USING (invoice_id)
  WHERE r.status = '逾期' GROUP BY i.customer_name
)
SELECT t.customer_name, h.risk, COALESCE(od.overdue, 0) AS overdue,
       c.expiry_date
FROM tenant t
JOIN h ON h.tenant_id = t.tenant_id
LEFT JOIN od ON od.customer_name = t.customer_name
LEFT JOIN contract c ON c.customer_name = t.customer_name AND c.status IN ('执行中', '生效')
WHERE h.risk IN ('高', '中')
ORDER BY overdue DESC;

-- SL_SAT：客户满意度（NPS）
SELECT quarter, COUNT(*) AS surveys, ROUND(AVG(nps), 1) AS nps_avg,
       ROUND(COUNT(*) FILTER (WHERE nps >= 9)::DECIMAL / NULLIF(COUNT(*), 0), 4) AS promoter_rate
FROM customer_satisfaction
WHERE quarter >= :year || 'Q1'
GROUP BY quarter ORDER BY quarter;

-- SL_HEALTH：健康度风险分布
SELECT month, risk, COUNT(*) AS tenants
FROM customer_health WHERE month = :month GROUP BY month, risk;

-- AD_PAY_DETAIL：个人薪酬明细（敏感，仅 admin/老板）
SELECT employee_id, month, base, performance_bonus, social_insurance, total_cost
FROM salary_record
WHERE month = :month AND employee_id = :employee_id;

-- AD_ATTEND：考勤汇总
SELECT e.department, ROUND(AVG(a.late_count), 1) AS avg_late,
       SUM(a.overtime_hours) AS overtime_hours, SUM(a.leave_days) AS leave_days
FROM attendance_monthly a JOIN employee e USING (employee_id)
WHERE a.month = :month GROUP BY e.department;

-- AD_COST：成本结构
SELECT cost_center, SUM(amount) AS amount,
       ROUND(SUM(amount) / (SELECT SUM(amount) FROM cost_record WHERE month = :month), 4) AS share
FROM cost_record WHERE month = :month GROUP BY cost_center ORDER BY amount DESC;

-- AD_CONTRACT_EXP：合同到期提醒（未来 90 天）
SELECT contract_id, customer_name, type, expiry_date, total_amount
FROM contract
WHERE status IN ('执行中', '生效')
  AND expiry_date BETWEEN date(:today) AND date(:today) + INTERVAL 90 DAY
ORDER BY expiry_date;

-- PJ_MARGIN：项目毛利（与 AD_PROJ_MARGIN 同源，按项目单列）
WITH c AS (SELECT project_id, SUM(amount) AS cost FROM project_cost GROUP BY project_id)
SELECT p.project_id, p.customer_name, p.status, p.recognized_amount,
       COALESCE(c.cost, 0) AS direct_cost,
       ROUND((p.recognized_amount - COALESCE(c.cost, 0)) / NULLIF(p.recognized_amount, 0), 4) AS margin
FROM project p LEFT JOIN c USING (project_id) ORDER BY margin;

-- PJ_CYCLE：交付周期（立项→验收）
SELECT status, COUNT(*) AS projects,
       ROUND(AVG(date_diff('day', start, actual_end)), 1) AS avg_cycle_days,
       ROUND(AVG(date_diff('day', planned_end, actual_end)), 1) AS avg_delay_days
FROM project WHERE actual_end <> '' GROUP BY status;

-- BIZ_HEAD_EFF：人效（营收 / 在职人数）
SELECT :month AS month, r.revenue AS revenue,
       (SELECT COUNT(*) FROM employee WHERE hire_date <= :month || '-31'
          AND (leave_date = '' OR leave_date > :month || '-31')) AS headcount,
       ROUND(r.revenue / NULLIF((SELECT COUNT(*) FROM employee WHERE hire_date <= :month || '-31'
          AND (leave_date = '' OR leave_date > :month || '-31')), 0), 2) AS revenue_per_head
FROM revenue_monthly r WHERE r.month = :month AND r.business_line = '合计';

-- BIZ_CASHFLOW：经营净流入（剔除股东投入）
SELECT SUBSTR(date, 1, 7) AS month,
       SUM(CASE WHEN direction = '收入' AND category <> '股东投入' THEN amount ELSE 0 END) AS inflow_op,
       SUM(CASE WHEN direction = '支出' THEN amount ELSE 0 END) AS outflow,
       SUM(CASE WHEN direction = '收入' AND category <> '股东投入' THEN amount
                WHEN direction = '支出' THEN -amount ELSE 0 END) AS operating_net
FROM cash_flow
WHERE date >= :year || '-01-01'
GROUP BY SUBSTR(date, 1, 7) ORDER BY month;

-- BIZ_CASH_BAL：期末资金余额
SELECT date, account, balance
FROM cash_flow ORDER BY date DESC LIMIT 1;

-- ============================================================================
-- 逻辑表 → CSV 文件（新数据/ 下）
-- revenue_monthly→C0_公司层/月营收.csv        revenue_detail→C0_公司层/营收明细.csv
-- cost_record→C0_公司层/成本记录.csv          project_cost→C0_公司层/项目成本分摊.csv
-- invoice→S0_主数据/发票.csv                  receipt→S0_主数据/回款.csv
-- project/milestone/bug/deploy_record→L4_行业解决方案/*.csv
-- api_usage_daily→L1_大模型API平台/API日用量.csv   gpu_usage_daily→L2_GPU算力/GPU日用量.csv
-- customer→S0_主数据/客户.csv   lead→S0_主数据/线索客户.csv
-- sales_commission→S0_主数据/销售佣金.csv        purchase_request→S0_主数据/采购申请.csv
-- training_record→S0_主数据/培训记录.csv         asset→S0_主数据/资产.csv
-- expense_claim→S0_主数据/报销单.csv          cash_flow→C0_公司层/资金流水.csv
-- department→S0_主数据/部门.csv                  employee→S0_主数据/员工.csv
-- salary_record→C0_公司层/薪酬记录.csv            subscription→L3_Agent平台/订阅.csv
-- customer_health→L1_大模型API平台/客户健康度.csv  api_tenant→L1_大模型API平台/API租户.csv
-- ============================================================================

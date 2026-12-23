# -*- coding: utf-8 -*-
"""validate_new_data.py — 新数据校验（批次 A 范围：S0 主数据 + L1 API 平台）

检查项（对应方案 §6 质量规则与 §8 验收）：
  1 主键唯一  2 外键命中  3 状态机合法值  4 勾稽②（日账=月账）⑤（回款≤发票≤订单）
     勾稽⑦（按量=tokens×目录价×折扣；包量=年费/365）  5 时序合法  6 日用量连续无断档
  7 收入对齐（manifest 目标 vs 实收 ≤0.5%）  8 UTF-8 BOM  9 展示名规范
"""
from __future__ import annotations

import csv
import sys
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "新数据"
sys.path.insert(0, str(Path(__file__).resolve().parent))
from names_cn import cn as cn_name      # 英文表名 → 中文文件名
END_DAY = date(2026, 12, 13)
MONTHS = [(2025, m) for m in range(1, 13)] + [(2026, m) for m in range(1, 13)]

errors: list[str] = []
stats: dict[str, int] = {}


def load(sub: str, name: str) -> list[dict]:
    p = BASE / sub / f"{cn_name(name)}.csv"
    raw = p.read_bytes()
    if not raw.startswith(b"\xef\xbb\xbf"):
        errors.append(f"[BOM] {sub}/{name}.csv 缺少 UTF-8 BOM")
    with open(p, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def d(s: str) -> date:
    return date.fromisoformat(s)


def ds(x: date) -> str:
    return x.isoformat()


def check_pk(name: str, rows: list[dict], keys):
    seen = set()
    for r in rows:
        k = tuple(r[x] for x in keys)
        if k in seen:
            errors.append(f"[PK] {name} 主键重复: {k}")
        seen.add(k)


def check_fk(name: str, rows, col, valid: set, label=""):
    for r in rows:
        v = r[col]
        if v and v not in valid:
            errors.append(f"[FK] {name}.{col} 未命中{label}: {v}")


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    customer = load("S0_主数据", "customer")
    lead = load("S0_主数据", "lead")
    rel = load("S0_主数据", "customer_service_rel")
    fu = load("S0_主数据", "customer_followup")
    contract = load("S0_主数据", "contract")
    order = load("S0_主数据", "order")
    invoice = load("S0_主数据", "invoice")
    receipt = load("S0_主数据", "receipt")
    asset = load("S0_主数据", "asset")
    commission = load("S0_主数据", "sales_commission")
    purchase = load("S0_主数据", "purchase_request")
    training = load("S0_主数据", "training_record")
    expense = load("S0_主数据", "expense_claim")
    cash = load("C0_公司层", "cash_flow")
    employee = load("S0_主数据", "employee")
    tenant = load("L1_大模型API平台", "api_tenant")
    key = load("L1_大模型API平台", "api_key")
    plan = load("L1_大模型API平台", "quota_plan")
    usage = load("L1_大模型API平台", "api_usage_daily")
    bill = load("L1_大模型API平台", "api_billing_month")
    catalog = load("L1_大模型API平台", "model_catalog")
    incident = load("L1_大模型API平台", "api_incident")
    perf = load("L1_大模型API平台", "model_perf_month")
    gcluster = load("L2_GPU算力", "gpu_cluster")
    gorder = load("L2_GPU算力", "gpu_order")
    gusage = load("L2_GPU算力", "gpu_usage_daily")
    grev = load("L2_GPU算力", "gpu_revenue_month")
    gcost = load("L2_GPU算力", "gpu_cost_month")
    gfail = load("L2_GPU算力", "hardware_failure")
    tjob = load("L2_GPU算力", "training_job")
    atpl = load("L3_Agent平台", "agent_template")
    asub = load("L3_Agent平台", "subscription")
    aapp = load("L3_Agent平台", "agent_app")
    aseat = load("L3_Agent平台", "seat_usage_month")
    ausage = load("L3_Agent平台", "app_usage_daily")
    aops = load("L3_Agent平台", "agentops_monitor")
    abill = load("L3_Agent平台", "agent_billing_month")
    project = load("L4_行业解决方案", "project")
    milestone = load("L4_行业解决方案", "milestone")
    sprint = load("L4_行业解决方案", "sprint")
    task = load("L4_行业解决方案", "task")
    bug = load("L4_行业解决方案", "bug")
    tcase = load("L4_行业解决方案", "test_case")
    trun = load("L4_行业解决方案", "test_run")
    deploy = load("L4_行业解决方案", "deploy_record")
    accept = load("L4_行业解决方案", "acceptance")
    sla = load("L4_行业解决方案", "sla_record")
    change = load("L4_行业解决方案", "change_order")
    mver = load("R0_研发层", "model_version")
    exprec = load("R0_研发层", "experiment")
    dset = load("R0_研发层", "dataset")
    revm = load("C0_公司层", "revenue_monthly")
    revd = load("C0_公司层", "revenue_detail")
    cost = load("C0_公司层", "cost_record")
    pcost = load("C0_公司层", "project_cost")
    budget = load("C0_公司层", "budget")
    salary = load("C0_公司层", "salary_record")
    attend = load("C0_公司层", "attendance_monthly")
    satis = load("C0_公司层", "customer_satisfaction")
    for n, rows in [("customer", customer), ("lead", lead), ("rel", rel), ("followup", fu),
                    ("contract", contract), ("order", order), ("invoice", invoice),
                    ("receipt", receipt), ("employee", employee), ("asset", asset), ("api_tenant", tenant),
                    ("api_key", key), ("quota_plan", plan), ("api_billing_month", bill),
                    ("api_incident", incident), ("gpu_cluster", gcluster), ("gpu_order", gorder),
                    ("gpu_usage_daily", gusage), ("gpu_revenue_month", grev), ("gpu_cost_month", gcost),
                    ("hardware_failure", gfail), ("training_job", tjob), ("agent_template", atpl),
                    ("subscription", asub), ("agent_app", aapp), ("seat_usage_month", aseat),
                    ("app_usage_daily", ausage), ("agentops_monitor", aops),
                    ("agent_billing_month", abill), ("project", project), ("milestone", milestone),
                    ("sprint", sprint), ("task", task), ("bug", bug), ("test_case", tcase),
                    ("test_run", trun), ("deploy_record", deploy), ("acceptance", accept),
                    ("sla_record", sla), ("change_order", change), ("model_version", mver),
                    ("experiment", exprec), ("dataset", dset), ("revenue_monthly", revm),
                    ("revenue_detail", revd), ("cost_record", cost), ("budget", budget),
                    ("salary_record", salary), ("attendance_monthly", attend),
                    ("customer_satisfaction", satis)]:
        stats[n] = len(rows)

    # 1 主键唯一
    check_pk("customer", customer, ["customer_id"])
    check_pk("contract", contract, ["contract_id"])
    check_pk("order", order, ["order_id"])
    check_pk("invoice", invoice, ["invoice_id"])
    check_pk("receipt", receipt, ["receipt_id"])
    check_pk("employee", employee, ["employee_id"])
    check_pk("asset", asset, ["asset_id"])
    check_pk("api_tenant", tenant, ["tenant_id"])
    check_pk("api_key", key, ["key_id"])
    check_pk("quota_plan", plan, ["plan_id"])
    check_pk("api_usage_daily", usage, ["date", "tenant_id", "model_name"])
    check_pk("api_billing_month", bill, ["month", "tenant_id", "model_name"])
    check_pk("customer_service_rel", rel, ["customer_name", "service_name", "start"])
    check_pk("gpu_cluster", gcluster, ["cluster_id"])
    check_pk("gpu_order", gorder, ["order_id"])
    check_pk("gpu_usage_daily", gusage, ["date", "order_id"])
    check_pk("gpu_revenue_month", grev, ["month", "cluster_id"])
    check_pk("gpu_cost_month", gcost, ["month", "cluster_id"])
    check_pk("hardware_failure", gfail, ["failure_id"])
    check_pk("training_job", tjob, ["job_id"])
    check_pk("agent_template", atpl, ["template_id"])
    check_pk("subscription", asub, ["subscription_id"])
    check_pk("agent_app", aapp, ["app_id"])
    check_pk("seat_usage_month", aseat, ["month", "subscription_id"])
    check_pk("app_usage_daily", ausage, ["date", "app_id"])
    check_pk("agentops_monitor", aops, ["monitor_id"])
    check_pk("agent_billing_month", abill, ["month", "customer_name"])
    check_pk("project", project, ["project_id"])
    check_pk("milestone", milestone, ["milestone_id"])
    check_pk("sprint", sprint, ["sprint_id"])
    check_pk("task", task, ["task_id"])
    check_pk("bug", bug, ["bug_id"])
    check_pk("test_case", tcase, ["case_id"])
    check_pk("test_run", trun, ["run_id"])
    check_pk("deploy_record", deploy, ["deploy_id"])
    check_pk("acceptance", accept, ["acceptance_id"])
    check_pk("sla_record", sla, ["sla_id"])
    check_pk("change_order", change, ["change_id"])
    check_pk("model_version", mver, ["model_name", "version"])
    check_pk("experiment", exprec, ["exp_id"])
    check_pk("dataset", dset, ["dataset_id"])
    check_pk("revenue_monthly", revm, ["month", "business_line"])
    check_pk("revenue_detail", revd, ["month", "customer_name", "business_line"])
    check_pk("cost_record", cost, ["month", "cost_center"])
    check_pk("budget", budget, ["quarter", "department"])
    check_pk("salary_record", salary, ["employee_id", "month"])
    check_pk("attendance_monthly", attend, ["employee_id", "month"])
    check_pk("customer_satisfaction", satis, ["survey_id"])
    check_pk("project_cost", pcost, ["month", "project_id"])
    check_pk("sales_commission", commission, ["commission_id"])
    check_pk("purchase_request", purchase, ["request_id"])
    check_pk("training_record", training, ["record_id"])
    check_pk("expense_claim", expense, ["claim_id"])
    check_pk("cash_flow", cash, ["txn_id"])

    # 2 外键
    cust_names = {r["name"] for r in customer}
    # 资产（asset）：归属人外键 + 类别合法 + GPU 卡数与集群勾稽
    check_fk("asset", asset, "owner_name", {r["name"] for r in employee}, "员工")
    future_hire = [r["employee_id"] for r in employee if r["hire_date"] > ds(END_DAY)]
    if future_hire:
        errors.append(f"[时序] 入职日晚于数据右端点 {len(future_hire)} 人: {future_hire[:3]}")
    bad_cat = {r["category"] for r in asset} - {"GPU卡", "服务器", "笔记本", "办公设备"}
    if bad_cat:
        errors.append(f"[状态机] asset.category 非法: {bad_cat}")
    asset_gpu = sum(int(r["quantity"]) for r in asset if r["category"] == "GPU卡")
    cluster_cards = sum(int(r["total_cards"]) for r in gcluster)
    if asset_gpu != cluster_cards:
        errors.append(f"[勾稽] 资产 GPU 卡数 {asset_gpu} ≠ gpu_cluster 总卡数 {cluster_cards}")
    # 资产分类勾稽：GPU 卡组必须绑定集群且在用；非集群资产 = 1,706 - 1,570 = 136
    cl_ids_all = {r["cluster_id"] for r in gcluster}
    bad_usage = {r["usage_type"] for r in asset} - {"在用", "备件", "在途", "报废"}
    if bad_usage:
        errors.append(f"[状态机] asset.usage_type 非法: {bad_usage}")
    for r in asset:
        if r["category"] == "GPU卡":
            if r["cluster_id"] not in cl_ids_all:
                errors.append(f"[FK] 资产 {r['asset_id']} GPU 卡组未绑定集群: {r['cluster_id']}")
            if r["usage_type"] != "在用":
                errors.append(f"[状态机] 资产 {r['asset_id']} GPU 卡组状态应为在用: {r['usage_type']}")
        elif r["cluster_id"]:
            errors.append(f"[FK] 资产 {r['asset_id']} 非 GPU 资产不应绑定集群: {r['cluster_id']}")
        if (r["status"] == "报废") != (r["usage_type"] == "报废"):
            errors.append(f"[状态机] 资产 {r['asset_id']} status={r['status']} 与 usage_type={r['usage_type']} 不一致")
    asset_other = sum(int(r["quantity"]) for r in asset if r["category"] != "GPU卡")
    asset_all = sum(int(r["quantity"]) for r in asset)
    if asset_other != asset_all - cluster_cards:
        errors.append(f"[勾稽] 资产非集群 {asset_other} ≠ 总量 {asset_all} - 集群卡数 {cluster_cards}")
    lead_names = {r["name"] for r in lead}
    contract_ids = {r["contract_id"] for r in contract}
    order_ids = {r["order_id"] for r in order}
    inv_ids = {r["invoice_id"] for r in invoice}
    ten_ids = {r["tenant_id"] for r in tenant}
    check_fk("contract", contract, "customer_name", cust_names, "客户")
    check_fk("order", order, "contract_id", contract_ids, "合同")
    check_fk("order", order, "customer_name", cust_names, "客户")
    check_fk("invoice", invoice, "order_id", order_ids, "订单")
    check_fk("receipt", receipt, "invoice_id", inv_ids, "发票")
    for nm, rows in [("api_key", key), ("quota_plan", plan), ("api_usage_daily", usage),
                     ("api_billing_month", bill), ("api_incident", incident)]:
        check_fk(nm, rows, "tenant_id", ten_ids, "租户")
    check_fk("api_tenant", tenant, "customer_name", cust_names, "客户")
    check_fk("customer_service_rel", rel, "customer_name", cust_names | lead_names, "客户/线索")
    check_fk("customer_followup", fu, "target_name", cust_names | lead_names, "客户/线索")
    cl_ids = {r["cluster_id"] for r in gcluster}
    gord_ids = {r["order_id"] for r in gorder}
    check_fk("gpu_order", gorder, "cluster_id", cl_ids, "集群")
    check_fk("gpu_order", gorder, "customer_name", cust_names, "客户")
    check_fk("gpu_usage_daily", gusage, "order_id", gord_ids, "GPU 订单")
    check_fk("gpu_usage_daily", gusage, "cluster_id", cl_ids, "集群")
    check_fk("gpu_usage_daily", gusage, "customer_name", cust_names, "客户")
    check_fk("gpu_revenue_month", grev, "cluster_id", cl_ids, "集群")
    check_fk("gpu_cost_month", gcost, "cluster_id", cl_ids, "集群")
    check_fk("hardware_failure", gfail, "cluster_id", cl_ids, "集群")
    check_fk("training_job", tjob, "cluster_id", cl_ids, "集群")
    check_fk("training_job", tjob, "customer_name", cust_names, "客户")
    tpl_ids = {r["template_id"] for r in atpl}
    sub_ids = {r["subscription_id"] for r in asub}
    app_ids = {r["app_id"] for r in aapp}
    check_fk("subscription", asub, "customer_name", cust_names, "客户")
    check_fk("agent_app", aapp, "customer_name", cust_names, "客户")
    check_fk("agent_app", aapp, "template_id", tpl_ids, "模板")
    check_fk("agent_app", aapp, "subscription_id", sub_ids, "订阅")
    check_fk("seat_usage_month", aseat, "subscription_id", sub_ids, "订阅")
    check_fk("app_usage_daily", ausage, "app_id", app_ids, "应用")
    check_fk("app_usage_daily", ausage, "customer_name", cust_names, "客户")
    check_fk("agentops_monitor", aops, "customer_name", cust_names, "客户")
    check_fk("agent_billing_month", abill, "customer_name", cust_names, "客户")

    # 3 状态机合法值
    legal = {"contract": {"草签", "生效", "执行中", "验收中", "已到期", "已终止"},
             "order": {"待执行", "执行中", "已执行", "已作废"},
             "api_tenant": {"合作中", "试用中", "已到期"},
             "api_key": {"启用", "已吊销"}}
    sets = {"contract": contract, "order": order, "api_tenant": tenant, "api_key": key}
    for nm, ok in legal.items():
        bad = {r["status"] for r in sets[nm]} - ok
        if bad:
            errors.append(f"[状态机] {nm} 出现非法状态: {bad}")
    bad_mode = {r["billing_mode"] for r in tenant} - {"包量", "按量"}
    if bad_mode:
        errors.append(f"[状态机] api_tenant.billing_mode 非法: {bad_mode}")

    # 4 勾稽
    price_rows = defaultdict(list)
    for r in catalog:
        price_rows[r["model_name"]].append(r)
    plan_disc = {(p["tenant_id"], p["model_name"]): float(p["discount"] or 1.0)
                 for p in plan if p["billing_mode"] == "按量"}
    plan_fee = {(p["tenant_id"], p["model_name"]): float(p["annual_fee"] or 0)
                for p in plan if p["billing_mode"] == "包量"}
    ten = {t["tenant_id"]: t for t in tenant}

    n7 = 0
    for r in usage:
        tid, mdl, day = r["tenant_id"], r["model_name"], r["date"]
        amt = float(r["billed_amount"])
        if r["billing_mode"] == "包量":
            fee = plan_fee.get((tid, mdl), 0.0)
            if fee and abs(amt - fee / 365) > 0.02:
                errors.append(f"[勾稽⑦] 包量行 {tid}/{day}/{mdl} billed={amt} ≠ 年费/365={fee/365:.2f}")
            n7 += 1
            continue
        cands = [x for x in price_rows.get(mdl, []) if x["effective_from"] <= day and (not x["effective_to"] or day <= x["effective_to"])]
        if not cands:
            errors.append(f"[勾稽⑦] {day} 无 {mdl} 目录价")
            continue
        pr = max(cands, key=lambda x: x["effective_from"])
        calc = (int(r["tokens_in"]) / 1e6 * float(pr["price_input_per_1m"])
                + int(r["tokens_out"]) / 1e6 * float(pr["price_output_per_1m"])) * plan_disc.get((tid, mdl), 1.0)
        if abs(amt - calc) > 0.02:
            errors.append(f"[勾稽⑦] 按量行 {tid}/{day}/{mdl} billed={amt} ≠ 计算值 {calc:.2f}")
        n7 += 1
    # 勾稽②：日净额 == 月账单
    agg = defaultdict(float)
    for r in usage:
        agg[(r["date"][:7], r["tenant_id"], r["model_name"])] += float(r["billed_amount"])
    n2 = 0
    for b in bill:
        k = (b["month"], b["tenant_id"], b["model_name"])
        if k not in agg:
            errors.append(f"[勾稽②] 月账单无日明细: {k}")
            continue
        if abs(agg[k] - float(b["amount"])) > 0.05:
            errors.append(f"[勾稽②] {k} 日净 {agg[k]:.2f} ≠ 月账 {b['amount']}")
        n2 += 1
    # 错误数语义：error_count ≤ requests，且月错误率与 model_perf_month.error_rate 同量级
    perf_rate = defaultdict(list)
    for r in perf:
        perf_rate[r["month"]].append(float(r["error_rate"]))
    req_m, err_m = defaultdict(int), defaultdict(int)
    for r in usage:
        req, err = int(r["requests"]), int(r["error_count"])
        if err > req:
            errors.append(f"[勾稽] {r['date']}/{r['tenant_id']}/{r['model_name']} 错误数 {err} > 请求数 {req}")
        req_m[r["date"][:7]] += req
        err_m[r["date"][:7]] += err
    for mo, req in req_m.items():
        if not req:
            continue
        rate = err_m[mo] / req
        if not (0.0002 <= rate <= 0.02):
            errors.append(f"[勾稽] {mo} 日用量错误率 {rate:.4f} 越界（应 0.02%~2%）")
        ref = perf_rate.get(mo)
        if ref:
            avg = sum(ref) / len(ref)
            if not (avg * 0.4 <= rate <= avg * 2.0):
                errors.append(f"[勾稽] {mo} 日用量错误率 {rate:.4f} 与模型月性能 {avg:.4f} 不同量级")
    # 勾稽⑤：Σ回款 ≤ 发票 ≤ Σ订单发票（分期开票 / 分次回款按累计口径校验）
    ord_amt = {r["order_id"]: float(r["amount"]) for r in order}
    inv_amt = {r["invoice_id"]: float(r["amount"]) for r in invoice}
    inv_by_order = defaultdict(float)
    inv_cnt = defaultdict(int)
    for r in invoice:
        if r["order_id"]:
            inv_by_order[r["order_id"]] += float(r["amount"])
            inv_cnt[r["order_id"]] += 1
    for oid, s in inv_by_order.items():
        if s > ord_amt.get(oid, 0) + 0.01:
            errors.append(f"[勾稽⑤] 订单 {oid} 累计开票 {s:.2f} > 订单额 {ord_amt.get(oid, 0):.2f}")
    rec_by_inv = defaultdict(float)
    rec_cnt = defaultdict(int)
    for r in receipt:
        rec_by_inv[r["invoice_id"]] += float(r["amount"])
        rec_cnt[r["invoice_id"]] += 1
    for iid, s in rec_by_inv.items():
        if s > inv_amt.get(iid, 0) + 0.01:
            errors.append(f"[勾稽⑤] 发票 {iid} 累计回款 {s:.2f} > 发票额 {inv_amt.get(iid, 0):.2f}")
    # 发票口径：状态机 + 开票额 ≈ 营收 + 未开票/作废/回款覆盖
    bad_st = {r["status"] for r in invoice} - {"已开票", "未开票", "已作废"}
    if bad_st:
        errors.append(f"[状态机] invoice.status 非法: {bad_st}")
    bad_stage = {r["billing_stage"] for r in invoice} - {"预付款", "进度款", "验收款", "月结"}
    if bad_stage:
        errors.append(f"[状态机] invoice.billing_stage 非法: {bad_stage}")
    bad_inst = {r["installment"] for r in receipt} - {"1", "2"}
    if bad_inst:
        errors.append(f"[状态机] receipt.installment 非法: {bad_inst}")
    for r in invoice:
        if r["status"] == "未开票" and r["issued"]:
            errors.append(f"[状态机] 发票 {r['invoice_id']} 未开票却有开票日期")
        if r["status"] != "未开票" and not r["issued"]:
            errors.append(f"[状态机] 发票 {r['invoice_id']} 缺少开票日期")
        if r["order_id"] and r["source"] != "订单":
            errors.append(f"[状态机] 发票 {r['invoice_id']} 有订单但 source={r['source']}")
        if not r["order_id"] and (r["source"] != "月账单" or r["billing_stage"] != "月结"):
            errors.append(f"[状态机] 发票 {r['invoice_id']} 月账单票字段不一致: {r['source']}/{r['billing_stage']}")
    rev_span = sum(float(r["revenue"]) for r in revm if r["business_line"] == "合计")
    inv_issued_amt = sum(float(r["amount"]) for r in invoice if r["status"] == "已开票")
    inv_open_amt = sum(float(r["amount"]) for r in invoice if r["status"] == "未开票")
    if rev_span:
        cover = inv_issued_amt / rev_span
        if not (0.88 <= cover <= 1.10):
            errors.append(f"[勾稽⑤] 已开票额 {inv_issued_amt / 1e4:,.0f} 万 / 营收 {rev_span / 1e4:,.0f} 万 "
                          f"= {cover:.1%}，偏离 88%~110% 区间")
        if inv_open_amt > inv_issued_amt * 0.18:
            errors.append(f"[勾稽⑤] 未开票额 {inv_open_amt / 1e4:,.0f} 万 超过已开票额 18%")
    if not any(r["status"] == "已作废" for r in invoice):
        errors.append("[状态机] 发票缺少已作废（红冲）记录")
    due_cut = ds(END_DAY - timedelta(days=40))
    due = [r for r in invoice if r["status"] == "已开票" and r["issued"] <= due_cut]
    due_amt = sum(float(r["amount"]) for r in due)
    got_amt = sum(rec_by_inv.get(r["invoice_id"], 0.0) for r in due)
    if due_amt:
        rr = got_amt / due_amt
        if not (0.80 <= rr <= 0.99):
            errors.append(f"[勾稽⑤] 到期发票回款率 {rr:.1%} 越界（应 80%~99%）")
    # 分期开票 / 分次回款 / 部分回款 形态存在性
    n_multi_inv = sum(1 for v in inv_cnt.values() if v >= 2)
    if n_multi_inv < 20:
        errors.append(f"[分布] 分期开票订单仅 {n_multi_inv} 个，不足以体现部分开票")
    n_multi_rec = sum(1 for v in rec_cnt.values() if v >= 2)
    if n_multi_rec < 30:
        errors.append(f"[分布] 分次回款发票仅 {n_multi_rec} 张，不足以体现分次到账")
    n_partial = sum(1 for r in due
                    if 0 < rec_by_inv.get(r["invoice_id"], 0.0) < float(r["amount"]) - 1)
    if n_partial < 15:
        errors.append(f"[分布] 部分回款发票仅 {n_partial} 张（应 ≥15）")

    # 5 时序
    for r in contract:
        if not (r["sign_date"] <= r["start_date"] <= r["expiry_date"]):
            errors.append(f"[时序] 合同 {r['contract_id']} 日期倒挂")
    ord_sign = {r["order_id"]: r["order_date"] for r in order}
    for r in invoice:
        if r["issued"] and r["issued"] < ord_sign.get(r["order_id"], "0000"):
            errors.append(f"[时序] 发票 {r['invoice_id']} 早于订单")
    inv_issued = {r["invoice_id"]: r["issued"] for r in invoice}
    for r in receipt:
        if r["received"] < inv_issued.get(r["invoice_id"], "0000"):
            errors.append(f"[时序] 回款 {r['receipt_id']} 早于发票")

    # 6 日用量连续（access_date → END_DAY 每天每模型）
    tmodels = defaultdict(set)
    for p in plan:
        tmodels[p["tenant_id"]].add(p["model_name"])
    have = defaultdict(set)
    for r in usage:
        have[(r["tenant_id"], r["model_name"])].add(r["date"])
    n6 = 0
    lost_cust = {r["name"] for r in customer if r["cooperation_status"] == "流失"}
    for t in tenant:
        acc = d(t["access_date"])
        for mdl in tmodels.get(t["tenant_id"], set()):
            stop = END_DAY
            if t["customer_name"] in lost_cust:      # 流失客户：连续到停用日为止
                got = sorted(have[(t["tenant_id"], mdl)])
                stop = d(got[-1]) if got else acc
            dd = acc
            while dd <= stop:
                if ds(dd) not in have[(t["tenant_id"], mdl)]:
                    errors.append(f"[连续性] {t['customer_name']}/{mdl} 缺 {dd}")
                    if len(errors) > 30:
                        break
                dd = date.fromordinal(dd.toordinal() + 1)
                n6 += 1
            if len(errors) > 30:
                break
        if len(errors) > 30:
            break

    # 3.5 状态机（L2/L3）
    legal2 = {"gpu_order": {"待生效", "执行中", "已完成", "已取消"},
              "training_job": {"排队", "运行", "成功", "失败"},
              "agent_app": {"开发中", "已发布", "已下线"},
              "subscription": {"生效", "到期", "续订"},
              "gpu_cluster": {"在线", "维护中"}}
    sets2 = {"gpu_order": gorder, "training_job": tjob, "agent_app": aapp,
             "subscription": asub, "gpu_cluster": gcluster}
    for nm, ok in legal2.items():
        bad = {r["status"] for r in sets2[nm]} - ok
        if bad:
            errors.append(f"[状态机] {nm} 出现非法状态: {bad}")
    bad_src = {r["model_source"] for r in aapp} - {"平台统一服务", "客户自有租户"}
    if bad_src:
        errors.append(f"[状态机] agent_app.model_source 非法: {bad_src}")

    # ---------------- L2 GPU：卡时/金额/勾稽③/成本/时序/连续性
    ord_info = {r["order_id"]: r for r in gorder}
    g_agg = defaultdict(lambda: {"uh": 0.0, "rev": 0.0})
    n_g = 0
    for r in gusage:
        o = ord_info.get(r["order_id"])
        if not o:
            continue
        price = float(o["unit_price_per_card_hour"])
        ch, uh = float(r["card_hours"]), float(r["utilized_hours"])
        if abs(ch - int(r["cards"]) * 24) > 1e-6:
            errors.append(f"[勾稽③] {r['date']}/{r['order_id']} card_hours≠cards×24")
        if abs(uh + float(r["idle_hours"]) - ch) > 0.02:
            errors.append(f"[勾稽③] {r['date']}/{r['order_id']} idle+utilized≠card_hours")
        if uh > ch + 0.01:
            errors.append(f"[勾稽③] {r['date']}/{r['order_id']} utilized>card_hours")
        if ch and abs(float(r["utilization_rate"]) - uh / ch) > 0.005:
            errors.append(f"[勾稽③] {r['date']}/{r['order_id']} 利用率与卡时不一致")
        if abs(float(r["amount"]) - uh * price) > 0.05:
            errors.append(f"[勾稽③] {r['date']}/{r['order_id']} 金额≠卡时×单价")
        if not (o["start_date"] <= r["date"] <= (o["end_date"] or "9999-12-31")):
            errors.append(f"[时序] GPU 用量 {r['date']}/{r['order_id']} 超出订单周期")
        a = g_agg[r["date"][:7], r["cluster_id"]]
        a["uh"] += uh
        a["rev"] += float(r["amount"])
        n_g += 1
    n_g3 = 0
    for r in grev:
        k = (r["month"], r["cluster_id"])
        if k not in g_agg:
            errors.append(f"[勾稽③] {r['month']}/{r['cluster_id']} 月收入无日用量支撑")
            continue
        if abs(g_agg[k]["rev"] - float(r["revenue"])) > 0.05:
            errors.append(f"[勾稽③] {k} 日用量汇总 {g_agg[k]['rev']:.2f} ≠ 月收入 {r['revenue']}")
        if abs(g_agg[k]["uh"] - float(r["utilized_hours"])) > 0.05:
            errors.append(f"[勾稽③] {k} 利用卡时与月汇总不一致")
        n_g3 += 1
    for r in gcost:
        parts = sum(float(r[x]) for x in ("electricity_cost", "maintenance_cost", "rack_cost", "depreciation_cost"))
        if abs(parts - float(r["total_cost"])) > 0.05:
            errors.append(f"[成本] {r['month']}/{r['cluster_id']} 成本分项≠合计")
        if abs(float(r["revenue"]) - float(r["total_cost"])) > 0.05 and not float(r["revenue"]):
            errors.append(f"[成本] {r['month']}/{r['cluster_id']} 收入为空")
        gm = float(r["gross_margin"])
        if not (-1.5 <= gm <= 0.75):
            errors.append(f"[成本] {r['month']}/{r['cluster_id']} 毛利率 {gm} 越界")
    all_rev = sum(float(r["revenue"]) for r in gcost)
    all_cost = sum(float(r["total_cost"]) for r in gcost)
    if all_rev and not (0.15 <= (all_rev - all_cost) / all_rev <= 0.55):
        errors.append(f"[成本] 全期综合毛利率 {(all_rev - all_cost) / all_rev:.3f} 越界（应 15%~55%）")
    have_g = {(r["date"], r["order_id"]) for r in gusage}
    n_gc = 0
    for o in gorder:
        if o["status"] not in ("执行中", "已完成"):
            continue
        s = max(d(o["start_date"]), date(2025, 1, 1))     # 数据左端点：2025-01-01
        e = min(d(o["end_date"]) if o["end_date"] else END_DAY, END_DAY)
        dd = s
        while dd <= e:
            if (ds(dd), o["order_id"]) not in have_g:
                errors.append(f"[连续性] GPU 订单 {o['order_id']} 缺 {dd}")
                if len(errors) > 30:
                    break
            dd = date.fromordinal(dd.toordinal() + 1)
            n_gc += 1
        if len(errors) > 30:
            break
    for r in gorder:
        if r["end_date"] and r["end_date"] < r["start_date"]:
            errors.append(f"[时序] GPU 订单 {r['order_id']} 结束早于开始")

    # ---------------- L3 Agent：账单勾稽②/席位/超额/跨线 token/连续性
    t2cust = {t["tenant_id"]: t["customer_name"] for t in tenant}
    l1_tok = defaultdict(float)                 # (customer, month) -> L1 tokens
    for r in usage:
        c = t2cust.get(r["tenant_id"])
        if c:
            l1_tok[(c, r["date"][:7])] += int(r["tokens_in"]) + int(r["tokens_out"])
    app_src = {r["app_id"]: (r["model_source"], r["customer_name"]) for r in aapp}
    plat_run = defaultdict(float)
    byok_tok = defaultdict(float)
    for r in ausage:
        src, cust = app_src.get(r["app_id"], ("", ""))
        k = (cust, r["date"][:7])
        if src == "平台统一服务":
            plat_run[k] += int(r["runs"])
        else:
            byok_tok[k] += int(r["llm_tokens"])
        if int(r["success_runs"]) + int(r["error_runs"]) != int(r["runs"]):
            errors.append(f"[勾稽] {r['date']}/{r['app_id']} 成功+失败≠调用量")
        if int(r["runs"]) > 0 and int(r["llm_tokens"]) < int(r["runs"]):
            errors.append(f"[勾稽] {r['date']}/{r['app_id']} tokens < 调用量")
    # BYOK 跨线：应用 tokens ≤ 客户当月 L1 tokens ×30%
    n_byok = 0
    for (cust, mo), tok in byok_tok.items():
        base = l1_tok.get((cust, mo), 0.0)
        if base <= 0:
            errors.append(f"[跨线] BYOK 应用 {cust}/{mo} 无对应 L1 用量")
            continue
        if tok > base * 0.30 + 1:
            errors.append(f"[跨线] {cust}/{mo} BYOK tokens {tok:.0f} > L1 {base:.0f}×30%")
        n_byok += 1
    # 订阅摊销/席位/超额反算
    sub_map = {r["subscription_id"]: r for r in asub}
    sub_amort = defaultdict(float)
    seat_amort = defaultdict(float)
    inc_map = defaultdict(float)
    for r in asub:
        s, e = r["start_date"][:7], r["end_date"][:7]
        for mo in [f"{y}-{m:02d}" for (y, m) in MONTHS]:
            if s <= mo <= e:
                sub_amort[(r["customer_name"], mo)] += float(r["annual_fee"]) / 12
                seat_amort[(r["customer_name"], mo)] += float(r["seats"]) * float(r["seat_unit_price"]) / 12
                inc_map[(r["customer_name"], mo)] += float(r["included_runs_month"])
    ops_by = defaultdict(float)
    for r in aops:
        ops_by[(r["customer_name"], r["month"])] += float(r["fee_month"])
    n_ab = 0
    for r in abill:
        k = (r["customer_name"], r["month"])
        exp_over = max(0.0, plat_run.get(k, 0.0) - inc_map.get(k, 0.0)) * 0.30
        if abs(float(r["overage_amount"]) - exp_over) > 0.05:
            errors.append(f"[勾稽②] {k} 超额 {r['overage_amount']} ≠ 反算 {exp_over:.2f}")
        for col, ref, label in [("subscription_amount", sub_amort, "订阅摊销"),
                                ("seat_amount", seat_amort, "席位摊销"),
                                ("ops_amount", ops_by, "运维费")]:
            if abs(float(r[col]) - ref.get(k, 0.0)) > 0.05:
                errors.append(f"[勾稽②] {k} {label} {r[col]} ≠ 反算 {ref.get(k, 0.0):.2f}")
        tot = (float(r["subscription_amount"]) + float(r["seat_amount"])
               + float(r["overage_amount"]) + float(r["ops_amount"]))
        if abs(tot - float(r["amount"])) > 0.05:
            errors.append(f"[勾稽②] {k} 分项合计 {tot:.2f} ≠ 账单 {r['amount']}")
        n_ab += 1
    for r in aseat:
        s = sub_map.get(r["subscription_id"])
        if not s:
            continue
        if int(r["seats_active"]) > int(r["seats_total"]):
            errors.append(f"[勾稽] {r['month']}/{r['subscription_id']} 活跃席位>总席位")
        exp = float(r["seats_total"]) * float(s["seat_unit_price"]) / 12
        if abs(float(r["amount"]) - exp) > 0.05:
            errors.append(f"[勾稽] {r['month']}/{r['subscription_id']} 席位金额≠席位×单价/12")
        if not (s["start_date"][:7] <= r["month"] <= s["end_date"][:7]):
            errors.append(f"[时序] 席位 {r['month']}/{r['subscription_id']} 超出订阅周期")
    have_a = {(r["date"], r["app_id"]) for r in ausage}
    n_ac = 0
    for a in aapp:
        if a["status"] != "已发布":
            continue
        s = d(a["published"])
        sub_end = {r["subscription_id"]: r["end_date"] for r in asub}.get(a["subscription_id"], ds(END_DAY))
        e = min(d(a["offline"]) if a["offline"] else END_DAY, END_DAY, d(sub_end))
        dd = s
        while dd <= e:
            if (ds(dd), a["app_id"]) not in have_a:
                errors.append(f"[连续性] 应用 {a['app_id']} 缺 {dd}")
                if len(errors) > 30:
                    break
            dd = date.fromordinal(dd.toordinal() + 1)
            n_ac += 1
        if len(errors) > 30:
            break
    for a in aapp:
        if a["published"] and a["created"] > a["published"]:
            errors.append(f"[时序] 应用 {a['app_id']} 创建晚于发布")
        if a["offline"] and a["offline"] < a["published"]:
            errors.append(f"[时序] 应用 {a['app_id']} 下线早于发布")

    # ---------------- L4 解决方案：FK / 状态机 / 时序 / 合同额 / C0 互证
    pid_set = {r["project_id"] for r in project}
    emp_names = {r["name"] for r in employee}
    check_fk("project", project, "customer_name", cust_names, "客户")
    check_fk("project", project, "contract_id", contract_ids, "合同")
    check_fk("project", project, "pm_name", emp_names, "员工")
    for nm, rows in [("milestone", milestone), ("sprint", sprint), ("task", task), ("bug", bug),
                     ("test_case", tcase), ("test_run", trun), ("deploy_record", deploy),
                     ("acceptance", accept), ("sla_record", sla), ("change_order", change)]:
        check_fk(nm, rows, "project_id", pid_set, "项目")
    check_fk("task", task, "sprint_id", {r["sprint_id"] for r in sprint}, "迭代")
    check_fk("task", task, "assignee", emp_names, "员工")
    check_fk("bug", bug, "assignee", emp_names, "员工")
    check_fk("test_run", trun, "case_id", {r["case_id"] for r in tcase}, "用例")
    check_fk("test_run", trun, "executor", emp_names, "员工")

    legal4 = {"project": ("status", {"立项", "交付中", "验收中", "已验收", "已终止"}),
              "milestone": ("status", {"未开始", "已完成", "已延期"}),
              "task": ("status", {"待办", "进行中", "已完成"}),
              "bug": ("status", {"Open", "Fixing", "Closed", "Cancelled"}),
              "test_run": ("result", {"通过", "失败", "阻塞"}),
              "deploy_record": ("result", {"成功", "失败", "回滚"}),
              "acceptance": ("result", {"通过", "有保留通过", "整改"})}
    sets4 = {"project": project, "milestone": milestone, "task": task, "bug": bug,
             "test_run": trun, "deploy_record": deploy, "acceptance": accept}
    for nm, (col, ok) in legal4.items():
        bad = {r[col] for r in sets4[nm]} - ok
        if bad:
            errors.append(f"[状态机] {nm}.{col} 出现非法值: {bad}")

    pstart = {r["project_id"]: r["start"] for r in project}
    camt = {r["contract_id"]: float(r["total_amount"]) for r in contract}
    n_l4 = 0
    for r in project:
        if r["start"] > r["planned_end"]:
            errors.append(f"[时序] 项目 {r['project_id']} 开始晚于计划结束")
        if r["actual_end"] and (r["actual_end"] < r["start"] or r["actual_end"] > ds(END_DAY)):
            errors.append(f"[时序] 项目 {r['project_id']} 实际结束异常")
        if r["contract_id"] and float(r["recognized_amount"]) > camt.get(r["contract_id"], 0) + 1:
            errors.append(f"[勾稽] 项目 {r['project_id']} 确认收入 > 合同额")
        if r["status"] == "已验收" and not r["actual_end"]:
            errors.append(f"[状态机] 项目 {r['project_id']} 已验收但无 actual_end")
        n_l4 += 1
    for r in milestone:
        if r["plan_date"] < pstart.get(r["project_id"], "9999"):
            errors.append(f"[时序] 里程碑 {r['milestone_id']} 早于项目开始")
        if r["actual_date"] and r["actual_date"] < pstart.get(r["project_id"], "9999"):
            errors.append(f"[时序] 里程碑 {r['milestone_id']} 实际完成早于项目开始")
        # 状态与延期天数必须一致（已延期 ⇒ 天数>0 且 实际=计划+天数；其它 ⇒ 天数=0）
        delay = int(r["delay_days"])
        if r["status"] == "已延期":
            if delay <= 0:
                errors.append(f"[状态机] 里程碑 {r['milestone_id']} 已延期但 delay_days={delay}")
            elif not r["actual_date"]:
                errors.append(f"[状态机] 里程碑 {r['milestone_id']} 已延期但 actual_date 为空")
            else:
                exp = min(d(r["plan_date"]) + timedelta(days=delay), END_DAY)
                if abs((d(r["actual_date"]) - exp).days) > 1:
                    errors.append(f"[勾稽] 里程碑 {r['milestone_id']} 实际日期 {r['actual_date']} "
                                  f"≠ 计划 {r['plan_date']} + {delay} 天")
            if r["name"] not in ("上线试运行", "终验"):
                errors.append(f"[状态机] 里程碑 {r['milestone_id']} 延期出现在非终期节点: {r['name']}")
        else:
            if delay != 0:
                errors.append(f"[状态机] 里程碑 {r['milestone_id']} 状态 {r['status']} 但 delay_days={delay}")
            if r["status"] == "已完成" and not r["actual_date"]:
                errors.append(f"[状态机] 里程碑 {r['milestone_id']} 已完成但无 actual_date")
            if r["status"] == "未开始" and r["actual_date"]:
                errors.append(f"[状态机] 里程碑 {r['milestone_id']} 未开始却有 actual_date")
    n_delay = sum(1 for r in milestone if r["status"] == "已延期")
    vals = {int(r["delay_days"]) for r in milestone if r["status"] == "已延期"}
    if n_delay and len(vals) < 5:
        errors.append(f"[分布] 延期天数仅 {sorted(vals)}，分布过于离散不足 5 档")

    # ---------------- 跨表逻辑：合同到期 / GPU 订单闭环 / 人员时序 / 订阅覆盖 / 流失客户
    active_cids = {r["contract_id"] for r in project if r["status"] in ("交付中", "验收中", "立项")}
    stale = [r["contract_id"] for r in contract if r["status"] in ("执行中", "生效")
             and r["expiry_date"] < ds(END_DAY) and r["contract_id"] not in active_cids]
    if stale:
        errors.append(f"[状态机] 合同已过有效期仍执行中 {len(stale)} 张: {stale[:3]}")
    if any(not r["end_date"] for r in gorder):
        errors.append(f"[勾稽] GPU 订单缺结束日 {sum(1 for r in gorder if not r['end_date'])} 张")
    gsum = defaultdict(float)
    for r in gusage:
        gsum[r["order_id"]] += float(r["amount"])
    over = [r["order_id"] for r in gorder if r["order_id"] in gsum
            and gsum[r["order_id"]] > float(r["amount"]) + 1]
    if over:
        errors.append(f"[勾稽] GPU 日用量合计超订单额 {len(over)} 张: {over[:3]}")
    gspan = {r["order_id"]: (r["start_date"], r["end_date"]) for r in gorder}
    outspan = [r["order_id"] for r in gusage
               if r["order_id"] in gspan and not (gspan[r["order_id"]][0] <= r["date"] <= gspan[r["order_id"]][1])]
    if outspan:
        errors.append(f"[时序] GPU 日用量越出订单周期 {len(outspan)} 行")
    hire = {r["name"]: r["hire_date"] for r in employee}
    bad_hire = sum(1 for r in task if r["assignee"] in hire and hire[r["assignee"]] > r["created"])
    bad_hire += sum(1 for r in bug if r["assignee"] in hire and hire[r["assignee"]] > r["found_date"])
    bad_hire += sum(1 for r in project if r["pm_name"] in hire and hire[r["pm_name"]] > r["start"])
    if bad_hire:
        errors.append(f"[时序] 任务/缺陷/项目经理早于入职 {bad_hire} 条")
    sub_end = {r["subscription_id"]: (r["start_date"], r["end_date"]) for r in asub}
    app_sub = {r["app_id"]: r["subscription_id"] for r in aapp}
    bad_sub = sum(1 for r in aapp if r["subscription_id"] in sub_end
                  and not (sub_end[r["subscription_id"]][0] <= r["created"] <= sub_end[r["subscription_id"]][1]))
    bad_sub += sum(1 for r in ausage if app_sub.get(r["app_id"]) in sub_end
                   and not (sub_end[app_sub[r["app_id"]]][0] <= r["date"] <= sub_end[app_sub[r["app_id"]]][1]))
    if bad_sub:
        errors.append(f"[时序] 应用创建/用量越出订阅期 {bad_sub} 条")
    lost_names = {r["name"] for r in customer if r["cooperation_status"] == "流失"}
    bad_lost = [r["tenant_id"] for r in tenant if r["customer_name"] in lost_names and r["status"] != "已到期"]
    if bad_lost:
        errors.append(f"[状态机] 流失客户租户未终止 {len(bad_lost)} 个: {bad_lost[:3]}")
    bad_key = [r["key_id"] for r in key if r["status"] == "启用"
               and next((t["status"] for t in tenant if t["tenant_id"] == r["tenant_id"]), "") == "已到期"]
    if bad_key:
        errors.append(f"[状态机] 停用租户仍有启用密钥 {len(bad_key)} 个: {bad_key[:3]}")
    for p in project:
        if p["status"] != "已验收":
            continue
        bt = sum(1 for r in task if r["project_id"] == p["project_id"]
                 and r["status"] not in ("已完成", "已关闭", "已取消"))
        bm = sum(1 for r in milestone if r["project_id"] == p["project_id"]
                 and r["status"] in ("未开始", "进行中"))
        if bt or bm:
            errors.append(f"[状态机] 已验收项目 {p['project_id']} 仍有未完成任务 {bt} / 里程碑 {bm}")
    fc = {r["name"]: r["first_contract_date"] for r in customer}
    early = [r["contract_id"] for r in contract
             if r["sign_date"] < fc.get(r["customer_name"], "0000")]
    if early:
        errors.append(f"[时序] 合同签署早于客户首合同日 {len(early)} 张: {early[:3]}")

    # ---------------- 看板补数：佣金 / 采购 / 培训 / 成本项目分摊
    emp_names = {r["name"] for r in employee}
    check_fk("sales_commission", commission, "order_id", order_ids, "订单")
    check_fk("sales_commission", commission, "customer_name", cust_names, "客户")
    check_fk("sales_commission", commission, "sales", emp_names, "员工")
    over_c = [r["commission_id"] for r in commission
              if float(r["amount"]) > float(r["base_amount"]) * 0.05 + 0.01]
    if over_c:
        errors.append(f"[勾稽] 佣金超过订单额 5% {len(over_c)} 条: {over_c[:3]}")
    legal_c = {"已结算", "待结算"}
    if {r["status"] for r in commission} - legal_c:
        errors.append(f"[状态机] 佣金非法状态: {set(r['status'] for r in commission) - legal_c}")
    dept_rows = load("S0_主数据", "department")
    check_fk("purchase_request", purchase, "applicant", emp_names, "员工")
    check_fk("purchase_request", purchase, "department", {r["name"] for r in dept_rows}, "部门")
    legal_p = {"审批中", "已通过", "已驳回", "已到货"}
    if {r["status"] for r in purchase} - legal_p:
        errors.append(f"[状态机] 采购非法状态: {set(r['status'] for r in purchase) - legal_p}")
    bad_ap = [r["request_id"] for r in purchase if r["approved_date"] and r["approved_date"] < r["submit_date"]]
    if bad_ap:
        errors.append(f"[时序] 采购审批早于申请 {len(bad_ap)} 条: {bad_ap[:3]}")
    emp_by_id = {r["employee_id"]: r for r in employee}
    check_fk("training_record", training, "employee_id", set(emp_by_id), "员工")
    bad_t = [r["record_id"] for r in training
             if r["employee_id"] in emp_by_id
             and not (emp_by_id[r["employee_id"]]["hire_date"] <= r["date"] <= ds(END_DAY))
             or (r["employee_id"] in emp_by_id and emp_by_id[r["employee_id"]]["leave_date"]
                 and r["date"] > emp_by_id[r["employee_id"]]["leave_date"])]
    if bad_t:
        errors.append(f"[时序] 培训不在在职期间 {len(bad_t)} 条: {bad_t[:3]}")
    legal_t = {"已完成", "进行中"}
    if {r["status"] for r in training} - legal_t:
        errors.append(f"[状态机] 培训非法状态: {set(r['status'] for r in training) - legal_t}")
    check_fk("expense_claim", expense, "applicant", emp_names, "员工")
    check_fk("expense_claim", expense, "department", {r["name"] for r in dept_rows}, "部门")
    legal_e = {"已打款", "已通过", "审批中", "已驳回"}
    if {r["status"] for r in expense} - legal_e:
        errors.append(f"[状态机] 报销非法状态: {set(r['status'] for r in expense) - legal_e}")
    bad_e = [r["claim_id"] for r in expense
             if float(r["amount"]) <= 0
             or (r["approved_date"] and r["approved_date"] < r["submit_date"])
             or (r["paid_date"] and r["approved_date"] and r["paid_date"] < r["approved_date"])
             or r["submit_date"] > ds(END_DAY)]
    if bad_e:
        errors.append(f"[时序] 报销单日期/金额异常 {len(bad_e)} 条: {bad_e[:3]}")
    hire = {r["name"]: r["hire_date"] for r in employee}
    bad_h = [r["claim_id"] for r in expense
             if r["applicant"] in hire and r["submit_date"] < hire[r["applicant"]]]
    if bad_h:
        errors.append(f"[时序] 报销申请人尚未入职 {len(bad_h)} 条: {bad_h[:3]}")
    bad_h2 = [r["request_id"] for r in purchase
              if r["applicant"] in hire and r["submit_date"] < hire[r["applicant"]]]
    if bad_h2:
        errors.append(f"[时序] 采购申请人尚未入职 {len(bad_h2)} 条: {bad_h2[:3]}")
    # 资金流水：余额链、方向合法、与回款/薪酬/报销勾稽
    legal_dir = {"收入", "支出"}
    if {r["direction"] for r in cash} - legal_dir:
        errors.append(f"[状态机] 资金流水方向非法: {set(r['direction'] for r in cash) - legal_dir}")
    run = None
    for r in cash:
        amt, sign = float(r["amount"]), (1 if r["direction"] == "收入" else -1)
        run = float(r["balance"]) if run is None else run + sign * amt
        if abs(run - float(r["balance"])) > 1:
            errors.append(f"[勾稽] {r['txn_id']} 余额链断: 期望 {run:.2f} 实为 {r['balance']}")
            break
        if float(r["balance"]) < 0:
            errors.append(f"[区间] {r['txn_id']} 余额为负 {r['balance']}")
            break
    cash_in = defaultdict(float)
    for r in cash:
        if r["category"] == "客户回款":
            cash_in[r["date"][:7]] += float(r["amount"])
    rec_m = defaultdict(float)
    for r in receipt:
        rec_m[r["received"][:7]] += float(r["amount"])
    for mo, v in rec_m.items():
        if abs(cash_in.get(mo, 0.0) - v) > 1:
            errors.append(f"[勾稽] {mo} 资金流水回款 {cash_in.get(mo, 0):.0f} ≠ 回款表 {v:.0f}")
    ref_ids = {r["request_id"] for r in purchase}
    bad_ref = [r["txn_id"] for r in cash if r["ref_id"] and r["ref_id"] not in ref_ids]
    if bad_ref:
        errors.append(f"[FK] cash_flow.ref_id 未命中 {len(bad_ref)} 条: {bad_ref[:3]}")
    by_mo = defaultdict(dict)
    for r in cost:
        by_mo[r["month"]][r["cost_center"]] = float(r["amount"])
    rev_map = {r["month"]: float(r["revenue"]) for r in revm if r["business_line"] == "合计"}
    for mo, centers in by_mo.items():
        rev = rev_map.get(mo, 0.0)
        pbt = rev - (sum(centers.values()) - centers.get("所得税费用", 0.0))
        expect = max(0.0, round(pbt * 0.15, 2))
        if abs(centers.get("所得税费用", 0.0) - expect) > 1:
            errors.append(f"[勾稽] {mo} 所得税 {centers.get('所得税费用', 0):.0f} ≠ 利润总额×15% {expect:.0f}")
        margin = (rev - sum(centers.values())) / rev if rev else 0
        if not (-0.35 <= margin <= 0.45):
            errors.append(f"[区间] {mo} 净利率 {margin:.1%} 越界（-35%~45%）")
    proj_ids = {r["project_id"] for r in project}
    check_fk("project_cost", pcost, "project_id", proj_ids, "项目")
    sol_cost = {r["month"]: float(r["direct_cost"]) for r in revm if r["business_line"] == "解决方案"}
    pc_m = defaultdict(float)
    for r in pcost:
        pc_m[r["month"]] += float(r["amount"])
    for mo, v in pc_m.items():
        if abs(v - sol_cost.get(mo, 0.0)) > 1:
            errors.append(f"[勾稽] {mo} 项目成本分摊 {v:.0f} ≠ 解决方案 direct_cost {sol_cost.get(mo, 0):.0f}")
    for r in task:
        if not (pstart.get(r["project_id"], "0000") <= r["created"] <= ds(END_DAY)):
            errors.append(f"[时序] 任务 {r['task_id']} created 越界")
    case_created = {r["case_id"]: r["created"] for r in tcase}
    for r in trun:
        if r["run_date"] < case_created.get(r["case_id"], "9999"):
            errors.append(f"[时序] 执行 {r['run_id']} 早于用例创建")
    for r in sla:
        if r["month"] > "2026-11":
            errors.append(f"[时序] SLA {r['sla_id']} 月份超出账单口径")

    # ---------------- R0 研发层
    check_fk("experiment", exprec, "dataset_name", {r["dataset_name"] for r in dset}, "数据集")
    check_fk("experiment", exprec, "engineer_name", emp_names, "员工")
    mvk = {(r["model_name"], r["version"]) for r in mver}
    for r in exprec:
        if (r["model_name"], r["target_version"]) not in mvk:
            errors.append(f"[FK] 实验 {r['exp_id']} 版本未在 model_version")
        if r["started"] > r["finished"]:
            errors.append(f"[时序] 实验 {r['exp_id']} 结束早于开始")
    for r in mver:
        if r["release_date"] > ds(END_DAY):
            errors.append(f"[时序] 模型版本 {r['model_name']} {r['version']} 发布日期越界")

    # ---------------- C0 公司层：勾稽①⑥⑧⑨ + 权限/边界
    check_fk("revenue_detail", revd, "customer_name", cust_names, "客户")
    check_fk("salary_record", salary, "employee_id", {r["employee_id"] for r in employee}, "员工")
    check_fk("attendance_monthly", attend, "employee_id", {r["employee_id"] for r in employee}, "员工")
    check_fk("customer_satisfaction", satis, "customer_name", cust_names, "客户")
    dept_names = {r["name"] for r in load("S0_主数据", "department")}
    check_fk("budget", budget, "department", dept_names, "部门")
    lvl_by_emp = {r["employee_id"]: r["level"] for r in employee}

    line_sum, total_row = defaultdict(float), {}
    for r in revm:
        if r["business_line"] == "合计":
            total_row[r["month"]] = float(r["revenue"])
        else:
            line_sum[r["month"]] += float(r["revenue"])
    if set(total_row) != set(line_sum):
        errors.append("[勾稽①] revenue_monthly 合计行与分线行月份不一致")
    for m, v in total_row.items():
        if abs(line_sum.get(m, 0.0) - v) > 0.05:
            errors.append(f"[勾稽①] {m} 分线合计 {line_sum.get(m, 0):.2f} ≠ 合计行 {v:.2f}")
        if m > "2026-11":
            errors.append(f"[边界] revenue_monthly 出现 12 月数据: {m}")
    dd2 = defaultdict(float)
    for r in revd:
        dd2[r["month"]] += float(r["amount"])
    for m, v in total_row.items():
        if abs(dd2.get(m, 0.0) - v) > 1.0:
            errors.append(f"[勾稽⑥] {m} Σrevenue_detail {dd2.get(m, 0):.2f} ≠ 合计 {v:.2f}")
    # 解决方案线 = Σ 项目确认收入（按客户）
    sol_cust, proj_cust = defaultdict(float), defaultdict(float)
    for r in revd:
        if r["business_line"] == "解决方案":
            sol_cust[r["customer_name"]] += float(r["amount"])
    for r in project:
        proj_cust[r["customer_name"]] += float(r["recognized_amount"])
    for c in set(sol_cust) | set(proj_cust):
        if abs(sol_cust.get(c, 0.0) - proj_cust.get(c, 0.0)) > 1.0:
            errors.append(f"[勾稽] {c} 解决方案线 {sol_cust.get(c, 0):.2f} ≠ 项目确认 {proj_cust.get(c, 0):.2f}")

    # ⑧ 成本侧：人力=Σsalary、GPU机房=Σgpu_cost_month、分项非负
    sal_m = defaultdict(float)
    for r in salary:
        sal_m[r["month"]] += float(r["total_cost"])
    gpu_c = defaultdict(float)
    for r in gcost:
        gpu_c[r["month"]] += float(r["total_cost"])
    hum, gcc = defaultdict(float), defaultdict(float)
    for r in cost:
        if float(r["amount"]) < 0:
            errors.append(f"[成本] {r['month']}/{r['cost_center']} 金额为负")
        if r["cost_center"] == "人力成本":
            hum[r["month"]] += float(r["amount"])
        elif r["cost_center"] == "GPU机房成本":
            gcc[r["month"]] += float(r["amount"])
    for m, v in hum.items():
        if abs(v - sal_m.get(m, 0.0)) > 1.0:
            errors.append(f"[勾稽⑧] {m} 人力成本 {v:.2f} ≠ Σsalary {sal_m.get(m, 0):.2f}")
    for m, v in gcc.items():
        if abs(v - gpu_c.get(m, 0.0)) > 1.0:
            errors.append(f"[勾稽⑧] {m} GPU机房成本 {v:.2f} ≠ Σgpu_cost_month {gpu_c.get(m, 0):.2f}")
    # ⑨ 分线毛利率区间
    for ln, lo, hi in [("大模型API", 0.60, 0.90), ("Agent平台", 0.55, 0.85), ("GPU算力", 0.15, 0.55),
                       ("解决方案", 0.20, 0.35), ("其他", 0.20, 0.45)]:
        rev_ln = sum(float(r["revenue"]) for r in revm if r["business_line"] == ln)
        cost_ln = sum(float(r["direct_cost"]) for r in revm if r["business_line"] == ln)
        if not rev_ln:
            errors.append(f"[勾稽⑨] 分线 {ln} 无收入")
            continue
        gm = (rev_ln - cost_ln) / rev_ln
        if not (lo <= gm <= hi):
            errors.append(f"[勾稽⑨] {ln} 毛利率 {gm:.3f} 越界（应 {lo}~{hi}）")
    # 薪资敏感行：仅高管
    for r in salary:
        if r["sensitive"] == "1" and lvl_by_emp.get(r["employee_id"]) != "M9":
            errors.append(f"[权限] {r['employee_id']}/{r['month']} sensitive 行非高管")
    # 预算使用率自洽 + 市场部 2026Q3 超支（剧情线）
    over_market = False
    for r in budget:
        b, a = float(r["budget_amount"]), float(r["actual_amount"])
        if b and abs(float(r["usage_rate"]) - a / b) > 0.001:
            errors.append(f"[勾稽] {r['quarter']}/{r['department']} 使用率与金额不一致")
        if r["department"] == "市场部" and r["quarter"] == "2026Q3" and a > b:
            over_market = True
    if not over_market:
        errors.append("[剧情] 市场部 2026Q3 预算超支未体现（应为 115%）")

    # 7 收入对齐（manifest）
    try:
        import yaml
        man = yaml.safe_load((BASE / "数据字典.yaml").read_text(encoding="utf-8"))
        worst = 0.0
        for row in man["revenue_reconciliation"]["api_target_vs_actual"]:
            worst = max(worst, abs(row["dev_pct"]))
        if worst > 0.5:
            errors.append(f"[收入对齐] API 最大月度偏差 {worst}% > 0.5%")
        worst_g = max(abs(r["dev_pct"]) for r in man["revenue_reconciliation"]["gpu_target_vs_actual"])
        if worst_g > 2.0:
            errors.append(f"[收入对齐] GPU 最大月度偏差 {worst_g}% > 2%")
        worst_a = max(abs(r["dev_pct"]) for r in man["revenue_reconciliation"]["agent_target_vs_actual"])
        if worst_a > 0.5:
            errors.append(f"[收入对齐] Agent 最大月度偏差 {worst_a}% > 0.5%")
        worst_s = max(abs(r["dev_pct"]) for r in man["revenue_reconciliation"]["solution_target_vs_actual"])
        if worst_s > 0.5:
            errors.append(f"[收入对齐] 解决方案最大月度偏差 {worst_s}% > 0.5%")
        worst_t = max(abs(r["dev_pct"]) for r in man["revenue_reconciliation"]["total_target_vs_actual"])
        if worst_t > 0.8:
            errors.append(f"[收入对齐] 总营收最大月度偏差 {worst_t}% > 0.8%")
        actual = {p.stem for p in BASE.rglob("*.csv") if "N0_叙事层" not in p.parts}
        listed = {cn_name(k) for k in man["tables"]}
        if actual - listed:
            errors.append(f"[manifest] 表清单缺少: {actual - listed}")
    except Exception as e:
        errors.append(f"[manifest] 读取失败: {e}")

    # 9 展示名规范
    for r in customer + contract + tenant:
        if "（" not in r.get("display", ""):
            errors.append(f"[展示名] {r.get('customer_id') or r.get('contract_id') or r.get('tenant_id')} display 缺编码")
    for nm, rows in [("gpu_cluster", gcluster), ("gpu_order", gorder), ("hardware_failure", gfail),
                     ("agent_template", atpl), ("subscription", asub), ("agent_app", aapp),
                     ("agent_billing_month", abill), ("agentops_monitor", aops)]:
        for r in rows:
            if "（" not in r.get("display", ""):
                errors.append(f"[展示名] {nm} display 缺编码: {r.get('display', '')}")

    # ---------------- N0 叙事层 + 评测题库
    n0 = BASE / "N0_叙事层"
    try:
        import yaml
        idx = yaml.safe_load((n0 / "叙事索引.yaml").read_text(encoding="utf-8"))
        cnt = idx["counts"]
        for k, lo in [("meetings", 18), ("sop", 10), ("reviews", 6), ("faqs", 20),
                      ("reports", 4), ("eval_questions", 114)]:
            if cnt.get(k, 0) < lo:
                errors.append(f"[N0] {k} 数量 {cnt.get(k, 0)} < {lo}")
        for doc in idx["documents"]:
            if not (BASE / doc["file"]).exists():
                errors.append(f"[N0] 文档缺失: {doc['file']}")
            if doc["words"] < 400:
                errors.append(f"[N0] 文档过短: {doc['file']} {doc['words']} 字")
            for p in doc["people"]:
                if p not in emp_names:
                    errors.append(f"[N0] 文档人名未命中员工表: {doc['file']} -> {p}")
        if sum(d["words"] for d in idx["documents"]) < 15000:
            errors.append("[N0] 叙事正文总量不足 1.5 万字")
    except Exception as e:
        errors.append(f"[N0] 索引读取失败: {e}")
    for rel in ("L1_大模型API平台/logs/网关限流日志样例.log",
                "L2_GPU算力/logs/GPU诊断日志样例.log",
                "L1_大模型API平台/logs/API慢请求日志样例.log",
                "L3_Agent平台/logs/应用错误日志样例.log"):
        if not (BASE / rel).exists():
            errors.append(f"[N0] 日志样例缺失: {rel}")
    faq_p = n0 / "常见问题.csv"
    if not faq_p.exists():
        errors.append("[N0] 常见问题.csv 缺失")
    else:
        if not faq_p.read_bytes().startswith(b"\xef\xbb\xbf"):
            errors.append("[N0] 常见问题.csv 缺少 UTF-8 BOM")
        with open(faq_p, encoding="utf-8-sig", newline="") as f:
            faq_rows = list(csv.DictReader(f))
        if len(faq_rows) < 20:
            errors.append(f"[N0] FAQ 条数 {len(faq_rows)} < 20")
    ev_files = sorted((BASE / "评测题库").glob("评测题库_*题.yaml"))
    ev_p = ev_files[-1] if ev_files else BASE / "评测题库" / "评测题库_114题.yaml"
    n_eval = 0
    try:
        import yaml
        ev = yaml.safe_load(ev_p.read_text(encoding="utf-8"))
        qs = ev["questions"]
        n_eval = len(qs)
        if ev["total"] != 114 or n_eval != 114:
            errors.append(f"[eval] 题目总数 {n_eval} ≠ 114")
        cat_cnt = defaultdict(int)
        for q in qs:
            cat_cnt[q["category"]] += 1
            if not q.get("expected") or not q.get("tolerance") or not q.get("sources"):
                errors.append(f"[eval] {q['id']} 缺期望答案/容差/来源")
        for cat, want in ev["matrix"].items():
            if cat_cnt.get(cat, 0) != want:
                errors.append(f"[eval] 题型 {cat} 数量 {cat_cnt.get(cat, 0)} ≠ {want}")
    except Exception as e:
        errors.append(f"[eval] 题库读取失败: {e}")

    # ---------------- 多格式样例（方案 §6.7：结构化 CSV + 真实形态 md/jsonl/log/xlsx）
    fmt_req = [
        ("L1_大模型API平台/logs/网关限流日志样例.log", "log", 20),
        ("L1_大模型API平台/exports/API账单_2026-11.jsonl", "jsonl", 10),
        ("L1_大模型API平台/exports/API用量_2026-11-11.jsonl", "jsonl", 10),
        ("L2_GPU算力/logs/GPU诊断日志样例.log", "log", 20),
        ("L2_GPU算力/exports/GPU卡时_2026-11-11.jsonl", "jsonl", 10),
        ("L2_GPU算力/exports/硬件故障_2026.jsonl", "jsonl", 10),
        ("L3_Agent平台/exports/Agent账单_2026-11.jsonl", "jsonl", 10),
        ("L3_Agent平台/客户成功案例集.md", "md", 20),
        ("L4_行业解决方案/exports/项目状态_2026-11.jsonl", "jsonl", 10),
        ("L4_行业解决方案/验收报告_国家电网巡检一期.md", "md", 20),
        ("L4_行业解决方案/项目周报_2026-11.md", "md", 20),
    ]
    import json
    n_fmt = 0
    for rel, kind, minlines in fmt_req:
        p = BASE / rel
        if not p.exists():
            errors.append(f"[格式] 缺少样例: {rel}")
            continue
        txt = p.read_text(encoding="utf-8")
        lines = txt.splitlines()
        n_fmt += 1
        if len(lines) < minlines:
            errors.append(f"[格式] {rel} 行数 {len(lines)} < {minlines}")
        if kind == "md" and len(txt) < 600:
            errors.append(f"[格式] {rel} 正文过短（{len(txt)} 字符）")
        if kind == "jsonl":
            for ln in lines[:60]:
                try:
                    json.loads(ln)
                except Exception:
                    errors.append(f"[格式] {rel} 非合法 JSONL: {ln[:40]}")
                    break
    fmt = defaultdict(int)
    for p in BASE.rglob("*"):
        if p.is_file():
            fmt[p.suffix] += 1

    # ---------------- Word / PDF 交付文档
    office_req = [
        ("L4_行业解决方案/验收报告_国家电网巡检一期.docx", 15_000),
        ("L4_行业解决方案/验收报告_国家电网巡检一期.pdf", 2_500),
        ("L4_行业解决方案/项目周报_2026-11.docx", 8_000),
        ("N0_叙事层/reviews/机房故障复盘_张北掉卡.docx", 8_000),
        ("N0_叙事层/reviews/机房故障复盘_张北掉卡.pdf", 2_500),
        ("N0_叙事层/sop/API接入规范_v1.2.docx", 8_000),
        ("N0_叙事层/sop/API接入规范_v1.2.pdf", 2_500),
        ("N0_叙事层/reports/经营月报_2026-10.docx", 8_000),
        ("N0_叙事层/reports/经营月报_2026-10.pdf", 2_500),
    ]
    n_office = 0
    for rel, minsize in office_req:
        p = BASE / rel
        if not p.exists():
            errors.append(f"[格式] 缺少 Word/PDF: {rel}")
            continue
        n_office += 1
        if p.stat().st_size < minsize:
            errors.append(f"[格式] {rel} 文件过小（{p.stat().st_size} 字节）")

    # ---------------- 合同扫描件 PDF
    scan_dir = BASE / "S0_主数据" / "合同扫描件"
    scans = sorted(scan_dir.glob("*.pdf")) if scan_dir.exists() else []
    with open(BASE / "S0_主数据" / "合同.csv", encoding="utf-8-sig", newline="") as f:
        n_contract = sum(1 for _ in csv.DictReader(f))
    n_scan = len(scans)
    if n_scan != n_contract:
        errors.append(f"[格式] 合同扫描件 {n_scan} 份 ≠ 合同表 {n_contract} 份（应逐份生成）")
    for p in scans:
        if p.stat().st_size < 40_000:
            errors.append(f"[格式] {p.name} 文件过小（{p.stat().st_size} 字节）")
    if scans:
        raw = scans[0].read_bytes()
        if raw.count(b"/Type /Page") - raw.count(b"/Type /Pages") < 2:
            errors.append("[格式] 合同扫描件页数不足 2 页")

    # ---------------- 附件挂接 + Excel 台账（多格式链路）
    with open(BASE / "S0_主数据" / "合同.csv", encoding="utf-8-sig", newline="") as f:
        crows = list(csv.DictReader(f))
    miss_scan = [r["contract_id"] for r in crows
                 if not r.get("scan_file") or not (BASE / "S0_主数据" / r["scan_file"]).exists()]
    if miss_scan:
        errors.append(f"[附件] 合同 scan_file 未命中 {len(miss_scan)} 份: {miss_scan[:3]}")
    rep = [r for r in accept if r.get("report_file")]
    if len(rep) < 5:
        errors.append(f"[附件] 验收单 report_file 仅 {len(rep)} 行（应 ≥5）")
    for r in rep:
        if not (BASE / "L4_行业解决方案" / r["report_file"]).exists():
            errors.append(f"[附件] 验收报告缺失: {r['report_file']}")
    for rel in ("C0_公司层/客户营收明细_2026-11.xlsx", "S0_主数据/发票台账_2026.xlsx",
                "C0_公司层/预算执行_2026Q3.xlsx"):
        p = BASE / rel
        if not p.exists():
            errors.append(f"[格式] 缺少 Excel 台账: {rel}")
        elif p.stat().st_size < 4_000:
            errors.append(f"[格式] Excel 台账过小: {rel}")

    print(f"校验完成：{sum(stats.values())} 行 | 勾稽⑦ {n7} | 勾稽② {n2 + n_ab} | 勾稽③ {n_g3} | "
          f"GPU 卡时 {n_g} · 连续 {n_gc} | Agent 账单 {n_ab} · 连续 {n_ac} | 跨线 BYOK {n_byok} | "
          f"L4 项目 {n_l4} · 任务 {len(task)} · 用例执行 {len(trun)} | C0 月 {len(total_row)} | "
          f"叙事 {len(idx['documents'])} 篇 · 题库 {n_eval} 题 | 多格式 {n_fmt} 份 · Word/PDF {n_office} 份 · "
          f"合同扫描件 {n_scan} 份 {dict(fmt)}")
    if errors:
        print(f"FAILED：{len(errors)} 个问题")
        for e in errors[:30]:
            print(" ", e)
        sys.exit(1)
    print("PASSED：0 error")


if __name__ == "__main__":
    main()

# -*- coding: utf-8 -*-
"""test_semantic.py — S1 语义层契约测试（10 类）

三条红线：
  1. 每类 ≥1 个可分组维度 + ≥1 个度量（无金额类型用 cnt）；
  2. 每类 3 条 gold（分组 / 度量 / 过滤），全部比对图谱真值 SQL，不用弱断言；
  3. 未声明的类型/维度/度量/字段/关系、越权类型、非法聚合 → 编译期必须拒绝。

用法：
  .\\.venv\\Scripts\\python.exe dsh\\test_semantic.py
"""
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("KG_DB", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "db", "ai_company_v2.db"))
os.environ["KG_LLM_ENABLED"] = "0"

from dsh.kg_config import perm_clause                # noqa: E402
from dsh.kg_spec import SEMANTIC, SpecError, run     # noqa: E402

DB = os.environ["KG_DB"]
_conn = sqlite3.connect(DB)
_conn.row_factory = sqlite3.Row
_passed = _failed = 0


def check(name, ok, detail=""):
    global _passed, _failed
    if ok:
        _passed += 1
        print(f"  ✅ {name}" + (f"  {detail}" if detail else ""))
    else:
        _failed += 1
        print(f"  ❌ {name}  {detail}")


def _approx(a, b):
    if a is None or b is None:
        return a == b
    return abs(float(a) - float(b)) <= max(1e-6, abs(float(b)) * 1e-4)


def _truth(role, otype, sql_fmt, extra=(), mapping=None):
    """跑真值 SQL。模板里 __PERM__ 是行级权限片段，? 依次为 otype、权限值、extra。"""
    clause, cp = perm_clause(role, alias="t")
    sql = sql_fmt.replace("__PERM__", clause)
    rows = [dict(r) for r in _conn.execute(sql, [otype, *cp, *extra]).fetchall()]
    if mapping and rows and "grp" in rows[0]:
        for r in rows:
            r["grp"] = mapping.get(r["grp"], r["grp"])
    return rows


def _cmp_scalar(spec_rows, truth_rows):
    if not spec_rows or not truth_rows:
        return not spec_rows and not truth_rows
    return _approx(spec_rows[0].get("value"), truth_rows[0].get("value"))


def _cmp_group(spec_rows, truth_rows, mapping=None):
    def to_map(rows):
        out = {}
        for r in rows:
            g = r.get("grp")
            if mapping:
                g = mapping.get(g, g)
            out[g] = r.get("value")
        return out
    a, b = to_map(spec_rows), to_map(truth_rows)
    return a.keys() == b.keys() and all(_approx(v, b[k]) for k, v in a.items())


def _dept_map():
    return {r[0]: r[1] for r in _conn.execute(
        "SELECT object_id, name FROM object_instance WHERE object_type='department'")}


COUNT_GROUP = "SELECT COUNT(*) AS value, {expr} AS grp FROM object_instance t " \
              "WHERE t.object_type=? AND __PERM__ {extra} GROUP BY grp ORDER BY value DESC LIMIT 100"
COUNT_ALL = "SELECT COUNT(*) AS value FROM object_instance t " \
            "WHERE t.object_type=? AND __PERM__ {extra}"
SUM_ONE = "SELECT SUM(CAST({expr} AS REAL)) AS value FROM object_instance t " \
          "WHERE t.object_type=? AND __PERM__ {extra}"
MAX_ONE = "SELECT MAX(CAST({expr} AS REAL)) AS value FROM object_instance t " \
          "WHERE t.object_type=? AND __PERM__ {extra}"


def jp(field):
    return f"json_extract(t.properties,'$.{field}')"


print("\n=== 1. 10 类语义声明完整性 ===")
EXPECT = {"commission", "contract", "customer", "order", "employee", "department",
          "model", "experiment", "bug", "asset", "incident"}
missing = EXPECT - set(SEMANTIC)
check("SEMANTIC 覆盖 11 个核心类型（含 revenue_monthly）",
      not missing, f"缺 {sorted(missing)}")
for t in sorted(EXPECT):
    sem = SEMANTIC.get(t) or {}
    check(f"{t} 至少 1 个维度", bool(sem.get("dimensions")), str(list((sem.get("dimensions") or {}))[:3]))
    check(f"{t} 至少 1 个度量（无金额则 cnt）",
          "measures" in sem and isinstance(sem["measures"], dict),
          "cnt" if not sem.get("measures") else "有度量")

# ============================================================
# gold：(说明, 角色, spec, 真值SQL, 额外参数, 分组?, 映射)
# ============================================================
GOLDS = [
    # commission
    ("commission 分组 status", "sales",
     {"object_type": "commission", "agg": "count", "group_by": "status"},
     COUNT_GROUP.format(expr=jp("status"), extra=""), (), True, None),
    ("commission 度量 amount", "sales",
     {"object_type": "commission", "agg": "sum", "measure": "amount"},
     SUM_ONE.format(expr=jp("amount"), extra=""), (), False, None),
    ("commission 过滤 已发放", "sales",
     {"object_type": "commission", "agg": "count",
      "filters": [{"field": "status", "op": "eq", "value": "已发放"}]},
     COUNT_ALL.format(extra="AND " + jp("status") + "='已发放'"), (), False, None),
    # contract
    ("contract 分组 cont_type", "sales",
     {"object_type": "contract", "agg": "count", "group_by": "cont_type"},
     COUNT_GROUP.format(expr=jp("cont_type"), extra=""), (), True, None),
    ("contract 度量 total_amount", "sales",
     {"object_type": "contract", "agg": "sum", "measure": "total_amount"},
     SUM_ONE.format(expr=jp("total_amount"), extra=""), (), False, None),
    ("contract 过滤 执行中", "sales",
     {"object_type": "contract", "agg": "count",
      "filters": [{"field": "status", "op": "eq", "value": "执行中"}]},
     COUNT_ALL.format(extra="AND " + jp("status") + "='执行中'"), (), False, None),
    # customer
    ("customer 分组 industry", "sales",
     {"object_type": "customer", "agg": "count", "group_by": "industry"},
     COUNT_GROUP.format(expr=jp("industry"), extra=""), (), True, None),
    ("customer 度量 cnt", "sales",
     {"object_type": "customer", "agg": "count"},
     COUNT_ALL.format(extra=""), (), False, None),
    ("customer 过滤 华东", "sales",
     {"object_type": "customer", "agg": "count",
      "filters": [{"field": "region", "op": "eq", "value": "华东"}]},
     COUNT_ALL.format(extra="AND " + jp("region") + "='华东'"), (), False, None),
    # order
    ("order 分组 ord_type", "sales",
     {"object_type": "order", "agg": "count", "group_by": "ord_type"},
     COUNT_GROUP.format(expr=jp("ord_type"), extra=""), (), True, None),
    ("order 度量 quantity", "sales",
     {"object_type": "order", "agg": "sum", "measure": "quantity"},
     SUM_ONE.format(expr=jp("quantity"), extra=""), (), False, None),
    ("order 过滤 已交付", "sales",
     {"object_type": "order", "agg": "count",
      "filters": [{"field": "status", "op": "eq", "value": "已交付"}]},
     COUNT_ALL.format(extra="AND " + jp("status") + "='已交付'"), (), False, None),
    # employee（分组/过滤带默认在职口径）
    ("employee 分组 dept_code", "admin",
     {"object_type": "employee", "agg": "count", "group_by": "dept_code"},
     COUNT_GROUP.format(expr=jp("dept_code"), extra="AND " + jp("status") + "='在职'"),
     (), True, "dept"),
    ("employee 度量 cnt", "admin",
     {"object_type": "employee", "agg": "count"},
     COUNT_ALL.format(extra=""), (), False, None),
    ("employee 过滤 研发中心", "admin",
     {"object_type": "employee", "agg": "count",
      "filters": [{"field": "department_name", "op": "like", "value": "研发中心"}]},
     "SELECT COUNT(*) AS value FROM object_instance t "
     "JOIN relation_instance r ON r.from_type='employee' AND r.from_id=t.object_id "
     "AND r.relation_type='belongs_to' AND r.to_type='department' "
     "JOIN object_instance d ON d.object_type='department' AND d.object_id=r.to_id "
     "WHERE t.object_type=? AND __PERM__ AND " + jp("status") + "='在职' AND d.name LIKE ?",
     ("%研发中心%",), False, None),
    # department
    ("department 分组 status", "admin",
     {"object_type": "department", "agg": "count", "group_by": "status"},
     COUNT_GROUP.format(expr=jp("status"), extra=""), (), True, None),
    ("department 度量 cnt", "admin",
     {"object_type": "department", "agg": "count"},
     COUNT_ALL.format(extra=""), (), False, None),
    ("department 过滤 团队名", "admin",
     {"object_type": "department", "agg": "count",
      "filters": [{"field": "team_name", "op": "like", "value": "大模型组"}]},
     "SELECT COUNT(*) AS value FROM object_instance t "
     "JOIN relation_instance r ON r.from_type='team' AND r.to_type='department' "
     "AND r.to_id=t.object_id AND r.relation_type='belongs_to' "
     "JOIN object_instance tm ON tm.object_type='team' AND tm.object_id=r.from_id "
     "WHERE t.object_type=? AND __PERM__ AND tm.name LIKE ?",
     ("%大模型组%",), False, None),
    # model
    ("model 分组 category", "rd",
     {"object_type": "model", "agg": "count", "group_by": "category"},
     COUNT_GROUP.format(expr=jp("category"), extra=""), (), True, None),
    ("model 度量 max params_billion", "rd",
     {"object_type": "model", "agg": "max", "measure": "params_billion"},
     MAX_ONE.format(expr=jp("params_billion"), extra=""), (), False, None),
    ("model 过滤 自研", "rd",
     {"object_type": "model", "agg": "count",
      "filters": [{"field": "license", "op": "eq", "value": "自研"}]},
     COUNT_ALL.format(extra="AND " + jp("license") + "='自研'"), (), False, None),
    # experiment
    ("experiment 分组 method", "rd",
     {"object_type": "experiment", "agg": "count", "group_by": "method"},
     COUNT_GROUP.format(expr=jp("method"), extra=""), (), True, None),
    ("experiment 度量 cost_total", "rd",
     {"object_type": "experiment", "agg": "sum", "measure": "cost_total"},
     SUM_ONE.format(expr=jp("cost_total"), extra=""), (), False, None),
    ("experiment 过滤 accuracy>90", "rd",
     {"object_type": "experiment", "agg": "count",
      "filters": [{"field": "accuracy", "op": "gt", "value": 90}]},
     COUNT_ALL.format(extra="AND CAST(" + jp("accuracy") + " AS REAL) > 90"), (), False, None),
    # bug（活跃口径 = status NOT IN Closed/Cancelled）
    ("bug 分组 severity（活跃）", "rd",
     {"object_type": "bug", "agg": "count", "group_by": "severity",
      "filters": [{"field": "status", "op": "not_in", "value": ["Closed", "Cancelled"]}]},
     COUNT_GROUP.format(expr=jp("severity"),
                        extra="AND " + jp("status") + " NOT IN ('Closed','Cancelled')"),
     (), True, None),
    ("bug 度量 cnt", "rd",
     {"object_type": "bug", "agg": "count"},
     COUNT_ALL.format(extra=""), (), False, None),
    ("bug 过滤 项目 PRJ-0001", "rd",
     {"object_type": "bug", "agg": "count",
      "filters": [{"field": "proj_code", "op": "eq", "value": "PRJ-0001"}]},
     COUNT_ALL.format(extra="AND " + jp("proj_code") + "='PRJ-0001'"), (), False, None),
    # asset
    ("asset 分组 asset_type", "admin",
     {"object_type": "asset", "agg": "count", "group_by": "asset_type"},
     COUNT_GROUP.format(expr=jp("asset_type"), extra=""), (), True, None),
    ("asset 度量 cost", "admin",
     {"object_type": "asset", "agg": "sum", "measure": "cost"},
     SUM_ONE.format(expr=jp("cost"), extra=""), (), False, None),
    ("asset 过滤 维修中", "admin",
     {"object_type": "asset", "agg": "count",
      "filters": [{"field": "status", "op": "eq", "value": "维修中"}]},
     COUNT_ALL.format(extra="AND " + jp("status") + "='维修中'"), (), False, None),
    # incident
    ("incident 分组 severity", "rd",
     {"object_type": "incident", "agg": "count", "group_by": "severity"},
     COUNT_GROUP.format(expr=jp("severity"), extra=""), (), True, None),
    ("incident 度量 downtime_min", "rd",
     {"object_type": "incident", "agg": "sum", "measure": "downtime_min"},
     SUM_ONE.format(expr=jp("downtime_min"), extra=""), (), False, None),
    ("incident 过滤 已复盘", "rd",
     {"object_type": "incident", "agg": "count",
      "filters": [{"field": "is_postmortem", "op": "eq", "value": "是"}]},
     COUNT_ALL.format(extra="AND " + jp("is_postmortem") + "='是'"), (), False, None),
]

print("\n=== 2. 每类 gold 题（分组 / 度量 / 过滤）对真值 SQL ===")
dmap = _dept_map()
for label, role, spec, sql, params, is_group, mapping in GOLDS:
    spec_run = dict(spec, limit=100) if is_group and "limit" not in spec else spec
    try:
        rows = run(spec_run, role)
    except Exception as e:                                   # noqa: BLE001
        check(label, False, f"执行异常 {e}")
        continue
    map_ = dmap if mapping == "dept" else None
    truth = _truth(role, spec["object_type"], sql, params, map_)
    ok = _cmp_group(rows, truth, map_) if is_group else _cmp_scalar(rows, truth)
    detail = f"spec={rows[:2]} 真值={truth[:2]}"
    check(label, ok, "" if ok else detail)

print("\n=== 3. 非法 spec 编译期拒绝（≥30 条）===")
BAD = [
    ("未声明类型", "boss", {"object_type": "spaceship", "agg": "count"}),
    ("越权 commission@rd", "rd", {"object_type": "commission", "agg": "count"}),
    ("越权 experiment@sales", "sales", {"object_type": "experiment", "agg": "count"}),
    ("越权 asset@sales", "sales", {"object_type": "asset", "agg": "count"}),
    ("越权 incident@sales", "sales", {"object_type": "incident", "agg": "count"}),
    ("越权 contract@admin", "admin", {"object_type": "contract", "agg": "count"}),
    ("越权 customer@admin", "admin", {"object_type": "customer", "agg": "count"}),
    ("维度未声明 contract.module", "sales",
     {"object_type": "contract", "agg": "count", "group_by": "module"}),
    ("维度未声明 order.channel", "sales",
     {"object_type": "order", "agg": "count", "group_by": "channel"}),
    ("维度未声明 employee.email", "admin",
     {"object_type": "employee", "agg": "count", "group_by": "email"}),
    ("维度未声明 experiment.gpu_count", "rd",
     {"object_type": "experiment", "agg": "count", "group_by": "gpu_count"}),
    ("维度未声明 bug.assignee_emp", "rd",
     {"object_type": "bug", "agg": "count", "group_by": "assignee_emp"}),
    ("维度未声明 incident.root_cause", "rd",
     {"object_type": "incident", "agg": "count", "group_by": "root_cause"}),
    ("维度未声明 asset.owner_emp", "admin",
     {"object_type": "asset", "agg": "count", "group_by": "owner_emp"}),
    ("度量未声明 contract.profit", "sales",
     {"object_type": "contract", "agg": "sum", "measure": "profit"}),
    ("度量未声明 order.cost", "sales",
     {"object_type": "order", "agg": "sum", "measure": "cost"}),
    ("度量未声明 experiment.total_amount", "rd",
     {"object_type": "experiment", "agg": "sum", "measure": "total_amount"}),
    ("度量未声明 asset.downtime_min", "admin",
     {"object_type": "asset", "agg": "sum", "measure": "downtime_min"}),
    ("度量未声明 incident.cost", "rd",
     {"object_type": "incident", "agg": "sum", "measure": "cost"}),
    ("度量未声明 model.total_amount", "rd",
     {"object_type": "model", "agg": "sum", "measure": "total_amount"}),
    ("度量未声明 bug.amount", "rd",
     {"object_type": "bug", "agg": "sum", "measure": "amount"}),
    ("过滤字段未声明 contract.sign_date", "sales",
     {"object_type": "contract", "agg": "count",
      "filters": [{"field": "sign_date", "op": "gt", "value": 1}]}),
    ("过滤字段未声明 bug.created_date", "rd",
     {"object_type": "bug", "agg": "count",
      "filters": [{"field": "created_date", "op": "gt", "value": "2026-01-01"}]}),
    ("过滤字段未声明 asset.owner_emp", "admin",
     {"object_type": "asset", "agg": "count",
      "filters": [{"field": "owner_emp", "op": "eq", "value": "EMP-0001"}]}),
    ("过滤字段未声明 incident.learnings", "rd",
     {"object_type": "incident", "agg": "count",
      "filters": [{"field": "learnings", "op": "like", "value": "文档"}]}),
    ("过滤字段未声明 employee.email", "admin",
     {"object_type": "employee", "agg": "count",
      "filters": [{"field": "email", "op": "like", "value": "@"}]}),
    ("过滤字段未声明 experiment.gpu_count", "rd",
     {"object_type": "experiment", "agg": "count",
      "filters": [{"field": "gpu_count", "op": "gt", "value": 8}]}),
    ("关系未声明 contract.invoice_name", "sales",
     {"object_type": "contract", "agg": "count",
      "filters": [{"field": "invoice_name", "op": "like", "value": "x"}]}),
    ("关系未声明 order.project_name", "sales",
     {"object_type": "order", "agg": "count",
      "filters": [{"field": "project_name", "op": "like", "value": "x"}]}),
    ("关系未声明 bug.model_name", "rd",
     {"object_type": "bug", "agg": "count",
      "filters": [{"field": "model_name", "op": "like", "value": "x"}]}),
    ("关系未声明 asset.customer_name", "admin",
     {"object_type": "asset", "agg": "count",
      "filters": [{"field": "customer_name", "op": "like", "value": "x"}]}),
    ("非法聚合 median", "sales",
     {"object_type": "contract", "agg": "median", "measure": "total_amount"}),
    ("聚合缺 measure", "sales",
     {"object_type": "contract", "agg": "sum"}),
    ("维度字段用数值 op", "sales",
     {"object_type": "contract", "agg": "count",
      "filters": [{"field": "status", "op": "gt", "value": 1}]}),
]
rejected = 0
for label, role, spec in BAD:
    try:
        run(spec, role)
        check(label, False, "竟然放行")
    except SpecError:
        rejected += 1
        check(label, True)
check(f"拒绝率 {rejected}/{len(BAD)}", rejected == len(BAD))

print("\n=== 4. 语义层扩展：虚拟维度 / 产品度量 / compare 多跳 ===")
# 4.1 GPU 型号是虚拟维度：gpu_usage 只有 gpu_code，型号在关联的 gpu_pool.model 上
gpu_truth = dict(_conn.execute(
    "SELECT json_extract(g.properties,'$.model') m, "
    "       SUM(CAST(json_extract(u.properties,'$.cost_amount') AS REAL)) c "
    "FROM relation_instance r "
    "JOIN object_instance u ON u.object_type='gpu_usage' AND u.object_id=r.from_id "
    "JOIN object_instance g ON g.object_type='gpu_pool' AND g.object_id=r.to_id "
    "WHERE r.relation_type='uses' AND r.from_type='gpu_usage' GROUP BY m").fetchall())
rows = run({"object_type": "gpu_usage", "agg": "sum", "measure": "cost_amount",
            "group_by": "gpu_model", "limit": 30}, "rd")
got = {r["grp"]: r["value"] for r in rows}
check("gpu_model 虚拟维度：型号数与真值一致", len(got) == len(gpu_truth),
      f"{len(got)} vs {len(gpu_truth)}")
check("gpu_model 虚拟维度：各型号成本正确",
      all(abs(got.get(k, 0) - v) < 1 for k, v in gpu_truth.items()),
      str([f"{k}:{got.get(k)}≠{v}" for k, v in gpu_truth.items() if abs(got.get(k, 0) - v) >= 1][:3]))

# 4.2 虚拟维度合并后平均必须加权（不是各资源池均值的均值）
avg_truth = dict(_conn.execute(
    "SELECT json_extract(g.properties,'$.model') m, "
    "       AVG(CAST(json_extract(u.properties,'$.cost_amount') AS REAL)) c "
    "FROM relation_instance r "
    "JOIN object_instance u ON u.object_type='gpu_usage' AND u.object_id=r.from_id "
    "JOIN object_instance g ON g.object_type='gpu_pool' AND g.object_id=r.to_id "
    "WHERE r.relation_type='uses' AND r.from_type='gpu_usage' GROUP BY m").fetchall())
rows = run({"object_type": "gpu_usage", "agg": "avg", "measure": "cost_amount",
            "group_by": "gpu_model", "limit": 30}, "rd")
got = {r["grp"]: r["value"] for r in rows}
check("虚拟维度 avg 按记录数加权",
      all(got.get(k) is not None and abs(got[k] - v) < 1 for k, v in avg_truth.items()),
      str([f"{k}:{got.get(k)}≠{v}" for k, v in avg_truth.items() if got.get(k) is None or abs(got[k] - v) >= 1][:3]))

# 4.3 product 新增年度营收度量（唯一的产品级口径）
p_truth = _conn.execute(
    "SELECT SUM(CAST(json_extract(properties,'$.revenue_2026') AS REAL)) "
    "FROM object_instance WHERE object_type='product'").fetchone()[0]
rows = run({"object_type": "product", "agg": "sum", "measure": "revenue_2026",
            "limit": 1}, "boss")
check("product.revenue_2026 合计对真值",
      rows and abs((rows[0]["value"] or 0) - p_truth) < 1,
      f"{rows[0]['value'] if rows else None} vs {p_truth}")

# 4.4 compare 多跳：客户 ← 订单 → 订单行 → 产品，末端去重后比较
cmp_truth = _conn.execute(
    "SELECT COUNT(*) FROM object_instance c WHERE c.object_type='customer' "
    "AND (SELECT SUM(x.v) FROM (SELECT DISTINCT p.object_id oid, "
    "   CAST(json_extract(p.properties,'$.revenue_2026') AS REAL) v "
    "   FROM relation_instance r0 "
    "   JOIN relation_instance r1 ON r1.from_type='order' AND r1.to_type='order_line' "
    "     AND r1.relation_type='includes' AND r1.from_id=r0.from_id "
    "   JOIN object_instance ol ON ol.object_type='order_line' AND ol.object_id=r1.to_id "
    "   JOIN relation_instance r2 ON r2.from_type='order_line' AND r2.to_type='product' "
    "     AND r2.relation_type='includes' AND r2.from_id=ol.object_id "
    "   JOIN object_instance p ON p.object_type='product' AND p.object_id=r2.to_id "
    "   WHERE r0.relation_type='for' AND r0.from_type='order' "
    "     AND r0.to_type='customer' AND r0.to_id=c.object_id) x) > "
    " (SELECT SUM(CAST(json_extract(k.properties,'$.total_amount') AS REAL)) "
    "  FROM relation_instance rc JOIN object_instance k "
    "  ON k.object_type='contract' AND k.object_id=rc.from_id "
    "  WHERE rc.relation_type='signed_with' AND rc.to_type='customer' "
    "    AND rc.to_id=c.object_id)").fetchone()[0]
rows = run({"mode": "compare", "object_type": "customer",
            "left": {"relation": "product", "measure": "revenue_2026"},
            "right": {"relation": "contract", "measure": "total_amount"},
            "op": "gt", "limit": 5}, "sales")
check("compare 支持 3 跳关系且末端去重", len(rows) == cmp_truth,
      f"{len(rows)} vs {cmp_truth}")

# 4.5 compare 仍拒绝未声明关系/度量
for label, spec in [
    ("compare 拒绝未声明关系", {"mode": "compare", "object_type": "customer",
                                 "left": {"relation": "soul", "measure": "total_amount"},
                                 "right": {"relation": "contract", "measure": "total_amount"}}),
    ("compare 拒绝未声明度量", {"mode": "compare", "object_type": "customer",
                                "left": {"relation": "contract", "measure": "revenue_2026"},
                                "right": {"relation": "order", "measure": "total_amount"}}),
]:
    try:
        run(spec, "sales")
        check(label, False, "竟然放行")
    except SpecError:
        check(label, True)

print(f"\n结果：{_passed}/{_passed + _failed} 通过")
_conn.close()
sys.exit(0 if _failed == 0 else 1)

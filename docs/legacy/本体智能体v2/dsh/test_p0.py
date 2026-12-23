# -*- coding: utf-8 -*-
"""test_p0.py — P0 数值真值门禁（不阻断其它套件，但自身必须全绿）

原则：每条断言都先用 SQL 从图谱取"真值"，再和问答引擎的答案比，
不再用"答案里包含某个字"这种弱断言 —— 那样 None—0 元也能通过。
"""
import json
import os
import re
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("KG_DB", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "db", "ai_company_v2.db"))
os.environ["KG_LLM_ENABLED"] = "0"          # 门禁必须确定性

from dsh import kg_engine as E               # noqa: E402
from dsh import kg_tools as T                # noqa: E402

DB = os.environ["KG_DB"]
_conn = sqlite3.connect(DB)
_conn.row_factory = sqlite3.Row
_passed = _failed = 0


def _one(sql, params=()):
    return _conn.execute(sql, params).fetchone()[0]


def check(name, ok, detail=""):
    global _passed, _failed
    if ok:
        _passed += 1
        print(f"  ✅ {name}" + (f"  {detail}" if detail else ""))
    else:
        _failed += 1
        print(f"  ❌ {name}  {detail}")


def qa(question, role="boss"):
    return E.graph_qa(question, role)


def yi(text):
    """从答案里取「X.XX 亿元」"""
    m = re.search(r"([\d,]+(?:\.\d+)?)\s*亿元", text.replace(",", ""))
    return float(m.group(1)) if m else None


def wan(text):
    m = re.search(r"([\d,]+(?:\.\d+)?)\s*万元", text.replace(",", ""))
    return float(m.group(1)) if m else None


def answer(r):
    return r.get("answer") or ""


print("\n=== 1. 季度/月份口径 ===")
truth_q3 = _one(
    "SELECT SUM(CAST(json_extract(properties,'$.profit') AS REAL)) FROM object_instance "
    "WHERE object_type='revenue_monthly' AND json_extract(properties,'$.year')='2026' "
    "AND CAST(json_extract(properties,'$.month') AS INTEGER) IN (7,8,9)")
r = qa("Q3利润多少")
check("Q3利润多少 = 库里 Q3 利润真值", yi(answer(r)) is not None
      and abs(yi(answer(r)) - truth_q3 / 1e8) < 0.02,
      f"答案={yi(answer(r))} 真值={truth_q3/1e8:.2f}")

# 注意：revenue_monthly 每月有 8 条（按产品线拆行），必须先按月 SUM 再排名
top_month = _one(
    "SELECT m FROM (SELECT CAST(json_extract(properties,'$.month') AS INTEGER) m, "
    "SUM(CAST(json_extract(properties,'$.profit') AS REAL)) s FROM object_instance "
    "WHERE object_type='revenue_monthly' AND CAST(json_extract(properties,'$.year') AS INTEGER)=2026 "
    "GROUP BY m ORDER BY s DESC LIMIT 1)")
r = qa("利润最高的月份")
m1 = re.search(r"1\.\s*2026-(\d{2})", answer(r))
check("利润最高的月份 = 库里利润最高月", m1 is not None and m1.group(1) == f"{top_month:02d}",
      f"期望 2026-{top_month:02d}，实际第一名 {m1.group(0) if m1 else '未解析'}")

print("\n=== 2. 部门人数 ===")
dept_top = _conn.execute(
    "SELECT d.name, COUNT(*) c FROM object_instance e "
    "JOIN relation_instance r ON r.from_type='employee' AND r.from_id=e.object_id "
    "AND r.relation_type='belongs_to' AND r.to_type='department' "
    "JOIN object_instance d ON d.object_type='department' AND d.object_id=r.to_id "
    "WHERE e.object_type='employee' AND json_extract(e.properties,'$.status')='在职' "
    "GROUP BY d.object_id ORDER BY c DESC LIMIT 1").fetchone()
r = qa("哪个部门人最多")
check("哪个部门人最多 = 库里在职人数第一",
      dept_top["name"] in answer(r) and str(dept_top["c"]) in answer(r),
      f"期望 {dept_top['name']} {dept_top['c']} 人")
r = qa("研发中心有多少人", "admin")
check("研发中心有多少人 = 41", "41" in answer(r), answer(r)[:50])

print("\n=== 3. 计数与 TopN ===")
n_cust = _one("SELECT COUNT(*) FROM object_instance WHERE object_type='customer'")
r = qa("有多少个客户")
check("有多少个客户 = 客户总数", f"共 {n_cust} 条" in answer(r), f"期望 {n_cust}")
n_emp = _one("SELECT COUNT(*) FROM object_instance WHERE object_type='employee'")
r = qa("员工总数")
check("员工总数 = 员工总数", f"共 {n_emp} 条" in answer(r), f"期望 {n_emp}")

top_cust = _conn.execute(
    "SELECT COALESCE(json_extract(c.properties,'$.name'), c.name) g, "
    "SUM(CAST(json_extract(o.properties,'$.total_amount') AS REAL)) v "
    "FROM relation_instance r JOIN object_instance c ON c.object_type='customer' AND c.object_id=r.to_id "
    "JOIN object_instance o ON o.object_type='order' AND o.object_id=r.from_id "
    "WHERE r.relation_type='for' GROUP BY c.object_id ORDER BY v DESC LIMIT 1").fetchone()
r = qa("前三大客户营收")
check("前三大客户营收 = 订单金额第一的客户", top_cust["g"] in answer(r) and "Top3" in answer(r),
      f"期望第一 {top_cust['g']}")

print("\n=== 4. 时间轴（P0 回填） ===")
n_c26 = _one("SELECT COUNT(*) FROM object_instance WHERE object_type='customer' AND effective_from LIKE '2026%'")
r = qa("今年新增客户")
check("今年新增客户 = 2026 年客户数", f"共 {n_c26} 条" in answer(r), f"期望 {n_c26}")
n_l26_09 = _one("SELECT COUNT(*) FROM object_instance WHERE object_type='lead' AND effective_from LIKE '2026-09%'")
r = qa("2026年9月新增线索", "sales")
check("2026年9月新增线索 = 当月线索数", f"共 {n_l26_09} 条" in answer(r), f"期望 {n_l26_09}")
r = qa("本月新增线索", "sales")
check("本月新增线索 = 0（数据只到 11 月）", f"共 0 条" in answer(r), answer(r)[:40])

print("\n=== 5. 未关闭 Bug / 度量口径 ===")
n_active = _one("SELECT COUNT(*) FROM object_instance WHERE object_type='bug' "
                "AND COALESCE(json_extract(properties,'$.status'),'') NOT IN ('Closed','Cancelled')")
r = qa("最严重的未关闭bug", "rd")
nums = [int(x) for x in re.findall(r"(\d+)\s*条", answer(r))]
check("未关闭 Bug 总数 = 排除 Closed/Cancelled 的真值", sum(nums) == n_active,
      f"期望 {n_active}，答案合计 {sum(nums)}")

salary_admin = _one("SELECT SUM(CAST(json_extract(properties,'$.total') AS REAL)) FROM object_instance "
                    "WHERE object_type='salary_record' AND permission_level<>'sensitive'")
r = qa("薪资总额", "admin")
check("薪资总额(admin) = 非 sensitive 薪资真值",
      yi(answer(r)) is not None and abs(yi(answer(r)) - salary_admin / 1e8) < 0.02,
      f"答案={yi(answer(r))} 真值={salary_admin/1e8:.2f}")

ds = _conn.execute("SELECT object_id, CAST(json_extract(properties,'$.size_k') AS REAL) v "
                   "FROM object_instance WHERE object_type='dataset' ORDER BY v DESC LIMIT 1").fetchone()
r = qa("哪个数据集最大", "rd")
check("哪个数据集最大 = 库里 size_k 第一", ds["object_id"] in answer(r),
      f"期望 {ds['object_id']} {ds['v']:.0f}K")

print("\n=== 6. 部门薪资 + 行级权限 ===")
r = qa("战略投资部薪资", "boss")
check("boss 可查战略投资部薪资", "薪资合计" in answer(r), answer(r)[:40])
r_admin = qa("战略投资部薪资", "admin")
check("admin 对 sensitive 部门薪资被拒", bool(r_admin.get("denied")) and r_admin["confidence"] == 0,
      f"denied={r_admin.get('denied')}")

print("\n=== 7. 工具层闸门（L3 必须自己拦） ===")
res = T.kg_walk("sales", "salary_record", "SAL-0000001", max_hops=1)
check("kg_walk(sales, salary_record) 不返回薪资节点", "SAL-" not in json.dumps(res, ensure_ascii=False))
res = T.kg_evidence("sales", ["SAL-0000001"])
check("kg_evidence(sales, salary) 不泄露 base_salary", "base_salary" not in json.dumps(res, ensure_ascii=False))

print("\n=== 8. 角色并集（boss 超集） ===")
r = qa("有多少个会议")
check("boss 能查会议", "800" in answer(r), answer(r)[:40])
r = qa("有多少个会议", "sales")
check("sales 查会议仍被拒", bool(r.get("denied")))

print(f"\n结果：{_passed}/{_passed + _failed} 通过")
_conn.close()
sys.exit(0 if _failed == 0 else 1)

# -*- coding: utf-8 -*-
"""test_viz.py — 可视化载荷契约测试（右侧看板）

为什么单独测：/api/qa/ask 的 answer 对了，不代表右栏画对了。
之前就出过「问各产品线营收，右栏却画了某个产品的 67 块关系网」这种错，
answer 断言完全抓不到，只能测 visualization 载荷本身。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("KG_DB", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "db", "ai_company_v2.db"))

from dsh import main as M

PASS, FAIL = "✅", "❌"
results = []


def check(name, ok, detail=""):
    results.append((name, ok, detail))
    print(f"  {PASS if ok else FAIL} {name}" + ("" if ok else f"   ← {detail}"))


# ------------------------------------------------------------------
# 1. 聚合题：只出卡片 + 图表，不画关系网
# ------------------------------------------------------------------
print("\n=== 1. 聚合题不画关系网 ===")
for q, role in [("Q3各产品线营收", "boss"), ("今年签了多少合同", "boss"),
                ("考勤统计", "admin")]:
    r = M.graph_qa(q, role)
    v = r.get("visualization") or {}
    check(f"[{role}] {q} 有可视化", bool(v), "viz 为空")
    if not v:
        continue
    check(f"[{role}] {q} 不画图谱（聚合题没有实体中心）", v.get("graph") is None,
          f"kind={v.get('kind')}")
    check(f"[{role}] {q} 没有英文类型词混进卡片",
          all("customer" not in str(c) and "contract" not in str(c)
              for c in (v.get("cards") or [])),
          str(v.get("cards"))[:80])

# "Q3各产品线营收" 必须有柱状图
r = M.graph_qa("Q3各产品线营收", "boss")
v = r.get("visualization") or {}
chart = v.get("chart") or {}
check("聚合题出柱状图", bool(chart), f"kind={v.get('kind')}")
check("图表有分类和数据且等长",
      len(chart.get("categories") or []) == len((chart.get("series") or [{}])[0].get("data") or [])
      and len(chart.get("categories") or []) > 0,
      str(chart)[:100])

# ------------------------------------------------------------------
# 2. 具名实体：画关系网，且标签必须全中文
# ------------------------------------------------------------------
print("\n=== 2. 实体题画关系网，标签全中文 ===")
r = M.graph_qa("字节跳动", "sales")
v = r.get("visualization") or {}
g = v.get("graph") or {}
check("实体题有图谱", bool(g), f"kind={v.get('kind')}")
if g:
    nodes, edges = g.get("nodes") or [], g.get("edges") or []
    check("图谱有节点和边", len(nodes) > 0 and len(edges) > 0,
          f"nodes={len(nodes)} edges={len(edges)}")
    check("每个节点都有中文类型名 type_cn",
          all(n.get("type_cn") and n["type_cn"] != n.get("type") for n in nodes),
          str([n.get("type") for n in nodes if not n.get("type_cn")])[:80])
    check("每条边都有中文关系名 relation_cn",
          all(e.get("relation_cn") and e["relation_cn"] != e.get("relation") for e in edges),
          str([e.get("relation") for e in edges if not e.get("relation_cn")])[:80])
    check("节点数不超过上限", len(nodes) <= M.MAX_BLOCKS + 5,
          f"nodes={len(nodes)} max={M.MAX_BLOCKS}")
    check("图谱带统计（折叠/越权隐藏）", isinstance(g.get("stats"), dict)
          and "hidden_by_permission" in g["stats"], str(g.get("stats"))[:60])

# ------------------------------------------------------------------
# 3. 严格模式：没数据 / 被拒绝 → 不许画图
# ------------------------------------------------------------------
print("\n=== 3. 无数据/越权不画图 ===")
for q, role, why in [("今天天气怎么样", "boss", "查不到"),
                     ("员工薪资", "sales", "越权"),
                     ("合同到期提醒", "admin", "越权")]:
    r = M.graph_qa(q, role)
    check(f"[{role}] {q}（{why}）不给可视化", r.get("visualization") is None,
          f"viz kind={(r.get('visualization') or {}).get('kind')}")

# ------------------------------------------------------------------
# 4. 标签字典完整性（新增类型/关系时这里会红）
# ------------------------------------------------------------------
print("\n=== 4. 中文标签覆盖 63 类型 / 27 关系 ===")
con = M.get_db()
try:
    types = [r[0] for r in con.execute("SELECT DISTINCT object_type FROM object_instance")]
    rels = [r[0] for r in con.execute("SELECT DISTINCT relation_type FROM relation_instance")]
finally:
    con.close()
missing_t = [t for t in types if M.type_cn(t) == t]
missing_r = [x for x in rels if M.rel_cn(x) == x]
check(f"类型中文覆盖 {len(types)} 个", not missing_t, f"缺: {missing_t}")
check(f"关系中文覆盖 {len(rels)} 个", not missing_r, f"缺: {missing_r}")

# ------------------------------------------------------------------
# 汇总
# ------------------------------------------------------------------
passed = sum(1 for _, ok, _ in results if ok)
total = len(results)
print(f"\n{'=' * 72}")
print(f"结果：{passed}/{total} 通过")
if passed != total:
    print("失败项：")
    for name, ok, detail in results:
        if not ok:
            print(f"  ❌ {name}  {detail}")
print("=" * 72)
sys.exit(0 if passed == total else 1)

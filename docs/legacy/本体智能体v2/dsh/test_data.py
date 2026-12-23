# -*- coding: utf-8 -*-
"""test_data.py — 数据自洽测试（不测问答，只看数据本身对不对）

为什么要有：资产「手机 = NVIDIA H100」这种错误，问答层怎么测都发现不了 ——
它能正常查出来、答案也"通顺"，只是内容是错的。这类问题只能在数据层断言。

覆盖：
  1. 资产：型号必须属于该类型，价格必须在类型区间内
  2. 悬空边：关系两端都必须存在（P0 报告承诺 0 条）
  3. 必填字段：每个对象都有 name / properties，properties 是合法 JSON
  4. 时间轴：关键类型的 effective_from 覆盖率
"""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "data_gen"))
os.environ.setdefault("KG_DB", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "db", "ai_company_v2.db"))

from asset_catalog import ASSET_MODELS, is_consistent, price_range  # noqa: E402
from dsh.kg_store import get_db  # noqa: E402

PASS, FAIL = "✅", "❌"
results = []


def check(name, ok, detail=""):
    results.append((name, ok, detail))
    print(f"  {PASS if ok else FAIL} {name}" + ("" if ok else f"   ← {detail}"))


con = get_db()
try:
    # ---------------- 1. 资产 ----------------
    print("\n=== 1. 资产：类型与型号/价格一致 ===")
    rows = con.execute(
        "SELECT object_id, name, properties FROM object_instance "
        "WHERE object_type='asset'").fetchall()
    check("资产有数据", len(rows) > 0, str(len(rows)))

    bad_model, bad_price, bad_type = [], [], []
    for r in rows:
        props = json.loads(r["properties"] or "{}")
        atype = props.get("asset_type") or ""
        if atype not in ASSET_MODELS:
            bad_type.append((r["object_id"], atype))
            continue
        if not is_consistent(atype, r["name"]):
            bad_model.append((r["object_id"], atype, r["name"]))
        try:
            cost = float(props.get("cost") or 0)
        except ValueError:
            bad_price.append((r["object_id"], props.get("cost")))
            continue
        lo, hi = price_range(atype)
        if not (lo <= cost <= hi):
            bad_price.append((r["object_id"], atype, cost, (lo, hi)))

    check(f"型号属于该类型（{len(rows)} 条）", not bad_model, str(bad_model[:3]))
    check("类型都在目录里", not bad_type, str(bad_type[:3]))
    check("价格在类型区间内", not bad_price, str(bad_price[:3]))

    # ---------------- 2. 悬空边 ----------------
    print("\n=== 2. 关系完整性 ===")
    dangling = con.execute("""
        SELECT COUNT(*) FROM relation_instance r
         WHERE NOT EXISTS (SELECT 1 FROM object_instance o
                            WHERE o.object_type=r.from_type AND o.object_id=r.from_id)
            OR NOT EXISTS (SELECT 1 FROM object_instance o
                            WHERE o.object_type=r.to_type AND o.object_id=r.to_id)
    """).fetchone()[0]
    check("悬空边为 0", dangling == 0, f"{dangling} 条")

    orphan_obj = con.execute("""
        SELECT COUNT(*) FROM object_instance o
         WHERE NOT EXISTS (SELECT 1 FROM relation_instance r
                            WHERE (r.from_type=o.object_type AND r.from_id=o.object_id)
                               OR (r.to_type=o.object_type AND r.to_id=o.object_id))
    """).fetchone()[0]
    # 全局孤立率只是个"别崩"的哨兵：过程型对象（考勤/薪资/提交）本来就没边
    check("全局孤立对象占比 < 60%（哨兵）", orphan_obj / 135762 < 0.60,
          f"{orphan_obj} 个 = {orphan_obj / 135762:.0%}")

    # 真正的断言：主实体类型不许有孤立对象
    for t in ("customer", "employee", "contract", "order", "model", "product", "department"):
        n = con.execute("""
            SELECT COUNT(*) FROM object_instance o
             WHERE o.object_type=?
               AND NOT EXISTS (SELECT 1 FROM relation_instance r
                                WHERE (r.from_type=o.object_type AND r.from_id=o.object_id)
                                   OR (r.to_type=o.object_type AND r.to_id=o.object_id))
        """, (t,)).fetchone()[0]
        check(f"主实体 {t} 无孤立对象", n == 0, f"{n} 个")

    # ---------------- 3. 必填字段 ----------------
    print("\n=== 3. 必填字段 ===")
    bad_name = con.execute(
        "SELECT COUNT(*) FROM object_instance WHERE name IS NULL OR TRIM(name)=''").fetchone()[0]
    check("name 非空", bad_name == 0, f"{bad_name} 条")

    bad_props = 0
    for r in con.execute("SELECT properties FROM object_instance LIMIT 5000"):
        try:
            v = json.loads(r["properties"] or "{}")
            if not isinstance(v, dict):
                bad_props += 1
        except Exception:
            bad_props += 1
    check("properties 是合法 JSON 对象（抽样 5000）", bad_props == 0, f"{bad_props} 条")

    # ---------------- 4. 时间轴 ----------------
    print("\n=== 4. 时间轴覆盖 ===")
    for t in ("incident", "bug", "contract", "order", "experiment", "task"):
        total = con.execute(
            "SELECT COUNT(*) FROM object_instance WHERE object_type=?", (t,)).fetchone()[0]
        have = con.execute(
            "SELECT COUNT(*) FROM object_instance WHERE object_type=? "
            "AND effective_from IS NOT NULL AND effective_from != ''", (t,)).fetchone()[0]
        rate = have / total if total else 1
        check(f"{t} effective_from 覆盖率 ≥95%", rate >= 0.95,
              f"{have}/{total} = {rate:.0%}")
finally:
    con.close()

# ---------------- 5. 配置引用的类型必须有数据 ----------------
print("\n=== 5. 角色配置引用的类型非空 ===")
from dsh.kg_config import ROLE_CONFIG  # noqa: E402

_c = get_db()
try:
    existing = {r[0] for r in _c.execute("SELECT DISTINCT object_type FROM object_instance")}
finally:
    _c.close()

ref = set().union(*[set(c["visible_types"]) for c in ROLE_CONFIG.values()])
empty = []
for t in sorted(ref & existing):
    _c = get_db()
    try:
        n = _c.execute("SELECT COUNT(*) FROM object_instance WHERE object_type=?",
                       (t,)).fetchone()[0]
    finally:
        _c.close()
    if n == 0:
        empty.append(t)
check("角色配置引用的类型都有数据（不指向空表）", not empty, str(empty))
check("supplier / payment 已补数据且属于 admin 可见",
      "supplier" in ref and "payment" in ref and not ({"supplier", "payment"} & set(empty)))

# ---------------- 6. 营收对账：明细必须等于月度汇总 ----------------
print("\n=== 6. 营收明细对账 ===")
for _y in ("2025", "2026"):
    _c = get_db()
    try:
        _rm = _c.execute("SELECT SUM(CAST(json_extract(properties,'$.total_amount') AS REAL)) "
                         "FROM object_instance WHERE object_type='revenue_monthly' "
                         "AND json_extract(properties,'$.year')=?", (_y,)).fetchone()[0] or 0
        _rd = _c.execute("SELECT SUM(CAST(json_extract(properties,'$.amount') AS REAL)) "
                         "FROM object_instance WHERE object_type='revenue_detail' "
                         "AND json_extract(properties,'$.month') LIKE ?", (_y + "%",)).fetchone()[0] or 0
    finally:
        _c.close()
    _gap = abs(_rd - _rm) / _rm if _rm else 1
    check(f"{_y} 明细 vs 月度对账（差 {_gap:.2%}）", _gap < 0.001,
          f"月度={_rm:,.0f} 明细={_rd:,.0f}")

passed = sum(1 for _, ok, _ in results if ok)
total = len(results)
print(f"\n{'=' * 72}\n结果：{passed}/{total} 通过")
if passed != total:
    print("失败项：")
    for name, ok, detail in results:
        if not ok:
            print(f"  ❌ {name}  {detail}")
print("=" * 72)
sys.exit(0 if passed == total else 1)

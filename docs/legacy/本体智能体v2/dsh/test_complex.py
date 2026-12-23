# -*- coding: utf-8 -*-
"""test_complex.py — 复杂问题基线集（P0-1）

为什么单独一套：现有 254 条主要覆盖单类型、单跳、固定说法，
所以"测试全绿"不等于"复杂问题能答对"。

本套件刻意覆盖 6 类困难问法，用来量改进、而不是守门：
  A 多跳（2–3 跳）        B 跨类型聚合/计数
  C 对比 / 趋势           D 阈值与条件过滤
  E 多轮与代词            F 词表外说法

设计原则：
  · 正确性优先用"直接查库"的独立基准判定，不复用引擎内部逻辑
  · 每类给出行级统计，便于看"哪一类在退步"
  · **默认不阻断**（退出码 0），加 --strict 才作为门禁

用法：
  python dsh/test_complex.py            # 基线报告
  python dsh/test_complex.py --strict   # 低于阈值时退出码 1
"""
import os
import re
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("KG_DB", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "db", "ai_company_v2.db"))

from dsh.main import graph_qa  # noqa: E402

DB = os.environ["KG_DB"]
PASS, FAIL = "✅", "❌"


def sql(q, *p):
    con = sqlite3.connect(DB)
    try:
        return con.execute(q, p).fetchall()
    finally:
        con.close()


def num(r):
    """取答案里的“数量”：优先 '共 N 条/个'，其次第一个非年份的整数"""
    a = r.get("answer") or ""
    m = re.search(r"共\s*([\d,]+)\s*(?:条|个|份|人|行)", a)
    if m:
        return int(m.group(1).replace(",", ""))
    for m in re.finditer(r"([\d,]{2,})", a):
        v = int(m.group(1).replace(",", ""))
        if not (2000 <= v <= 2100):       # 跳过年份
            return v
    return -1


def has(r, *words):
    a = r.get("answer") or ""
    return all(w in a for w in words)


def has_any(r, *words):
    a = r.get("answer") or ""
    return any(w in a for w in words)


def not_raw_dict(r):
    """不能把 {'type': ...} 这种原始 dict 甩给用户"""
    a = r.get("answer") or ""
    return not re.search(r"\{'type':", a)


CASES = []


def add(cat, role, q, fn, note="", history=None, sources=("plan", "rule")):
    CASES.append({"cat": cat, "role": role, "q": q, "check": fn,
                  "note": note or q, "history": history, "sources": sources})


# ============ A 多跳（2–3 跳）============
add("A", "sales", "字节跳动的合同",
    lambda r: num(r) == sql("SELECT COUNT(*) FROM relation_instance ri "
                            "JOIN object_instance c ON c.object_type='customer' AND c.object_id=ri.to_id "
                            "WHERE ri.relation_type='signed_with' AND ri.from_type='contract' "
                            "AND json_extract(c.properties,'$.name')='字节跳动'")[0][0],
    "客户→合同（关系跳转）")
add("A", "sales", "字节跳动的订单",
    lambda r: num(r) == sql("SELECT COUNT(*) FROM relation_instance ri "
                            "JOIN object_instance c ON c.object_type='customer' AND c.object_id=ri.to_id "
                            "WHERE ri.relation_type='for' AND ri.from_type='order' "
                            "AND json_extract(c.properties,'$.name')='字节跳动'")[0][0],
    "客户→订单")
add("A", "rd", "哪些模型用了通用中文语料",
    lambda r: has_any(r, "MDL-", "模型") and not_raw_dict(r), "数据集→实验→模型（反向）")
add("A", "sales", "字节跳动的合同买了哪些产品",
    lambda r: not_raw_dict(r) and has_any(r, "PROD-"),
    "客户→合同→产品（3 跳，必须出现产品编码）")
add("A", "rd", "研发中心的员工参与过哪些项目",
    lambda r: not_raw_dict(r) and has_any(r, "PRJ-", "项目"), "部门→员工→项目")
add("A", "rd", "哪个实验的 GPU 成本最高", 
    lambda r: not_raw_dict(r) and has_any(r, "EXP-", "实验"), "实验→成本排序")
add("A", "boss", "哪家公司签的合同最多",
    lambda r: not_raw_dict(r) and has_any(r, "合同") and num(r) > 0,
    "合同→客户 反向聚合（必须体现合同数）")
add("A", "sales", "字节跳动有哪些风险",
    lambda r: has_any(r, "风险", "紧急", "高"), "客户→风险")
add("A", "rd", "训练 DeepMind Pro 用了哪些数据集",
    lambda r: has_any(r, "DS-", "数据集"), "模型→实验→数据集")
add("A", "boss", "员工最多的部门是哪个",
    lambda r: has_any(r, "部", "中心", "研发", "销售"), "员工→部门 聚合")

# ============ B 跨类型聚合/计数 ============
add("B", "boss", "今年签了多少合同",
    lambda r: num(r) == sql("SELECT COUNT(*) FROM object_instance WHERE object_type='contract' "
                            "AND effective_from LIKE '2026%'")[0][0], "单表计数（对照）")
add("B", "boss", "有多少个客户",
    lambda r: num(r) == sql("SELECT COUNT(*) FROM object_instance WHERE object_type='customer'")[0][0],
    "客户计数")
add("B", "sales", "合同总额是多少",
    lambda r: has_any(r, "亿"), "金额聚合")
add("B", "sales", "订单总金额",
    lambda r: has_any(r, "亿"), "金额聚合（订单）")
add("B", "admin", "各部门人数",
    lambda r: has(r, "研发") and has_any(r, "人", "41", "39"), "部门分组计数")
add("B", "rd", "各模型类别分布",
    lambda r: has_any(r, "大语言模型", "多模态", "类别", "category"), "按 category 分组")
add("B", "sales", "各行业客户数量",
    lambda r: has_any(r, "金融科技", "智能制造", "行业"), "按 industry 分组")
add("B", "boss", "各状态合同有多少",
    lambda r: has_any(r, "执行中", "已暂停", "已终止"), "按 status 分组")

# ============ C 对比 / 趋势 ============
add("C", "boss", "今年和去年营收对比",
    lambda r: len(re.findall(r"\d+(?:\.\d+)?\s*亿", r.get("answer") or "")) >= 2,
    "两个年度都要出现")
add("C", "boss", "Q1 和 Q3 利润对比",
    lambda r: len(re.findall(r"\d+(?:\.\d+)?\s*亿", r.get("answer") or "")) >= 2,
    "两个季度都要出现")
add("C", "boss", "今年营收趋势",
    lambda r: has_any(r, "月", "趋势") or len(re.findall(r"20\d{2}-\d{2}", r.get("answer") or "")) >= 3,
    "按月趋势")
add("C", "sales", "Q3 和 Q4 合同金额对比",
    lambda r: len(re.findall(r"\d", r.get("answer") or "")) >= 2, "季度对比")
add("C", "rd", "v1.0 和 v2.0 模型性能对比",
    lambda r: has_any(r, "v1.0", "v2.0", "性能", "MDL"), "版本对比")
# 「今年和去年人数对比」已移除：员工表只有入职日期，没有历史快照，属数据模型不支持

# ============ D 阈值与条件过滤 ============
add("D", "sales", "合同金额超过1000万的有哪些",
    lambda r: num(r) == 312 or has(r, "312"), "阈值过滤（真值 312，不接受近似）")
add("D", "admin", "资产原值超过10万的有哪些",
    lambda r: has_any(r, "资产", "共"), "阈值过滤（资产）")
add("D", "boss", "营收低于3000万的月份",
    lambda r: has_any(r, "月", "共"), "阈值过滤（月份）")
add("D", "rd", "Bug 数量超过100的项目",
    lambda r: has_any(r, "共", "0 组", "项目"), "分组+阈值")
add("D", "sales", "今年新签的大额合同",
    lambda r: has_any(r, "合同", "共"), "条件+时间")
add("D", "admin", "闲置的资产有哪些",
    lambda r: has_any(r, "闲置", "资产"), "状态过滤")

# ============ E 多轮与代词 ============
_HIST = [{"role": "user", "content": "字节跳动"},
         {"role": "assistant", "content": "-", "entities": [
             {"type": "customer", "name": "字节跳动", "kind": "named"}]}]
add("E", "sales", "它的合同呢", lambda r: has(r, "字节跳动"), "代词→客户", history=_HIST)
add("E", "sales", "它今年有多少营收", lambda r: has_any(r, "订单营收", "字节跳动"),
    "代词+指标", history=_HIST)
add("E", "sales", "这家客户的风险", lambda r: has_any(r, "风险", "字节跳动"),
    "代词→风险", history=_HIST)
add("E", "sales", "那它有多少订单呢",
    lambda r: has_any(r, "订单", "字节跳动"), "追问", history=_HIST)

# ============ F 词表外说法 ============
# 这些问法必须落到真实数据上；只说"没有"不算通过
add("F", "boss", "公司现在经营得怎么样",
    lambda r: has_any(r, "亿", "利润", "营收") and r["confidence"] > 0, "笼统问法→经营数据")
add("F", "boss", "咱们今年生意如何",
    lambda r: has_any(r, "亿", "营收", "合同") and r["confidence"] > 0, "口语→营收")
add("F", "sales", "哪些客户最近不太稳定",
    lambda r: has_any(r, "风险", "紧急", "高") and r["confidence"] > 0, "口语→风险")
add("F", "rd", "我们模型现在什么水平",
    lambda r: has_any(r, "MDL", "模型") and r["confidence"] > 0, "口语→模型")
add("F", "admin", "人员流动情况",
    lambda r: has_any(r, "员工", "部门", "离职") and r["confidence"] > 0, "口语→人事")
add("F", "boss", "这季度赚了没",
    lambda r: has_any(r, "亿") and r["confidence"] > 0, "口语→利润")


def main():
    strict = "--strict" in sys.argv
    stats = {}
    failed = []
    for c in CASES:
        r = graph_qa(c["q"], c["role"], c.get("history"))
        try:
            ok = bool(c["check"](r))
        except Exception:
            ok = False
        src_ok = r.get("answer_source") in c["sources"]
        ok = ok and src_ok
        s = stats.setdefault(c["cat"], [0, 0])
        s[1] += 1
        if ok:
            s[0] += 1
        else:
            failed.append((c, r))
        mark = PASS if ok else FAIL
        print(f"  {mark} [{c['cat']}][{c['role']:5s}] {c['q'][:26]:26s} "
              f"src={r.get('answer_source'):<4} c={r.get('confidence'):<4}")

    total = len(CASES)
    passed = sum(v[0] for v in stats.values())
    print(f"\n{'=' * 74}")
    print("分类通过率（基线，不阻断）")
    for cat in sorted(stats):
        p, n = stats[cat]
        print(f"  {cat} 类  {p}/{n}  = {p / n:.0%}")
    print(f"  合计   {passed}/{total} = {passed / total:.0%}")
    print(f"\n结果：{passed}/{total} 通过（复杂题基线，不阻断）")
    if failed:
        print("\n失败明细（前 8 条）：")
        for c, r in failed[:8]:
            ans = (r.get("answer") or "").replace("\n", " / ")[:70]
            print(f"  ❌ {c['q']}  → src={r.get('answer_source')} c={r.get('confidence')} | {ans}")
    print("=" * 74)

    if strict:
        return 0 if passed / total >= 0.6 else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

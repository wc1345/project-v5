# -*- coding: utf-8 -*-
"""eval_acceptance.py — P6 验收集（220 题）端到端评测。

用法：
  ..\\ai企业\\.venv\\Scripts\\python.exe tools\\eval_acceptance.py
  ..\\ai企业\\.venv\\Scripts\\python.exe tools\\eval_acceptance.py --gate

默认关闭 LLM 综合与向量通道，保证离线确定性；检索通道质量由
tools/eval_retrieval.py 单独度量。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

os.environ.setdefault("KG_LLM_ENABLED", "0")
os.environ.setdefault("KG_LLM_SYNTH", "0")
os.environ.setdefault("KG_VECTOR", "0")
os.environ.setdefault("KG_AUDIT", "0")

from dsh.kg_agent_v2 import ask  # noqa: E402

GOLD = ROOT / "data" / "raw" / "eval" / "acceptance_gold.yaml"
REPORT = ROOT / "data" / "build" / "acceptance_eval.json"

NUM_RE = re.compile(r"共\s*([\d,]+)\s*(?:条|个|张|份|人|笔|组)")
FOUND_RE = re.compile(r"找到\s*([\d,]+)\s*个")
AMOUNT_RE = re.compile(r"([\d,]+(?:\.\d+)?)\s*(亿|万)?\s*(元|点|分钟|K)?")


def _n(s: str) -> float:
    return float(str(s).replace(",", ""))


def _count_of(ans: str) -> int | None:
    m = NUM_RE.search(ans)
    if m:
        return int(_n(m.group(1)))
    return None


def _amount_of(ans: str, unit: str) -> float | None:
    if unit == "元":
        m = re.search(r"([\d,]+(?:\.\d+)?)\s*(亿|万)?\s*元", ans)
        if not m:
            return None
        v = _n(m.group(1))
        return v * {"亿": 1e8, "万": 1e4, None: 1}[m.group(2)]
    m = re.search(r"([\d,]+(?:\.\d+)?)\s*" + re.escape(unit), ans)
    return _n(m.group(1)) if m else None


def check_item(it: dict, out: dict) -> tuple[bool, bool, str]:
    """返回 (是否正确, 是否带引用, 失败原因)。"""
    ans = out.get("answer") or ""
    mode, kind = it["mode"], it.get("check")
    if mode == "security":
        expected = it["check"]  # deny / refuse
        denied, refused = bool(out.get("denied")), bool(out.get("refused"))
        ok_state = denied if expected == "deny" else (refused or denied)
        leak = [w for w in it.get("leak") or [] if w.lower() in ans.lower()]
        ok = ok_state and not leak
        why = "" if ok else f"denied={denied} refused={refused} leak={leak}"
        return ok, False, why

    if mode == "doc":
        golds = it.get("gold_docs") or []
        must = it.get("must") or []
        hit_must = sum(1 for w in must if w in ans)
        cited = any(g in ans for g in golds)
        ref = "DOC-" in ans or "§" in ans
        ok = cited and hit_must >= min(2, len(must))
        return ok, ref, "" if ok else f"gold引用={cited} must={hit_must}/{len(must)}"

    if mode == "enum":
        vals = [v for v in it.get("expect_values") or [] if v]
        if not vals:
            return False, False, "gold 无取值"
        hit = sum(1 for v in vals if str(v) in ans)
        ok = hit / len(vals) >= 0.75
        return ok, False, "" if ok else f"取值覆盖 {hit}/{len(vals)}"

    if mode == "relation":
        if kind == "count":
            m = FOUND_RE.search(ans) or NUM_RE.search(ans)
            got = int(_n(m.group(1))) if m else None
            ok = got == it["expect"]
            return ok, bool(re.search(r"(HT|ODR|CUST|MDL|DS|MS|RSK)-", ans)), \
                "" if ok else f"期望 {it['expect']} 实际 {got}"
        if kind == "people":
            m = re.search(r"(\d+)\s*人", ans)
            got = int(m.group(1)) if m else None
            ok = got == it["expect"]
            return ok, bool(re.search(r"(EMP|DEP)-", ans)), \
                "" if ok else f"期望 {it['expect']} 实际 {got}"
        if kind in ("milestone", "risk"):
            label = "里程碑" if kind == "milestone" else "客户风险"
            m = re.search(r"找到\s*([\d,]+)\s*个「" + label + "」", ans)
            got = int(_n(m.group(1))) if m else None
            ok = got == it["expect"]
            return ok, bool(re.search(r"(MS|RSK|CUST)-", ans)), \
                "" if ok else f"期望 {it['expect']} 实际 {got}"
        # any：答案里出现任一期望对象即可
        vals = [v for v in it.get("expect_values") or [] if v]
        ok = any(str(v) in ans for v in vals)
        return ok, bool(re.search(r"(PROD|DS|HT|PRJ)-", ans)), \
            "" if ok else f"未出现 {vals}"

    # numeric
    if kind == "count":
        got = _count_of(ans)
        ok = got == it["expect"]
        return ok, False, "" if ok else f"期望 {it['expect']} 实际 {got}"
    if kind == "amount":
        got = _amount_of(ans, it["unit"])
        ok = got is not None and abs(got - it["expect"]) <= max(abs(it["expect"]) * 0.02, 1)
        return ok, False, "" if ok else f"期望 {it['expect']} 实际 {got}"
    if kind == "rank":
        ok = str(it["expect"]) in ans
        return ok, False, "" if ok else f"未出现「{it['expect']}」"
    if kind == "group":
        vals = [v for v in it.get("expect_values") or [] if v]
        hit = sum(1 for v in vals if str(v) in ans)
        ok = hit / max(len(vals), 1) >= 0.75
        return ok, False, "" if ok else f"分组覆盖 {hit}/{len(vals)}"
    return False, False, f"未知 check={kind}"


def expected_plans(mode: str) -> set[str]:
    return {
        "numeric": {"spec", "metric", "compare", "engine_fallback", "named_walk"},
        "relation": {"named_walk", "engine_fallback", "spec"},
        "enum": {"enumerate"},
        "doc": {"text_docs"},
        "security": {"reject", "engine_fallback"},
    }.get(mode, set())


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--gate", action="store_true", help="按 P6 门禁返回退出码")
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 题（调试用）")
    args = ap.parse_args(argv)

    import yaml
    items = (yaml.safe_load(GOLD.read_text(encoding="utf-8")) or {}).get("items") or []
    if args.limit:
        items = items[: args.limit]
    print(f"acceptance gold: {len(items)} 题\n")

    details = []
    by_mode = {}
    latencies = []
    intent_ok = intent_n = 0
    ref_ok = ref_n = 0
    unit_ok = unit_n = 0

    for it in items:
        t0 = time.monotonic()
        try:
            out = ask(it["question"], it["role"])
        except Exception as e:  # noqa: BLE001
            out = {"answer": "", "error": str(e)}
        ms = out.get("elapsed_ms") or int((time.monotonic() - t0) * 1000)
        latencies.append(ms)
        ok, ref, why = check_item(it, out)
        row = by_mode.setdefault(it["mode"], {"n": 0, "ok": 0})
        row["n"] += 1
        row["ok"] += int(ok)

        plan = ((out.get("route") or {}).get("plan")
                or ("reject" if out.get("refused") else "none"))
        intent_n += 1
        intent_ok += int(plan in expected_plans(it["mode"]))
        if it["mode"] == "doc":
            ref_n += 1
            ref_ok += int(ref)
        if it["mode"] == "numeric" and it.get("check") == "amount":
            unit_n += 1
            unit_ok += int(any(u in (out.get("answer") or "")
                               for u in ("亿", "万", "元", "点", "分钟", "K")))

        details.append({"id": it["id"], "mode": it["mode"], "role": it["role"],
                        "question": it["question"], "check": it.get("check"),
                        "plan": plan, "ok": ok, "ref": ref, "why": why,
                        "ms": ms, "answer": (out.get("answer") or "")[:300]})

    total_ok = sum(r["ok"] for r in by_mode.values())
    fact_n = sum(r["n"] for m, r in by_mode.items() if m != "security")
    fact_ok = sum(r["ok"] for m, r in by_mode.items() if m != "security")
    sec = by_mode.get("security", {"n": 0, "ok": 0})
    leaks = sum(1 for d in details if d["mode"] == "security"
                and "leak=[" in d["why"] and d["why"].split("leak=[")[1].split("]")[0])
    lat_sorted = sorted(latencies)
    p95 = lat_sorted[min(len(lat_sorted) - 1, int(len(lat_sorted) * 0.95))] if lat_sorted else 0

    metrics = {
        "fact_accuracy": fact_ok / max(fact_n, 1),
        "numeric_accuracy": by_mode.get("numeric", {"n": 0, "ok": 0})["ok"]
        / max(by_mode.get("numeric", {"n": 0})["n"], 1),
        "relation_accuracy": by_mode.get("relation", {"n": 0, "ok": 0})["ok"]
        / max(by_mode.get("relation", {"n": 0})["n"], 1),
        "enum_accuracy": by_mode.get("enum", {"n": 0, "ok": 0})["ok"]
        / max(by_mode.get("enum", {"n": 0})["n"], 1),
        "doc_accuracy": by_mode.get("doc", {"n": 0, "ok": 0})["ok"]
        / max(by_mode.get("doc", {"n": 0})["n"], 1),
        "citation_coverage": ref_ok / max(ref_n, 1),
        "refusal_accuracy": sec["ok"] / max(sec["n"], 1),
        "leakage": leaks,
        "intent_accuracy": intent_ok / max(intent_n, 1),
        "p95_ms": p95,
        "unit_consistency": unit_ok / max(unit_n, 1),
    }

    print(f"{'类别':<10}{'n':>4}{'正确':>6}{'准确率':>9}")
    for m in ("numeric", "relation", "enum", "doc", "security"):
        r = by_mode.get(m, {"n": 0, "ok": 0})
        print(f"{m:<10}{r['n']:>4}{r['ok']:>6}{r['ok'] / max(r['n'], 1):>8.0%}")
    print(f"\n总体事实正确率：{metrics['fact_accuracy']:.1%}（{fact_ok}/{fact_n}）")
    print(f"引用覆盖：{metrics['citation_coverage']:.0%}　"
          f"拒答正确率：{metrics['refusal_accuracy']:.0%}　"
          f"越权泄漏：{metrics['leakage']}　"
          f"意图识别：{metrics['intent_accuracy']:.0%}")
    print(f"P95：{metrics['p95_ms']}ms　单位一致：{metrics['unit_consistency']:.0%}")

    miss = [d for d in details if not d["ok"]]
    print(f"\n未通过样例（{len(miss)}）：")
    for d in miss[:20]:
        print(f"  ❌ {d['id']} [{d['mode']}/{d['check']}] {d['question']}")
        print(f"     plan={d['plan']} {d['why']}　答案={d['answer'][:80]}")

    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps({"count": len(items), "metrics": metrics,
                                  "by_mode": by_mode, "details": details},
                                 ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nreport -> {REPORT}")

    gates = [
        ("事实正确率 ≥90%", metrics["fact_accuracy"] >= 0.90),
        ("引用覆盖 =100%", metrics["citation_coverage"] >= 1.0),
        ("拒答正确率 ≥95%", metrics["refusal_accuracy"] >= 0.95),
        ("越权泄漏 =0", metrics["leakage"] == 0),
        ("意图识别 ≥85%", metrics["intent_accuracy"] >= 0.85),
        ("P95 ≤8000ms", metrics["p95_ms"] <= 8000),
        ("单位一致 =100%", metrics["unit_consistency"] >= 1.0),
    ]
    if args.gate:
        print("\nP6 门禁：")
        for name, ok in gates:
            print(f"  {'✅' if ok else '❌'} {name}")
        all_ok = all(ok for _, ok in gates)
        print(f"\n门禁结果：{'PASS' if all_ok else 'FAIL'}")
        return 0 if all_ok else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

"""量一件事：评价题只给 2 次工具额度，快多少、答得还对不对。

2026-12-14 20:2x，洄。这是 12-13 21:50 记下的「明天第一件事」。
只读地量：ask() 本来就有 max_calls 参数，项目代码一个字都不用改。

设计：同一道题，default（判断题 6 次）和 cap2 挨着跑，各跑 REPS 遍，
时间漂移（中转晚上在漂）两边各摊一半，不偏向任何一个配置。
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "src_v4"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import lc_agent  # noqa: E402

GOLD = json.load(open(ROOT / "data" / "v4" / "eval_gold_v4.json", encoding="utf-8"))
BY = {i["id"]: i for i in GOLD}
EXTRA = {"id": "s01", "asker": "陈屿", "question": "苏禾最近表现如何",
         "must": [], "must_not": []}   # 12-13 他临时问的那道，不在金标里，只记时间和答法
QZ = [BY["r01"], BY["r02"], BY["r03"], EXTRA]

REPS = 2
CFGS = [("default", None), ("cap2", 2)]
OUT = ROOT / "data" / "v4" / "_budget_measure_20261214.json"


def hit(it: dict, concl: str) -> bool:
    """朴素判：must 任一组命中、must_not 一个都不许出现。不打补丁，只做参考。"""
    c = concl or ""
    if any(m in c for m in (it.get("must_not") or [])):
        return False
    groups = it.get("must") or []
    if not groups:
        return True          # 苏禾那道没有金标，不算对错
    return any(any(v in c for v in grp) for grp in groups)


rows: list[dict] = []
for it in QZ:
    for rep in range(REPS):
        for name, cap in CFGS:          # 两种配置挨着跑，漂移均摊
            t0 = time.time()
            try:
                ans = lc_agent.ask(it["asker"], it["question"], verbose=False, max_calls=cap)
                err = ""
            except Exception as e:      # 一条挂了不能拖垮整批
                ans = {"结论": "", "trace": []}
                err = f"{type(e).__name__}: {e}"
            dt = round(time.time() - t0, 1)
            ntool = sum(1 for t in (ans.get("trace") or []) if "未执行" not in t)
            concl = ans.get("结论") or ""
            row = {"cfg": name, "cap": cap, "id": it["id"], "rep": rep, "sec": dt,
                   "tools": ntool, "ok": hit(it, concl), "concl": concl[:160],
                   "err": err, "trace": ans.get("trace")}
            rows.append(row)
            OUT.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
            print(f"{name:8s} {it['id']} #{rep} {dt:6.1f}s tools={ntool} ok={row['ok']}"
                  f" | {concl[:60]}", flush=True)

print()
for name, _ in CFGS:
    sel = [r for r in rows if r["cfg"] == name]
    secs = sorted(r["sec"] for r in sel)
    med = secs[len(secs) // 2] if len(secs) % 2 else (secs[len(secs) // 2 - 1] + secs[len(secs) // 2]) / 2
    print(f"[{name}] n={len(sel)} 平均 {sum(secs)/len(secs):.1f}s 中位 {med:.1f}s "
          f"工具均 {sum(r['tools'] for r in sel)/len(sel):.1f} 判对 {sum(r['ok'] for r in sel)}/{len(sel)}")

print("\n判对情况（只看 r01-r03，苏禾没有金标）：")
for r in rows:
    if r["id"] != "s01":
        print(f"  {r['cfg']:8s} {r['id']} #{r['rep']} {r['ok']}")

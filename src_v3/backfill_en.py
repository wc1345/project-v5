"""给提案补 en，或者给新类名定一个英文类型名。

为什么要有这个：`apply_ontology` 拿不到 en 就停下，不给出口等于把路堵死。
这个脚本就是那个出口——**英文名只在台账里定，定一次就不再改**。

    python src_v3/backfill_en.py                      # 看：哪些类缺 en
    python src_v3/backfill_en.py --set 载于=RECORDED_IN    # 定：给类名定一个英文名（写台账）
    python src_v3/backfill_en.py --write              # 补：把台账里有的 en 写回提案

顺序是先 --set 再 --write。--set 只认台账和提案里真有的类名，打错字会报出来，
免得手一抖给一个不存在的类起名。
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROP = ROOT / "data" / "v3" / "merge_proposal.json"
REG = ROOT / "data" / "v3" / "en_registry.json"


def load(p: Path) -> dict:
    return json.loads(p.read_text(encoding="utf-8"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", default="", help="类名=英文名，例：载于=RECORDED_IN")
    ap.add_argument("--write", action="store_true", help="把台账里的 en 写回提案")
    args = ap.parse_args()

    prop, reg = load(PROP), load(REG)
    reg.setdefault("rel", {})
    reg.setdefault("entity", {})

    # 提案里的类，按种类收好
    pool: dict[str, dict[str, dict]] = {
        "rel": {g["target"]: g for g in prop.get("rel") or []},
        "entity": {g["target"]: g for g in prop.get("entity_type") or []},
    }

    if args.set:
        if "=" not in args.set:
            print("格式是 类名=英文名，例：载于=RECORDED_IN")
            return 2
        name, en = (s.strip() for s in args.set.split("=", 1))
        kind = "rel" if name in pool["rel"] else ("entity" if name in pool["entity"] else "")
        if not kind:
            print(f"提案里没有叫 {name!r} 的类。有的是：")
            for k, d in pool.items():
                print(f"  {k}: {list(d)}")
            return 2
        if name in reg[kind] and reg[kind][name] != en:
            print(f"✗ {name!r} 台账里已经定成 {reg[kind][name]}，改了等于把图上已有的边换个名字。")
            print("  真要改，先想清楚图那边怎么跟：现在没有自动重建，改完要重灌一遍图。")
            return 1
        reg[kind][name] = en
        REG.write_text(json.dumps(reg, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"台账：{kind} {name!r} -> {en}")
        return 0

    fixed, todo = 0, []
    for kind, groups in pool.items():
        for name, g in groups.items():
            if g.get("en"):
                if args.write:
                    continue          # 提案自己给了，不用动
            elif name in reg[kind]:
                print(f"  台账有：{kind} {name!r} -> {reg[kind][name]}")
                if args.write:
                    g["en"] = reg[kind][name]
                    fixed += 1
            else:
                todo.append(f"{kind} {name!r}")

    if args.write and fixed:
        PROP.write_text(json.dumps(prop, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n写回 {fixed} 条到 {PROP.name}")
    if todo:
        print(f"\n这些要人来定（台账和提案都没有）：{todo}")
        print("  用 --set 类名=英文名 一条条定，例：--set 载于=RECORDED_IN")
        print("  定的时候看一眼别跟台账里已有的撞——撞了就是同一个类被拆成两个。")
        return 1
    if not args.write:
        print("\n都齐了。加 --write 把台账里的 en 写回提案。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

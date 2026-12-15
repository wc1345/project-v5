"""260 和 280 各自从哪来；429 那几块到底抽了没。"""
import json
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
V4 = Path(r"E:\项目\1\data\v4")

print("① 260 / 280 的出处")
for ln in (V4 / "triples_all.jsonl").read_text(encoding="utf-8").splitlines():
    if not ln.strip():
        continue
    t = json.loads(ln)
    if "CT-2026-002" not in json.dumps(t, ensure_ascii=False):
        continue
    if t.get("rel") in ("金额调整为", "合同金额", "金额为") or "260" in str(t.get("tail")) \
            or "280" in str(t.get("tail")):
        print(f"   {t.get('head')} —{t.get('rel')}→ {t.get('tail')}"
              f"　出处 {t.get('evidence')}　通道 {t.get('source')}")

print("\n② 抽取记录怎么记的（429 那三块能不能重抽）")
d = V4 / "triples_text.jsonl.done"
print("   .done 存在:", d.exists(), "行数:", len(d.read_text(encoding='utf-8').splitlines()) if d.exists() else 0)
print("   前 3 行:", d.read_text(encoding='utf-8').splitlines()[:3] if d.exists() else "")
抽过的 = {json.loads(ln).get("evidence", "").split("#")[0] for ln in
          (V4 / "triples_text.jsonl").read_text(encoding="utf-8").splitlines() if ln.strip()}
print("   triples_text 里出现过的文档:", sorted(抽过的))
新块 = [json.loads(ln) for ln in (V4 / "chunks.jsonl").read_text(encoding="utf-8").splitlines()
        if ln.strip()]
新块 = [c for c in 新块 if any(k in str(c.get("doc", "") + str(c.get("docId", "")))
                                for k in ("code_review_2026-12", "commit_history_2026-12"))]
print(f"   12 月日志块 {len(新块)} 个")

print("\n③ 变更说明里「260 不再作为依据」进图了没")
for ln in (V4 / "triples_all.jsonl").read_text(encoding="utf-8").splitlines():
    if not ln.strip():
        continue
    t = json.loads(ln)
    if "变更说明" in str(t.get("evidence", "")) and ("260" in str(t) or "金额" in str(t)):
        print(f"   {t.get('head')} —{t.get('rel')}→ {t.get('tail')}　{t.get('evidence')}")

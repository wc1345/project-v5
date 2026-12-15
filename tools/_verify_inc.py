"""增量跑完后的验收：五件事逐条查真实状态，不看日志里的话。"""
import json
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
V4 = Path(r"E:\项目\1\data\v4")
sys.path.insert(0, r"E:\项目\1\src_v4")

import kg_v4  # noqa: E402


def 查(q, **kw):
    with kg_v4._driver().session() as s:
        return s.run(q, **kw).data()


print("① 合同 CT-2026-002 的金额条数（应为 1，值 280）")
rows = 查("""MATCH (a)-[r]->(b)
             WHERE any(l IN labels(a) WHERE l STARTS WITH 'V4_')
               AND (toString(b.name) CONTAINS '合同金额' OR toString(b.name) CONTAINS '260'
                    OR toString(b.name) CONTAINS '280')
               AND toString(a.name) CONTAINS 'CT-2026-002'
             RETURN a.name AS 头, type(r) AS 关系, r.raw_rel AS 原话, b.name AS 尾, b.value AS 值""")
for r in rows:
    print("   ", r)
print(f"   共 {len(rows)} 条")

print("\n② 新类 任职/入职/对齐 挂了边没有")
for en in ("HOLDS_ROLE", "JOINED", "ALIGNED_WITH"):
    n = 查(f"MATCH ()-[r:{en}]->() RETURN count(r) AS n")[0]["n"]
    print(f"    {en}: {n} 条")

print("\n③ 本次新增的 5 份文件，块有没有可见性标注")
vis = json.loads((V4 / "visibility_chunks.json").read_text(encoding="utf-8"))
新doc = ["变更说明_2026-12", "GPU账单_2026-12", "合同签署页_新客户_CT-2026-022",
         "code_review_2026-12", "commit_history_2026-12"]
for d in 新doc:
    有 = [k for k in vis if d in k]
    print(f"    {d:32s} {'有 ' + str(vis[有[0]]) if 有 else '★ 没有标注（会按 all 入库）'}")

print("\n④ 抽取有没有落下的块（429 那三块）")
done = set((V4 / "triples_text.jsonl.done").read_text(encoding="utf-8").split()) \
    if (V4 / "triples_text.jsonl.done").exists() else set()
块 = [json.loads(l) for l in (V4 / "chunks.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
没抽 = [c.get("chunk_id") or c.get("id") for c in 块 if (c.get("chunk_id") or c.get("id")) not in done]
print(f"    块 {len(块)}，已抽 {len(done)}，没抽 {len(没抽)} → {没抽[:6]}")

print("\n⑤ 新客户/新合同进图没有")
for name in ("CUST-027", "CT-2026-022", "CT-2026-024", "EMP-0090", "BUG-0079"):
    n = 查("MATCH (n) WHERE any(l IN labels(n) WHERE l STARTS WITH 'V4_') "
           "AND (toString(n.name) CONTAINS $k OR toString(n.key) CONTAINS $k) "
           "RETURN count(n) AS n", k=name)[0]["n"]
    print(f"    {name}: {n} 个节点")

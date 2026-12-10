"""V4 工具层：agent 之外的一层，能单独跑、单独测。

为什么要单拎出来
----------------
agent 里直接调函数，出了错分不清三件事：agent 想歪了、工具给错了、数据本来就没有。
今天已经撞过两次「返回空」和「查错了」长得一模一样——许白问合同金额那回，
空结果到底是权限挡的还是压根没有，得翻两遍才看明白。

所以工具先独立成层：CLI 能直接打，打完再包 MCP、再挂给 agent。
挂上去之后 agent 只认签名，不认实现。

三个工具
--------
search_docs(q, role)                       检索原文片段
ask_kg(name, what, reverse, role)          查图谱事实
describe(role)                             图现在长什么样 + 你能看见哪些文档

`describe` 就是上一轮说的「目录」。它不塞进提示词，让 agent 自己问——
图长大了，它返回的就是新的；agent 不用重启，提示词也不用重拼。

自述（note）
-----------
每个返回都带一句为什么是空的、命中了多少条、来自几份文档。
不带这句，空结果就没法解释，agent 会拿「查不到」当结论念出去。

用法
----
  python src_v4/tools_v4.py describe --role 陈屿
  python src_v4/tools_v4.py search "营收对账单 十月 毛利" --role 陈屿
  python src_v4/tools_v4.py kg CT-2026-002 --what 金额 --role 许白
  python src_v4/tools_v4.py kg 齐鲁重装 --reverse --role 陈屿
"""
import json
import os
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))

import kg_v4                                # noqa: E402
import search_v4                            # noqa: E402

ROLES_PATH = HERE / "roles_v4.json"
TABLE = "v4_chunks"


def load_roles() -> dict:
    return json.loads(ROLES_PATH.read_text(encoding="utf-8"))


_ONT_PATH = HERE.parent / "data" / "v4" / "ontology_v4.json"


def class_zh() -> dict:
    """英文类名 → 中文类名（人员/组织/文档…）。读不到就返回空，显示英文不影响正确性。"""
    try:
        d = json.loads(_ONT_PATH.read_text(encoding="utf-8"))
        return {c["en"]: c["name"] for c in d.get("classes", []) if c.get("en")}
    except Exception:
        return {}


def tags_of(role: str) -> list[str]:
    roles = load_roles()
    if role not in roles:
        raise ValueError(f"没有这个角色：{role}（有 {'、'.join(roles)}）")
    return roles[role].get("visibility") or ["all"]


def _pg():
    import psycopg2
    return psycopg2.connect(dbname=os.environ.get("UL_DB", "selfnotes"), user="postgres")


def _docs_visible(tags: list[str]) -> dict[str, int]:
    """这个角色能看见哪些文档、各几块。查库不查文件——文件会落后于库。"""
    with _pg() as c:
        cur = c.cursor()
        cur.execute(f"SELECT doc_id, visibility, count(*) FROM {TABLE} "
                    "GROUP BY doc_id, visibility")
        rows = cur.fetchall()
    out: dict[str, int] = {}
    for doc, vis, n in rows:
        if set(vis or []) & set(tags):
            out[doc] = out.get(doc, 0) + n
    return out


def _docs_all() -> list[str]:
    with _pg() as c:
        cur = c.cursor()
        cur.execute(f"SELECT DISTINCT doc_id FROM {TABLE} ORDER BY doc_id")
        return [r[0] for r in cur.fetchall()]


# ══════════════════════════════════ 工具
def tool_search(q: str, role: str, k: int = 4) -> dict:
    tags = tags_of(role)
    try:
        visible = _docs_visible(tags)
    except Exception as e:
        visible = {}
        vis_err = f"{type(e).__name__}: {e}"
    else:
        vis_err = ""
    hits = search_v4.search(q, k=k, table=TABLE, rerank="auto", visible=tags)

    docs = sorted({h["doc_id"] for h in hits})
    if not hits:
        note = (f"在你可见的 {len(visible)} 份文档里没有匹配。"
                if visible else "可见文档列表都取不到，这次检索不算数。")
    else:
        note = f"命中 {len(hits)} 条，来自 {len(docs)} 份文档：{'、'.join(docs)}。"
    if vis_err:
        note += f"（文档清单没读到：{vis_err}）"
    return {"tool": "search_docs", "query": q, "role": role, "visible_tags": tags,
            "n": len(hits), "note": note,
            "hits": [{"doc": h["doc_id"], "section": h.get("section", ""),
                      "text": (h["text"] or "").strip()[:600]} for h in hits]}


def tool_kg(name: str, role: str, what: str | None = None, reverse: bool = False) -> dict:
    tags = tags_of(role)
    # 只有 exec 层才知道「有东西被挡了」。对别人说这句话等于承认那条事实存在——
    # 许白不该知道「这份合同还有一条金额我看不到」，知道它存在就已经越界了。
    privileged = "exec" in tags
    ents = kg_v4.find_entity(name, limit=3)
    if not ents:
        return {"tool": "ask_kg", "query": name, "role": role, "n": 0,
                "note": f"图里没有叫「{name}」的实体。换个写法再试，或者它真的没进图。",
                "facts": []}
    rows = kg_v4.facts(name, what, reverse=reverse, limit=15, visible=tags)
    # 只有 exec 才多查一次算「被挡了几条」；别人连这次查询都不做，
    # 省一次往返，也少一个可能被问出来的数字。
    if privileged:
        all_rows = kg_v4.facts(name, what, reverse=reverse, limit=15, visible=None)
        blocked = len(all_rows) - len(rows)
    else:
        blocked = 0

    head = "、".join(f"{e['name']}[{e['label'].replace('V4_','')}]" for e in ents)
    if not rows:
        note = f"找到 {head}，"
        note += (f"它有 {blocked} 条事实超出你的可见范围，未列出。"
                 if blocked > 0 else "但它名下没有匹配的事实。")
    else:
        note = f"找到 {head}，{len(rows)} 条事实。"
        if blocked > 0:
            note += f"另有 {blocked} 条超出你的可见范围，未列出。"
    return {"tool": "ask_kg", "query": name, "what": what, "reverse": reverse,
            "role": role, "visible_tags": tags, "n": len(rows), "note": note,
            "entities": ents,
            "facts": [{"subject": r["subject"], "rel": r["rel"], "object": r["object"],
                       "source": kg_v4.humanize_evidence(r["ev"], r["ek"])} for r in rows]}


def tool_describe(role: str) -> dict:
    """图的形状 + 你能看见的文档。这就是「目录」：让 agent 问，而不是硬塞。"""
    tags = tags_of(role)
    try:
        visible = _docs_visible(tags)
        # 「存在几份你没权限的文档、分别叫什么」本身就是信息。只有 exec 层给。
        hidden = ([d for d in _docs_all() if d not in visible]
                  if "exec" in tags else [])
    except Exception as e:
        visible, hidden = {}, []
        doc_err = f"{type(e).__name__}: {e}"
    else:
        doc_err = ""

    try:
        with kg_v4._driver().session() as s:
            cls = s.run("""MATCH (n) WHERE any(l IN labels(n) WHERE l STARTS WITH 'V4_')
                           RETURN [l IN labels(n) WHERE l STARTS WITH 'V4_'][0] AS c, count(*) AS n
                           ORDER BY n DESC""").data()
            rel = s.run("""MATCH (a)-[r]->(b) WHERE any(l IN labels(a) WHERE l STARTS WITH 'V4_')
                           RETURN coalesce(r.raw_rel, type(r)) AS r, count(*) AS n
                           ORDER BY n DESC""").data()
    except Exception as e:
        return {"tool": "describe", "role": role, "error": f"{type(e).__name__}: {e}",
                "note": "图连不上，这次目录没取到。不等于图是空的。"}

    return {"tool": "describe", "role": role, "visible_tags": tags,
            "classes": [{"cls": (zh := class_zh()).get(e, e), "en": e, "n": x["n"]}
                        for x in cls for e in [x["c"].replace("V4_", "")]],
            "predicates": [{"rel": x["r"], "n": x["n"]} for x in rel],
            "docs_visible": visible, "docs_hidden": hidden,
            "note": (f"{len(cls)} 个类、{len(rel)} 种谓词、"
                     f"你能看 {len(visible)} 份文档（还有 {len(hidden)} 份没权限）。"
                     "这是现查的，库里有新的它就变；没列到的≠没有。"
                     + (f"（文档清单没读到：{doc_err}）" if doc_err else ""))}


# ══════════════════════════════════ CLI
def _print(d: dict) -> None:
    t = d.get("tool")
    print(f"[{t}] {d.get('role')}  标签={d.get('visible_tags')}")
    if d.get("error"):
        print(f"  错误：{d['error']}")
    print(f"  自述：{d.get('note')}")
    if t == "search_docs":
        for i, h in enumerate(d["hits"], 1):
            print(f"  [{i}] {h['doc']}｜{(h['section'] or '')[:20]}")
            print(f"      {h['text'][:220]}")
    elif t == "ask_kg":
        for f in d["facts"]:
            print(f"  {f['subject']} {f['rel']} {f['object']}　← {f['source']}")
    elif t == "describe":
        print("  类：" + "｜".join(f"{c['cls']} {c['n']}" for c in d["classes"]))
        print("  谓词（前 20）：" + "｜".join(f"{p['rel']} {p['n']}" for p in d["predicates"][:20]))
        print("  可看文档：" + "｜".join(f"{k}({v})" for k, v in d["docs_visible"].items()))
        if d["docs_hidden"]:
            print("  看不到：" + "｜".join(d["docs_hidden"]))


def main() -> int:
    argv = sys.argv[1:]
    if not argv:
        print(__doc__)
        return 1
    cmd = argv[0]
    role = "陈屿"
    rest: list[str] = []
    what = None
    reverse = False
    i = 1
    while i < len(argv):
        a = argv[i]
        if a == "--role":
            role = argv[i + 1]; i += 2
        elif a == "--what":
            what = argv[i + 1]; i += 2
        elif a == "--reverse":
            reverse = True; i += 1
        else:
            rest.append(a); i += 1

    if cmd == "describe":
        _print(tool_describe(role))
    elif cmd == "search":
        _print(tool_search(" ".join(rest), role))
    elif cmd == "kg":
        _print(tool_kg(" ".join(rest), role, what=what, reverse=reverse))
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""V4 角色化 agent：两个工具，一个循环。

跟 V3 的 agent_v3.py 不共用代码，因为 V3 那套工具背后是审批、申请单、七层可见性链，
V4 现在一个都没有——硬接会接出一个「看起来在跑、其实每步都在等前置条件」的东西。
这里只做 V4 现在真有的两件事：检索原文、查图谱事实。

跟 V3 一样的地方（这两条是踩过坑得来的，别改回去）：
  ① 每步的对话累积在 msgs 里，不重建。重建 = 模型每步从零开始，会原地重复检索同一句。
  ② 到步数上限就 force 一次，逼它用已查到的证据作答，不许再调工具。

V4 新增的一条：
  ③ 角色看不到哪些文档，要**写进提示词**。V3 是靠答案尾部的「没有的」事后补，
     模型已经按看得到的材料说满了。V4 让它一开始就知道边界。

用法：
  python src_v4/agent_v4.py 陈屿 "营收对账单十月毛利是多少"
  python src_v4/agent_v4.py 许白 "营收对账单十月毛利是多少"
  python src_v4/agent_v4.py --all "齐鲁重装这单签了多少钱"
"""
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))

import kg_v4
from mcp_client import DEFAULT_URL, ToolClient                                # noqa: E402
import search_v4                            # noqa: E402

ROLES_PATH = HERE / "roles_v4.json"
VIS_PATH = ROOT / "data" / "v4" / "visibility_v4.json"
MAX_STEPS = 4
KEEP_TURNS = 2


def load_env() -> dict:
    out = {}
    p = ROOT.parent / ".env"
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip()
    return out


ENV = load_env()
API_BASE = ENV.get("LLM_BASE", "").strip()
API_KEY = ENV.get("LLM_API_KEY", "").strip()
API_MODEL = ENV.get("LLM_MODEL", "deepseek-chat").strip()


def load_roles() -> dict:
    return json.loads(ROLES_PATH.read_text(encoding="utf-8"))


def load_visibility() -> dict:
    return json.loads(VIS_PATH.read_text(encoding="utf-8"))


def docs_for(tags: list[str]) -> list[str]:
    """这个角色能看见哪些文档。靠标签交集，跟检索里那条 SQL 是同一个判据——
    两处各写一套迟早打架，所以这里只用来告诉模型边界，真正拦人还是 SQL。"""
    vis = load_visibility()
    return sorted(d for d, ts in vis.items() if set(ts) & set(tags))


SYS = """你是{name}，{title}。

{persona}

今天是 {today}。

**你能看到的文档只有这些：**
{seen}
{hidden}
你能查的图谱事实是公司知识图谱上已经登记的（人事、组织、合同、指标、缺陷、评审）。
图上的事实带出处，可直接引用；图上没有的，不要说「没有」，说「图里没登记」。

{catalog}

三个工具（都通过 MCP 调用，可见范围由服务端按你的身份拦，你改不了）：
- search_docs: 参数 {{"q": "检索词"}}。返回原文片段，每条带文档名。检索按语义+字面混合，编号（CT-2026-002、RSK-0001、PR#192）直接写进 q 命中率最高。
- ask_kg: 参数 {{"name": "实体名", "what": "收窄词（可选）", "reverse": false}}。查某实体的事实。查「谁签了这份合同」用 reverse=true；查「齐鲁重装签了多少钱」要两跳：先 reverse 拿合同编号，再拿编号查「金额」。
- describe: 无参数。图现在有哪些类、各有多少、哪些谓词、你能看哪几份文档。不确定有没有这类东西可查时先用它。
  **类名后面的数字是这类实体的总数，问「有多少」直接用它答，别一个个查。** 比如「公司里有几个人」看「人员 N」，「有多少份合同」看「文档」那一行的数字是否对得上口径。数字和问题口径对不上时（例如「组织」把部门和客户混在一起），说清这个数包含什么，不要硬当成一个答案。

规矩：
1. **先查再答。** 没查过就说「没有」是错的。图上也没有、文档里也没有，才说「查不到」。
2. 结论在前，依据在后。每条依据都要能指到出处（文档名 + 原话，或图上那条事实）。
3. **看不见 ≠ 不存在。** 上面「你看不到的」那几份，你答不出来是正常的，照实说「我可见的资料里没有」，别猜。
4. 数字、日期、金额照原文抄，不换算、不四舍五入、不四舍五入后再说「约」。
5. 两份材料对不上时，把冲突摆出来，不替谁裁定。

每一步只输出一个 JSON，不要别的字：
调工具：{{"thought": "为什么查这个", "action": "search_docs", "args": {{"q": "..."}}}}
作答：  {{"thought": "一句话", "action": "answer", "args": {{"结论": "...", "依据": [{{"文档": "...", "原文": "..."}}], "没有的": "..."}}}}
"""


def _seen_text(role: str, cfg: dict) -> tuple[str, str]:
    tags = cfg.get("visibility") or ["all"]
    seen = docs_for(tags)
    all_docs = sorted(load_visibility())
    hidden = [d for d in all_docs if d not in seen]
    s = "\n".join(f"- {d}" for d in seen) or "- （无）"
    h = "\n**你看不到的（存在，但你没权限）：**\n" + "\n".join(f"- {d}" for d in hidden) if hidden else ""
    return s, h


def _fmt_search(d: dict) -> str:
    hits = d.get("hits") or []
    note = d.get("note", "")
    if not hits:
        return f"（{note}）"
    out = [note]
    for i, h in enumerate(hits, 1):
        txt = (h.get("text") or "").strip().replace("\n", " ")
        out.append(f"[{i}] {h.get('doc')}｜{h.get('section') or ''}\n    {txt[:400]}")
    return "\n".join(out)


def _fmt_kg(d: dict) -> str:
    rows = d.get("facts") or []
    note = d.get("note", "")
    if not rows:
        return f"（{note}）"
    ents = "、".join(f"{e['name']}[{e['label'].replace('V4_', '')}]" for e in d.get("entities") or [])
    head = f"实体：{ents}\n" if ents else ""
    return f"{head}{note}\n" + "\n".join(
        f"  {r['subject']} —{r['rel']}→ {r['object']}　（{r['source']}）" for r in rows)


def _fmt_describe(d: dict) -> str:
    cls = "｜".join(f"{c['cls']} {c['n']}" for c in (d.get("classes") or [])[:14])
    rel = "｜".join(f"{p['rel']} {p['n']}" for p in (d.get("predicates") or [])[:25])
    seen = "｜".join(f"{k}({v})" for k, v in (d.get("docs_visible") or {}).items())
    hid = "｜".join(d.get("docs_hidden") or [])
    out = [f"实体类：{cls}", f"常见谓词（可当 what 用）：{rel}", f"你能看到的文档：{seen}"]
    if hid:
        out.append(f"看不到的文档：{hid}")
    out.append(d.get("note", ""))
    return "\n".join(x for x in out if x)


def _catalog_text(d: dict) -> str:
    """把 describe 的结果压成提示词里那两行。图长大它就变，不用改代码。"""
    cls = "｜".join(f"{c['cls']} {c['n']}" for c in (d.get("classes") or [])[:14])
    rel = "｜".join(f"{p['rel']} {p['n']}" for p in (d.get("predicates") or [])[:28])
    return (f"**图里现在有这些类（数字是条数）：**\n{cls}\n\n"
            f"**常见的谓词（原话，可以直接当 what 用）：**\n{rel}\n\n"
            "这两行是**现查的**，库里有新的它就变。所以没列到的≠没有。"
            "拿不准就先调 describe 看一眼，再决定说「没有」。")


TOOL_SPEC = {
    "search_docs": {"desc": "检索原文片段（可见范围已按角色过滤）", "args": {"q": "检索词"}},
    "ask_kg": {"desc": "查图谱事实", "args": {"name": "实体名", "what": "收窄词", "reverse": "false"}},
}


def call_model(msgs: list[dict], force: bool = False) -> dict:
    import requests
    body_msgs = list(msgs)
    if force:
        body_msgs.append({"role": "user", "content":
                          "步数到上限了。这一步只能输出 action=answer，用已经查到的证据作答，不要再调工具。"})
    body = {"model": API_MODEL, "messages": body_msgs, "temperature": 0,
            "response_format": {"type": "json_object"}}
    r = requests.post(API_BASE.rstrip("/") + "/chat/completions",
                      headers={"Authorization": f"Bearer {API_KEY}",
                               "Content-Type": "application/json"},
                      json=body, timeout=90)
    r.raise_for_status()
    txt = r.json()["choices"][0]["message"]["content"] or ""
    txt = re.sub(r"<think[\s\S]*?</think\s*>", "", txt).strip()
    txt = re.sub(r"^```(?:json)?|```$", "", txt, flags=re.M).strip()
    if os.environ.get("V4_DEBUG"):
        print(f"    [raw] {txt[:300]}", file=sys.stderr)
    try:
        return json.loads(txt)
    except Exception:
        return {"thought": "输出不是 JSON", "action": "answer",
                "args": {"结论": "（模型输出不合格式，这一轮作废）", "依据": [], "没有的": "模型没按格式回"}}


def ask(role: str, question: str, verbose: bool = True, url: str = DEFAULT_URL,
        on_step=None) -> dict:
    """问一个问题。

    on_step: 可选回调，每走一步喂一个 dict（{"type": "step"/"answer"/"error", ...}）。
    前端用它做流式显示——总时长不变，但人能看到它在查什么，不用干等一个转圈。
    回调里抛异常只代表"对方不想听了"（比如浏览器关了），不该打断查询，所以吞掉。
    """
    def _emit(kind: str, **kw) -> None:
        if on_step:
            try:
                on_step({"type": kind, **kw})
            except Exception:
                pass

    roles = load_roles()
    if role not in roles:
        raise SystemExit(f"没有这个角色：{role}（有 {'、'.join(roles)}）")
    cfg = roles[role]

    try:
        cli = ToolClient(url=url, role=role).connect()
    except Exception as e:
        raise SystemExit(f"连不上 MCP 服务 {url}：{type(e).__name__}: {e}\n"
                         f"先把服务起起来（双击 run_mcp.bat，或 python -m src_v4.mcp_server）")

    try:
        # 文档清单和图的样子都问工具，不读文件：文件会落后于库
        _emit("step", tool="describe", thought="先看图和文档清单，确认自己能查什么")
        cat = cli.call("describe")
        vis = cat.get("docs_visible") or {}
        seen = "\n".join(f"- {d}（{n} 块）" for d, n in vis.items()) or "- （无）"
        hd = cat.get("docs_hidden") or []
        hidden = ("\n**你看不到的（存在，但你没权限）：**\n"
                  + "\n".join(f"- {d}" for d in hd)) if hd else ""
        msgs = [{"role": "system", "content": SYS.format(
            name=role, title=cfg.get("title", ""), persona=cfg.get("persona", ""),
            today=datetime.now().strftime("%Y-%m-%d"), seen=seen, hidden=hidden,
            catalog=_catalog_text(cat))}]
        msgs.append({"role": "user", "content": f"问题：{question}"})

        trace: list[str] = []
        ans = None
        for step in range(MAX_STEPS):
            force = step == MAX_STEPS - 1
            d = call_model(msgs, force=force)
            act = d.get("action") or "answer"
            args = d.get("args") or {}
            if act == "answer":
                ans = args
                break
            if force:
                # 到了上限它还在调工具：这一步不执行工具，硬要一次答案。
                # 之前这里直接把工具参数当答案，于是答出来是「（没出结果）」——
                # 工具参数里没有「结论」这个键。
                msgs.append({"role": "assistant", "content": json.dumps(d, ensure_ascii=False)})
                msgs.append({"role": "user", "content":
                             "不许再调工具。用已经拿到的材料，直接给答案 JSON。"})
                ans = call_model(msgs, force=False).get("args") or {}
                trace.append("(到上限，强制作答)")
                break
            if act == "search_docs":
                res = _fmt_search(cli.call("search_docs",
                                           {"q": str(args.get("q") or question), "k": 4}))
            elif act == "ask_kg":
                res = _fmt_kg(cli.call("ask_kg", {
                    "name": str(args.get("name") or ""),
                    "what": str(args.get("what") or ""),
                    "reverse": str(args.get("reverse")).lower() == "true"}))
            elif act == "describe":
                res = _fmt_describe(cli.call("describe"))
            else:
                res = f"（没有这个工具：{act}）"
            trace.append(f"{act}({json.dumps(args, ensure_ascii=False)[:60]})")
            if verbose:
                print(f"  · {trace[-1]}")
            _emit("step", tool=act, args=args, thought=d.get("thought") or "",
                  n=step + 1, hit=res[:200])
            msgs.append({"role": "assistant", "content": json.dumps(d, ensure_ascii=False)})
            msgs.append({"role": "user", "content": f"工具结果：\n{res}"})
    finally:
        cli.close()

    ans = ans or {"结论": "（没出结果）", "依据": [], "没有的": "步数用完"}
    out = {"role": role, "question": question, "结论": ans.get("结论", ""),
           "依据": ans.get("依据") or [], "没有的": ans.get("没有的", ""), "trace": trace}
    _emit("answer", data=out)
    return out


def render(r: dict) -> str:
    out = [f"【{r['role']}】{r['question']}", f"结论：{r['结论']}"]
    if r["依据"]:
        out.append("依据：")
        for i, ev in enumerate(r["依据"], 1):
            if isinstance(ev, dict):
                doc = ev.get("文档") or ev.get("doc") or ""
                txt = ev.get("原文") or ev.get("text") or ""
                out.append(f"  [{i}] {doc}｜{txt}")
            else:
                out.append(f"  [{i}] {ev}")
    if r["没有的"]:
        out.append(f"没有的：{r['没有的']}")
    return "\n".join(out)


def main() -> int:
    argv = sys.argv[1:]
    if not argv:
        print(__doc__)
        return 1
    if not API_BASE or not API_KEY:
        print("LLM_BASE / LLM_API_KEY 没配，先看 .env")
        return 1
    if "--all" in argv:
        q = " ".join(a for a in argv if a != "--all")
        for role in load_roles():
            print(render(ask(role, q)) + "\n" + "-" * 60 + "\n")
        return 0
    role, q = argv[0], " ".join(argv[1:])
    print(render(ask(role, q)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

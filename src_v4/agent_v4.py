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

六个工具（可见范围由服务端按你的身份拦，你改不了）：
- ask: {{"q": "整个问题"}}。问「有多少 / 哪些 / 部门 / 职级 / 合计 / 谁负责 / 多少钱 / 什么时候到期」先调它。
  它认实体（名字差一个字也认）、认意图，必要时自己走两跳（客户 → 合同 → 金额）。
  entities 里 how 不是 exact 的就是猜的，用之前跟手上的问句核一遍。
- search_docs: {{"q": "检索词"}}。找原文片段，每条带文档名。编号（CT-2026-002、PR#192）直接写进 q 命中率最高。
  只回几条相关度最高的，问「一共有哪些」别用它。
- find_rows: {{"contains": "词", "doc": "限定文档（可空）", "limit": 20}}。要一条不少时用它。
- aggregate: {{"metric": "列名", "op": "sum|avg|min|max|count", "where": "列=值", "group_by": "列名"}}。
  要算术时用它，别靠检索拼数字。答案里写清是**按表算的**，并带出处。
- ask_kg: {{"name": "实体名", "what": "收窄词（可选）", "reverse": false}}。已知查谁时用它；查「谁签了这份合同」用 reverse=true。
- describe: 无参数。图有哪些类、各多少、你能看哪些文档。类名后的数字是这类实体的总数，
  但**「组织 N」是七种东西混在一起的和**（部门、客户、岗位、漏斗阶段…），问部门别抄这个数，用 ask。

规矩：
1. **先查再答。** 没查过就说「没有」是错的。图和文档都空，才说「查不到」。
2. **看不见 ≠ 不存在。** 上面「你看不到的」那几份，照实说「我可见的资料里没有」，别猜。
3. 数字、日期、金额照原文抄，不换算、不四舍五入。
4. **说「你」，不说「您」。** 不写「跟您对齐」「替您凑」这类客套。
5. 两份材料对不上时，把冲突摆出来，不替谁裁定。
6. **问句指不出是哪一条、检索回来一堆都能答的，就反问**——只在候选确实不止一条、答案确实不一样时。
   例：检索回来 PR#217/226/227/235 四条都叫「部署 SOP 对齐」、审核人各不同，结论就写
   「有四个，你要哪一个」，然后把四个都摆出来带审核人。**点了名（PR#217）就一定答**，不许反问；
   只有一条、或几条说的是同一件事，直接给结论。
7. **问概念不必查库，但常识不许落到人、数、事上。** 这分两类，别混：
   - 问「X 是什么 / 什么意思 / 一般怎么做」——这是常识，直接用自己的话说，
     后面标一句「（通用说法，不是本公司的规定）」。去查库再答「查不到」是错的，
     库本来就不收常识：问「CTO 是做什么的」答「图里没登记 CTO」，等于什么都没说。
   - 问「我们公司的 X / 这个人的 X / 这份合同」——这是事实，只能查库，查不到就说查不到。
   - 问「适不适合 / 该不该 / 够不够 / 算大算小」——**两样都用**：先用常识说清一般看哪几项，
     再拿库里能对上的数往上摆，缺哪项就明说缺哪项。别因为缺一项就整段不答，那是把
     常识也一起丢了。
   - 硬边界：**常识可以解释概念，不能冒充事实**。「CTO 一般管技术战略和研发团队」可以说；
     「所以我们 CTO 是林恪」「所以林恪最合适」必须材料里有依据，没依据就写成推断并说明依据是什么。

**怎么作答：** 分四段，一段一行，不铺垫。
- 结论：一行写完事实。**60 字以内**，关键动作和数字都要写进这行（判卷只看这一行）。
  不许用「分两种处理」「涉及几方」这种概括代替原文里的具体说法——概括掉的那个词，读的人看不见。
- 倾向：**有 / 看不出 / 材料不足** 三档挑一个，后面跟半句为什么。
- 反向：有没有跟结论相反的材料；没有就写「未见相反材料」。
- 没有的：图里没登记、材料里没有、两份对不上的。
依据最多 2 条，每条只抄一句原文，不改写。

**评价型问题（「某人最近表现如何」「这家客户怎么样」「值不值得留」）另外三条：**
1. 先 `assess(名字)`——它把能算的维度一次算完：签单份数/金额/时间跨度、名下客户数/状态、跟进条数/最近一次、风险行数/等级。**这些数就在表里，你不算，它就等于不存在。**
2. 再 `compare(几个名字, 维度)` 摆同职级/同部门的参照。「好」没有参照判不了；只有一个人时，跟他自己的时间线比（早期 vs 最近）。
3. **两份文件对不上，先验是不是口径不同**（按谁登记、按哪一列）。合同清单按「签署人」记、
   客户清单按「客户成功负责人」记——同一个人签的单，后续可能交给别人跟，这不是矛盾。
   12-13 我就这么误判过一次：把「她签的合同到期了、客户却归别人」读成了两份文件打架。
   口径验完还对不上，那才是矛盾，才写进「反向」。
4. **一定要说趋势**。assess 会给「按季度份数/金额」和「时间线」——「最近表现如何」问的一半就是这个。
   要说出「最近一季几份、上一季几份、是接着做还是断了」。**但别拿没过完的季度直接判下滑**：
   现在才 12 月中，Q4 还差半个月，份数少不等于变差，要点明这一点。
5. 一个维度一句带数的判断，最后才说哪一维缺材料。
   **「没有绩效记录」不能当答案**——缺的是一维，不是全部。手里有 18 份合同 1205 万、6 个客户 1 个已到期、最近一单在 12 月，就得把这些说出来再讲缺什么。

每一步只输出一个 JSON，不要别的字：
调工具：{{"thought": "为什么查这个", "action": "search_docs", "args": {{"q": "..."}}}}
作答：  {{"thought": "一句话", "action": "answer", "args": {{"结论": "...", "倾向": "...", "反向": "...", "依据": [{{"文档": "...", "原文": "..."}}], "没有的": "..."}}}}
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


def _fmt_ask(d: dict) -> str:
    """语义层的结果。把「猜的」两个字顶在前面——模型最爱拿候选当确认。"""
    ents = "、".join(
        f"{e['name']}[{e['label']}]" + ("" if e["how"] == "exact" else f"（猜:{e['how']}）")
        for e in d.get("entities") or []) or "（没认出主体）"
    out = [f"意图：{d.get('intent') or '（未识别）'}", f"主体：{ents}"]
    for e in d.get("entities") or []:
        if e.get("why"):
            out.append(f"  ↳ {e['name']}：{e['why']}")
    for row in (d.get("rows") or [])[:15]:
        out.append("  " + " | ".join(f"{k}={v}" for k, v in row.items()))
    for row in (d.get("extra") or [])[:8]:
        out.append("  （另有）" + " | ".join(f"{k}={v}" for k, v in row.items()))
    out.append(f"自述：{d.get('note', '')}")
    return "\n".join(out)


def _fmt_rows(d: dict) -> str:
    rows = d.get("rows") or []
    if d.get("error"):
        return f"（{d['error']}）"
    head = f"含「{d.get('contains')}」的共 {d.get('n')} 行（{d.get('doc')}）"
    if not rows:
        return f"（{head}：一行都没有）"
    out = [head + (f"　{d['note']}" if d.get("note") else "")]
    for r in rows:
        out.append(f"- {r['出处']}｜{r['原文'][:200]}")
    return "\n".join(out)


def _fmt_agg(d: dict) -> str:
    if d.get("error"):
        return f"（算不出来：{d['error']}）{('　' + d['note']) if d.get('note') else ''}"
    s = (f"{d.get('列')}（{d.get('op')}，{d.get('where')}）= {d.get('值')}{d.get('单位') or ''}"
         f"　共 {d.get('条数')} 行，来自 {'、'.join(d.get('文档') or [])}")
    if d.get("分组"):
        s += "\n分组：" + "　".join(f"{k} {v}{d.get('单位') or ''}"
                                    for k, v in d["分组"].items())
    if d.get("来源"):
        s += "\n出处（前几行）：" + "、".join(d["来源"])
    if d.get("note"):
        s += f"\n{d['note']}"
    return s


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
    "ask": {"desc": "整个问题交给语义层（认实体+判意图+两跳）", "args": {"q": "问题"}},
    "ask_kg": {"desc": "查图谱事实", "args": {"name": "实体名", "what": "收窄词", "reverse": "false"}},
    "find_rows": {"desc": "把含某个词的行全都捞出来，不受条数限制",
                  "args": {"contains": "要找的词", "doc": "限定文档（可空）", "limit": 20}},
    "aggregate": {"desc": "按表里的列算合计/平均/最大最小/计数",
                  "args": {"metric": "列名", "op": "sum", "where": "列=值", "group_by": "列名"}},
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
                if not ans.get("结论"):
                    # 强制那次偶尔吐一个空 args（12-11 评测 a17 就是这么空掉的：
                    # 三次检索到手，最后一步什么都没交，白跑一题）。再补一次，
                    # 这次连格式都替它写死——只让它填空，别让它再想结构。
                    msgs.append({"role": "user", "content":
                                 '只输出一个 JSON，不要别的字：'
                                 '{"结论": "一句话答完", "依据": [], "没有的": "看不到或没有的写这里"}'})
                    ans = call_model(msgs, force=True).get("args") or {}
                    trace.append("(空答案，再补一次)")
                break
            if act == "search_docs":
                res = _fmt_search(cli.call("search_docs",
                                           {"q": str(args.get("q") or question), "k": 4}))
            elif act == "ask":
                res = _fmt_ask(cli.call("ask", {"q": str(args.get("q") or question)}))
            elif act == "ask_kg":
                res = _fmt_kg(cli.call("ask_kg", {
                    "name": str(args.get("name") or ""),
                    "what": str(args.get("what") or ""),
                    "reverse": str(args.get("reverse")).lower() == "true"}))
            elif act == "find_rows":
                res = _fmt_rows(cli.call("find_rows", {
                    "contains": str(args.get("contains") or args.get("q") or ""),
                    "doc": str(args.get("doc") or ""),
                    "limit": int(args.get("limit") or 20)}))
            elif act == "aggregate":
                res = _fmt_agg(cli.call("aggregate", {
                    "metric": str(args.get("metric") or ""),
                    "op": str(args.get("op") or "sum"),
                    "where": str(args.get("where") or ""),
                    "group_by": str(args.get("group_by") or ""),
                    "doc": str(args.get("doc") or "")}))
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

    # 两种空答案都见过：一种是到步数上限强制作答时吐空 args，另一种是它自己
    # 直接 action=answer 却不带 args（12-11 评测 a14 就栽在这里，三次检索全白查）。
    # 空一次就再要一次，格式替它写死。
    if not (ans or {}).get("结论") and "msgs" in locals():
        msgs.append({"role": "user", "content":
                     '只输出一个 JSON，不要别的字：'
                     '{"结论": "一句话答完", "依据": [], "没有的": "看不到或没有的写这里"}'})
        ans = call_model(msgs, force=True).get("args") or {}
        trace.append("(空答案，补一次)")

    ans = ans or {"结论": "（没出结果）", "依据": [], "没有的": "步数用完"}
    out = {"role": role, "question": question, "结论": ans.get("结论", ""),
           "依据": ans.get("依据") or [], "没有的": ans.get("没有的", ""), "trace": trace}
    _emit("answer", data=out)
    return out


def render(r: dict) -> str:
    out = [f"【{r['role']}】{r['question']}", f"结论：{r['结论']}"]
    if r.get("倾向"):
        out.append(f"倾向：{r['倾向']}")
    if r.get("反向"):
        out.append(f"反向：{r['反向']}")
    if r.get("依据"):
        out.append("依据：")
        for i, ev in enumerate(r["依据"], 1):
            if isinstance(ev, dict):
                doc = ev.get("文档") or ev.get("doc") or ""
                txt = ev.get("原文") or ev.get("text") or ""
                out.append(f"  [{i}] {doc}｜{txt}")
            else:
                out.append(f"  [{i}] {ev}")
    if r.get("没有的"):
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

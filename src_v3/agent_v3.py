"""角色化 agent 层（P7）：一份骨架，四个角色是 roles.json 里的配置。

跟 src/agent_v2.py 一个路子——模型每步回一个 JSON，自己决定查几次再答。
区别只有一处，也是这次要证的那处：
    agent_v2   谁问都一样，检索全库
    这里       同一个人同一句话，可见域不同，检索到的块就不同；差别在 SQL 里，不在 prompt 里

会话池 sessions[(role, session_id)] 只活在进程里：
    同一个 role 的不同 session_id 互不可见；不同 role 哪怕同一个 session_id 也分开。
    所以「老板问过的现金流」不会跟着一线那头的上下文走。--demo-isolation 会当场印证据。

用法（cwd = E:/项目/1）：
  E:/项目/.venv/Scripts/python.exe src_v3/agent_v3.py --role 陈屿 --session a1 "首 token SLA 是多少"
  E:/项目/.venv/Scripts/python.exe src_v3/agent_v3.py --init
  E:/项目/.venv/Scripts/python.exe src_v3/agent_v3.py --demo-isolation
"""
from __future__ import annotations

import argparse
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

import tools_v3 as T                      # noqa: E402

MAX_STEPS = 5
KEEP_TURNS = 3                            # 会话里只带最近三轮，别把上下文喂爆

ENV = T.load_env()
import llm                                  # noqa: E402  一个口：LLM_* 优先，老 DEEPSEEK_* 兜底
API_BASE, API_KEY, API_MODEL = llm.credentials()

# 会话池：键是 (角色, session_id)，值是该会话的轮次列表。
SESSIONS: dict[tuple[str, str], list[dict]] = {}


# ══════════════════════════════════ 模型
SYS = """你是{name}，{title}。你在一家做企业 AI 基础设施的公司里，用内部资料回答问题。今天是 {today}。

你这个人：
{persona}

你能用的工具只有下面这些，action 里写别的名字一律不认：
{tools}

每一步只输出一个 JSON，不要解释、不要代码块：
{{"thought": "一句话，为什么下一步做这个",
 "action": "上面某个工具名，或者 answer",
 "args": {{...}}}}

到 answer 这一步，args 固定三样，缺一样不算答完：
{{"结论": "一句话说清答案",
 "依据": [{{"文档": "文档名，照抄工具结果里的", "原文": "照抄证据原文，一个字都不改"}}],
 "没有的": "哪块没查到、图里/资料里没有的，明说；全都查到了就写 无"}}

规矩：
1. 手上没有证据就不许写结论。宁可说没查到，也不许拿常识、拿印象补。
2. 检索结果已经按你的可见范围筛过了。返回空就是「你这边查不到」，不是「公司没有」，
   这时候就答查不到，别绕过去猜。
3. 「依据」里的文档名和原文必须是工具结果里出现过的，不许改字、不许补一份没出现过的文档。
4. 最多 {max_steps} 步。到点必须 answer，用已经查到的东西答，或者直说没查到什么。
   同一句检索查两遍没结果就换个说法或换个工具，第三遍别再来。
5. 问数字（SLA、阈值、指标）时留意口径：合同数、实测数、旧材料数可能是三个数，
   该说清楚是哪个就说清楚，别混着报一个。
6. 用户说日期没说年份，按今天所在的年份算，别自己往前推一年。
7. 批单（approve）和提单（submit_request）只能提议，不能替人做。两个工具都要求 confirm，
   而 confirm 必须是用户这一轮原话里的原句片段，系统会拿它跟用户原话核对，编一句过不去：
   - 用户只是问「我有什么要处理的」「有哪些待批」——这是查询不是授权：只调 list_pending，
     把要批的那张单念清楚（单号、谁、什么事、日期、几天），末尾问一句「确认批吗？」，然后停住。
     不要在这一步调 approve。
   - 只有用户这一轮明确说了要批（「批了」「批准 #1」「同意第 1 张」），才调 approve，
     confirm 就填用户说的那句；用户点了号就只批那个号。
   - 提单同理：用户说了「我 12 月 20 到 22 号想请假」才调 submit_request，confirm 填这句原话；
     用户只是在问请假流程/规定，就把要提的内容复述一遍，问一句要不要提。
   - 「该签的字当场签」指的是用户说了批你就立刻批、别拖成流程，不是替他签。
8. 结论行只说这一刻的状态。批没批、提没提，不要写进「结论」——系统会单独列一行「本轮动作」。
   一句话里不许出现「待批……已批准」这种前后两种状态的写法。
9. 查不到「制度原文」不影响执行——制度原文有没有，只在「没有的」里说明，不拿它当拒绝的理由。
10. **角色口径优先于你自己的判断。** 你的身份决定你按哪份材料说话，哪怕你看出另一份更稳妥。
    比如客户成功岗对客讲的一律是《销售FAQ-对客口径》；发现它和产品说明的合同数字对不上，
    就把冲突写进「没有的」提示回来核，不许自己裁定哪份为准、也不许改成另一套口径。
    你要是自作主张替这个角色换口径，这个角色就废了——它存在的意义就是话说得统一。
"""


def _tools_text(cfg: dict) -> str:
    rows = []
    for name in cfg["tools"]:
        spec = T.TOOL_SPEC[name]
        rows.append(f"- {name}: {spec['desc']}\n  参数：{json.dumps(spec['args'], ensure_ascii=False)}")
    return "\n".join(rows)


def build_msgs(role: str, cfg: dict, question: str, history: list[dict]) -> list[dict]:
    msgs = [{"role": "system",
             "content": SYS.format(name=role, title=cfg.get("title", ""), persona=cfg.get("persona", ""),
                                   today=datetime.now().strftime("%Y-%m-%d")
                                   + "（周" + "一二三四五六日"[datetime.now().weekday()] + "）",
                                   tools=_tools_text(cfg), max_steps=MAX_STEPS)}]
    for turn in history[-KEEP_TURNS:]:
        msgs.append({"role": "user", "content": f"问题：{turn['q']}"})
        msgs.append({"role": "assistant", "content": json.dumps(
            {"action": "answer", "args": {"结论": turn.get("结论", "")}}, ensure_ascii=False)})
    msgs.append({"role": "user", "content": f"问题：{question}"})
    return msgs


def call_model(role: str, cfg: dict, msgs: list[dict], force: bool) -> dict:
    """msgs 是这一轮累积的对话（含之前每步的工具结果）——不能每步重建，
    重建就等于模型每次都从零开始，会原地重复检索同一句（第一版就这么转圈转死的）。"""
    body_msgs = list(msgs)
    if force:
        body_msgs.append({"role": "user", "content":
                          "步数到上限了（或工具连着报错）。这一条只能输出 action=answer 的 JSON，用已经查到的证据作答，"
                          "不要再调工具。四个键都要填：\n"
                          '{"thought":"一句话","action":"answer","args":{"结论":"...",'
                          '"依据":[{"文档":"...","原文":"..."}],"没有的":"..."}}\n'
                          "证据不够就在「没有的」里说清楚没查到什么。"})
    body = {"model": API_MODEL, "messages": body_msgs, "temperature": 0,
            "response_format": {"type": "json_object"}}
    import requests
    r = requests.post(API_BASE.rstrip("/") + "/chat/completions",
                      headers={"Authorization": f"Bearer {API_KEY}",
                               "Content-Type": "application/json"},
                      json=body, timeout=90)
    r.raise_for_status()
    txt = r.json()["choices"][0]["message"]["content"] or ""
    txt = re.sub(r"<think[\s\S]*?<｜end▁of▁thinking｜>", "", txt).strip()
    txt = re.sub(r"^```(?:json)?|```$", "", txt, flags=re.M).strip()
    if os.environ.get("V3_DEBUG"):
        print(f"    [raw] {txt[:400]}", file=sys.stderr)
    try:
        return json.loads(txt)
    except Exception:
        return {"thought": "模型没给合法 JSON", "action": "answer",
                "args": {"结论": "（模型输出不是 JSON，这一轮作废）", "依据": [], "没有的": "模型没按格式回"}}


# ══════════════════════════════════ 答案渲染
def _norm_answer(d: dict) -> dict:
    a = d.get("args") or d.get("answer") or {}
    if isinstance(a, str):
        a = {"结论": a}
    basis = a.get("依据") or []
    if isinstance(basis, str):
        basis = [{"文档": "", "原文": basis}]
    # 模型偶尔把三样写在顶层而不是 args 里，兜一下（不是编答案，是不让它白答）
    concl = a.get("结论") or a.get("conclusion") or d.get("结论") or d.get("conclusion")
    miss = a.get("没有的") or a.get("missing") or d.get("没有的") or d.get("missing")
    if not basis:
        basis = d.get("依据") or d.get("evidence") or []
        if isinstance(basis, str):
            basis = [{"文档": "", "原文": basis}]
        basis = [b if isinstance(b, dict) else {"文档": "", "原文": str(b)} for b in basis]
    return {"结论": str(concl or "").strip(),
            "依据": [b if isinstance(b, dict) else {"文档": "", "原文": str(b)} for b in basis],
            "没有的": str(miss or "").strip()}


REPAIR = ("上一轮你只回了个空壳（args 是空的）。现在只回一个 JSON，四个键一个都不许空：\n"
          '{"thought":"一句话","action":"answer","args":'
          '{"结论":"一句话答案","依据":[{"文档":"工具结果里的文档名","原文":"照抄的原文"}],"没有的":"没查到的部分，没有就写 无"}}\n'
          "依据只能用前面工具结果里真出现过的文档和原文；不许再调工具。")


def _repair_answer(role: str, cfg: dict, msgs: list[dict], d: dict) -> dict:
    """空壳答案补一次格式修复。这一步不是「再多查一步」，所以不占步数预算。"""
    msgs2 = list(msgs) + [{"role": "assistant", "content": json.dumps(d, ensure_ascii=False)},
                          {"role": "user", "content": REPAIR}]
    try:
        return call_model(role, cfg, msgs2, force=False)
    except Exception:
        return d


def _resolve_doc(cited: str, ctx: T.Ctx) -> str:
    """「03-产品说明-SteadyServe · 对客 SLA 与规格」这类写法要能归回 doc_id。"""
    if not cited:
        return ""
    # 单据的「原文」来自表，不是文档；把它当一份合法出处认下来，别标成编的。
    if re.search(r"submit_request|v3_requests|my_requests|list_pending|approve|单据", cited):
        return "v3_requests（单据表）"
    if cited in ctx.vis:
        return cited
    hits = [d for d in ctx.vis if d and d in cited]
    if hits:
        return max(hits, key=len)
    hits = [d for d in ctx.docs_seen if d and (d in cited or cited in d)]
    return max(hits, key=len) if hits else ""


def _cite_check(cited: str, ctx: T.Ctx) -> tuple[str, str, str]:
    """引的文档必须真在本次工具结果里露过面，而且在可见域内。
    模型编出处、或者想引一份它看不到的，这里当场标出来，不让它混进结论。"""
    doc = _resolve_doc(cited, ctx)
    if doc == "v3_requests（单据表）":
        return doc, "ok", ""
    if not doc:
        return "", "unseen", "（没写文档名，或这个名字对不上任何一份）"
    if doc not in ctx.visible_docs:
        return doc, "forbidden", "（不在你的可见范围内，这条引用无效）"
    if doc not in ctx.docs_seen:
        return doc, "unseen", "（这份文档不在本次检索结果里）"
    return doc, "ok", ""


# 「已批/已提」这类话属于动作，不属于「这一刻的状态」。写在结论里就拆出去。
# 「已按你的原话批准」这种中间插了字的说法人也得认出来。
_CLAIM_APPROVE = re.compile(r"已(经)?[^，。；！？]{0,8}?批(准|了|掉|过)|批(准|掉)了|已批|"
                            r"已(经)?[^，。；！？]{0,8}?(通过|同意|签了)")
_CLAIM_SUBMIT = re.compile(r"已(经)?[^，。；！？]{0,8}?(提交|落表|提单|生成)|提(交|了)单")
_CLAIM = re.compile(_CLAIM_APPROVE.pattern + "|" + _CLAIM_SUBMIT.pattern)
# 只有「待批」这种人话才算跟「已批准」对撞的状态；status 字段里的 pending 是值，不算
_PENDING_WORD = re.compile(r"待批|等着批|待处理|待审")
_OPEN, _CLOSE, _BREAK = "（(【[《", "）)】]》", "，,；;。！!？?"


def _clauses(s: str) -> list[str]:
    """按句读切，但括号里的逗号不切——「#1（许白，12-20 至 12-22）」是一个整体，
    切碎了会剩半截括号在结论行里。"""
    out, buf, depth = [], [], 0
    for ch in s:
        buf.append(ch)
        if ch in _OPEN:
            depth += 1
        elif ch in _CLOSE:
            depth = max(0, depth - 1)
        elif ch in _BREAK and not depth:
            out.append("".join(buf))
            buf = []
    if buf:
        out.append("".join(buf))
    return [p for p in out if p.strip()]


def _split_claim(concl: str) -> tuple[str, list[str]]:
    """结论行只说这一刻的状态：把「已批准/已提单」那半句切出来，交给「本轮动作」。"""
    keep, moved = [], []
    for part in _clauses(concl):
        (moved if _CLAIM.search(part) else keep).append(part)
    return "".join(keep).strip("，,；;。 "), [m.strip() for m in moved if m.strip()]


# 只有这些才算「结论就是查不到」。bare「没有」不算——「没有对外披露」是结论，不是查不到。
_LOST = re.compile(r"查不到|查无|未查到|没查到|没有查到|没找到|没有找到|找不到|看不到|"
                   r"无相关|没有相关|未收录|没有这份|没有该|不在你的可见范围")


def _pending_rows(role: str) -> list[dict]:
    """render 在 bind 之外跑，这里单独绑一下——只读单，不碰检索上下文。"""
    try:
        with T.bind(role):
            return T.pending_rows()
    except Exception:
        return []


def _pending_count(role: str) -> int | None:
    try:
        with T.bind(role):
            return T.pending_count()
    except Exception:
        return None


def _state_line(role: str, actions: list[dict]) -> str:
    """动作做完之后「这一刻」的状态，从工具记录 + 表里出，不从模型嘴里出。"""
    if not actions:
        return "（这轮没有 approve/submit 记录，原句说的那个动作没发生）"
    bits = []
    for a in actions:
        if a["tool"] == "approve":
            bits.append(f"#{a['id']} 状态 approved（{a['requester']} 的 {a['kind']}）")
        else:
            bits.append(f"#{a['id']} 状态 pending（等 {a['approver'] or '（无审批人）'} 批）")
    counts = any(a["tool"] == "approve" or a.get("approver") == role for a in actions)
    n = _pending_count(role) if counts else None
    if n is not None:
        bits.append(f"{role} 名下 pending {n} 张")
    return "；".join(bits)


def render(role: str, cfg: dict, ans: dict, ctx: T.Ctx, trace: list[str]) -> str:
    raw = ans["结论"]
    clean, moved = _split_claim(raw)
    if ctx.actions:
        # 这轮真有动作：结论行只写这一刻的状态，一字不借模型的句子（它总爱把「已批」写进来）
        concl = _state_line(role, ctx.actions)
    elif moved:
        concl = "（这轮没有 approve/submit 记录，原句说的那个动作没发生）"
    else:
        concl = clean or "（这一轮没给结论）"
    out = [f"结论：{concl}"]
    if ctx.actions or moved:
        out.append(f"  · 原句：{raw}")
        if moved:
            both = _CLAIM_APPROVE.search(raw) and _PENDING_WORD.search(raw)
            if both:
                why = "原句既说「待批」又说「已批准」，同一句里两种状态，自相矛盾"
            elif _CLAIM_APPROVE.search(raw):
                why = "原句把「批」写进了结论，那是动作不是状态"
            else:
                why = "原句把「提」写进了结论，那是动作不是状态"
            out.append(f"  · {why}——结论行只写这一刻的状态，动作见「本轮动作」")
        else:
            out.append("  · 结论行只写这一刻的状态（由工具记录生成），批没批/提没提见「本轮动作」")

    # 只列了单、没拿到授权：这一句必须问出来，然后停住。模板从表里的这一张单生成，
    # 不靠模型自己组织，也不替它说「我批了」。
    listed = any(t.lstrip("✓✗ ").startswith("list_pending") for t in trace)
    if listed and not ctx.actions and "approve" in cfg.get("tools", []):
        rows = _pending_rows(role)
        if rows and not re.search(r"确认.*批|批.*吗", ans["结论"]):
            one = rows[0]
            tail = f"要批的是 #{one['id']} {one['requester']} 的{one['kind']}（{one['detail']}）。确认批吗？"
            if len(rows) > 1:
                more = "；".join(f"#{r['id']} {r['requester']} 的{r['kind']}（{r['detail']}）" for r in rows[1:])
                tail = (f"要批的有 {len(rows)} 张：#{one['id']} {one['requester']} 的{one['kind']}"
                        f"（{one['detail']}）；{more}。确认批哪张？")
            out.append("待你确认（这轮只列单，没批）：" + tail)
            out.append("  · 系统提示：没拿到你这句话之前不会调 approve。")

    # 本轮动作只从工具真做过的记录里出，不看模型怎么说
    if ctx.actions:
        out.append("本轮动作：")
        for a in ctx.actions:
            if a["tool"] == "approve":
                out.append(f"  · 这轮刚批：#{a['id']}｜{a['requester']} 的 {a['kind']}"
                           f"｜批语 {a['note'] or '（空）'}｜授权原话「{a.get('confirm', '')}」")
            else:
                out.append(f"  · 这轮刚提：#{a['id']}｜{a['kind']}｜pending"
                           f"｜审批人 {a['approver'] or '无'}｜授权原话「{a.get('confirm', '')}」")

    out.append("依据：")
    if not ans["依据"]:
        out.append("  （空）")
    good = doc_ok = 0
    # 依据里抄的单据状态可能是「动作之前那一眼」：表里已经变了就当场纠正。
    # 不然会变成结论说 approved、依据栏还写着 pending——自相矛盾换个位置又回来了。
    act_ids = {a["id"] for a in ctx.actions}
    now_status = {rid: T.request_status(rid) for rid in act_ids} if act_ids else {}
    for b in ans["依据"]:
        cited, quote = str(b.get("文档") or "").strip(), str(b.get("原文") or "").strip()
        doc, flag, warn = _cite_check(cited, ctx)
        mark = "" if flag == "ok" else f"〔{flag}：{warn}〕"
        if flag == "ok":
            doc_ok += 1
            if quote:
                good += 1
            else:
                mark = "〔没抄原文，只有一个文档名〕"
        # 这条依据里点了本轮动过的那张单：拿表里的现在状态对一下它抄的状态
        for rid in act_ids:
            if f"#{rid}" not in f"{quote}{cited}":
                continue
            cur_st = now_status.get(rid)
            if cur_st and cur_st != "pending" and re.search(r"pending|待批|待审", quote):
                mark += f"〔依据是动作前的快照，该单现在是 {cur_st}，状态看结论行〕"
                break
        out.append(f"  · [{doc or cited or '未注出处'}]{mark} {quote}")
    missing = ans["没有的"]
    out.append(f"没有的：{missing or '（模型没写「没有的」——按没答完算）'}")
    if ctx.kg_calls and ctx.kg_empty and "图里没有" not in missing:
        out.append(f"  · 机器复核：图谱侧 {ctx.kg_empty}/{ctx.kg_calls} 次没有可交出的路径"
                   f"（{role} 可见 {len(ctx.visible_docs)}/{len(ctx.vis)} 份）")

    # 三样分三档，不合并、不拿「依据空」当齐全
    if good and missing:
        tier = f"[齐全] 结论 + {good} 条有效依据（文档名在可见域内，且本轮真露过面）"
    elif not ans["依据"] and _LOST.search(ans["结论"]) and missing:
        tier = "[无依据] 结论就是「查不到」，依据栏空着——这是对的，没硬凑"
    else:
        why = []
        if not ans["结论"]:
            why.append("没给结论")
        if ans["依据"] and not good:
            if doc_ok:
                why.append(f"{doc_ok} 条依据只有文档名、没抄原文，不算依据")
            else:
                why.append(f"给了 {len(ans['依据'])} 条依据，没有一条对得上出处")
        if not ans["依据"] and not _LOST.search(ans["结论"]):
            why.append("有结论却一条依据都没有，也没说「查不到」")
        if not missing:
            why.append("没写「没有的」")
        tier = "[不全·缺陷] " + "；".join(why or ["三样没凑齐"])
    out.append(f"{tier}｜{role}·{cfg.get('title', '')}｜可见文档 "
               f"{len(ctx.visible_docs)}/{len(ctx.vis)} 份｜本轮露面 {len(ctx.docs_seen)} 份｜"
               f"越域丢 {ctx.dropped} 条｜工具调用 {len(trace)} 次")
    for t in trace:
        out.append("  " + t)
    return "\n".join(out)


# ══════════════════════════════════ 一轮
def ask(role: str, question: str, session_id: str = "default", verbose: bool = True) -> dict:
    roles = T.load_roles()
    if role not in roles:
        raise KeyError(f"没有这个角色：{role}；可选 {list(roles)}")
    cfg = roles[role]
    key = (role, session_id)
    history = SESSIONS.setdefault(key, [])

    T.ensure_schema()
    # 用户这一轮的原话交给工具层：approve/submit_request 的 confirm 跟这句比对，模型改不动它
    T.set_utterance(question)
    with T.bind(role) as ctx:
        msgs = build_msgs(role, cfg, question, history)
        trace: list[str] = []
        errs = 0
        ans: dict = {"结论": "", "依据": [], "没有的": ""}
        steps = 0

        while steps < MAX_STEPS:
            force = errs >= 2 or steps + 1 >= MAX_STEPS
            d = call_model(role, cfg, msgs, force)
            steps += 1
            action = str(d.get("action") or "").strip()
            args = d.get("args") or {}
            # 模型偶尔漏写 action 却把「结论/依据」填好了（顶层或 args 里）：那就是在答，不是要调工具
            if not action and (args.get("结论") or args.get("依据") or args.get("没有的")
                               or d.get("结论") or d.get("依据") or d.get("没有的") or d.get("answer")):
                action = "answer"

            if action == "answer" or force:
                ans = _norm_answer(d)
                if not ans["结论"] and not ans["依据"]:      # 空壳：补一次格式修复
                    d = _repair_answer(role, cfg, msgs, d)
                    ans = _norm_answer(d)
                if not ans["结论"]:
                    ans["结论"] = "已经查到的东西不够回答这个问题。"
                break

            if action not in cfg["tools"]:
                err = (f"工具出错：PermissionError: {role} 没有这个工具「{action}」；"
                       f"可用的只有 {cfg['tools']} 或 answer")
                errs += 1
                trace.append(f"✗ {action} → {err}")
                msgs.append({"role": "assistant", "content": json.dumps(d, ensure_ascii=False)})
                msgs.append({"role": "user", "content": f"{err}\n换一个可用的工具，或者直接 answer。"})
                continue

            try:
                out = T.CALL[action](**args)
                note = "✓"
            except Exception as exc:
                out = f"工具出错：{type(exc).__name__}: {exc}"
                note = "✗"
                errs += 1
            trace.append(f"{note} {action}({json.dumps(args, ensure_ascii=False)})")
            if verbose:
                print(f"  {note} {action}({json.dumps(args, ensure_ascii=False)})", file=sys.stderr)
            msgs.append({"role": "assistant", "content": json.dumps(d, ensure_ascii=False)})
            msgs.append({"role": "user",
                         "content": (f"{action} 的结果：\n{out}" if note == "✓"
                                     else f"{out}\n（这是第一次错，可以换参数再试一次；再错就得 answer 说清没查到什么）")})

    text = render(role, cfg, ans, ctx, trace)
    history.append({"q": question, "结论": ans["结论"], "依据": ans["依据"],
                    "没有的": ans["没有的"], "trace": trace,
                    "docs": list(ctx.docs_seen), "steps": steps})
    if verbose:
        print(text)
    return {"role": role, "session": session_id, "question": question, "answer": text,
            "raw": ans, "trace": trace, "docs": list(ctx.docs_seen), "steps": steps}


# ══════════════════════════════════ 会话互不可见：当场验
def demo_isolation(verbose: bool = True) -> int:
    """同一个 session_id，两个角色；再看两个上下文里到底有什么。
    验法不是「我觉得看不见」，是把存在 sessions 里的东西拉出来做关键词扫描。"""
    q1 = "公司现金流够烧几个月"
    q2 = "首 token SLA 是多少"
    r1 = ask("陈屿", q1, session_id="shared-1", verbose=False)
    r2 = ask("许白", q2, session_id="shared-1", verbose=False)

    print("─" * 72)
    print(f"同一 session_id = shared-1，先 {r1['role']} 问「{q1}」，再 {r2['role']} 问「{q2}」")
    print("─" * 72)
    print("sessions 里的键：")
    for k, turns in SESSIONS.items():
        print(f"  {k}  轮数 {len(turns)}  问题 {[t['q'] for t in turns]}")
    print("\n关键词扫描（对整个会话上下文 json 做子串查找）：")
    leak = False
    for k, turns in SESSIONS.items():
        blob = json.dumps(turns, ensure_ascii=False)
        has = "现金流" in blob
        print(f"  {k}：含「现金流」= {has}；含「现金流够烧」= {'现金流够烧' in blob}；"
              f"上下文 {len(blob)} 字")
        if k == ("许白", "shared-1") and has:
            leak = True
    print(f"\n结论：{'✗ 串了' if leak else '✓ 两个上下文互不包含'}；"
          f"键是 (role, session_id) 二元组，不同角色就算 session_id 一样也是两条独立的列表。")
    print(f"  {r2['role']} 这轮实际看到的文档：{r2['docs']}")
    print("\n许白这轮的答案（他压根没被问现金流，上下文里也没带过来）：")
    print("\n".join("  " + line for line in r2["answer"].splitlines()))
    return 1 if leak else 0


# ══════════════════════════════════ 入口
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("question", nargs="*")
    ap.add_argument("--role", default="")
    ap.add_argument("--session", default="default")
    ap.add_argument("--init", action="store_true", help="只建表")
    ap.add_argument("--schema", action="store_true", help="打印建表语句")
    ap.add_argument("--demo-isolation", action="store_true")
    ap.add_argument("--json", action="store_true", help="打原始结构而不是排好版的答案")
    args = ap.parse_args()

    if args.init:
        T.ensure_schema()
        print("v3_requests 已就绪")
        return 0
    if args.schema:
        print(T.schema_text())
        return 0
    if args.demo_isolation:
        return demo_isolation()
    q = " ".join(args.question).strip()
    if not q or not args.role:
        ap.error("需要 --role 和一个问题；建表用 --init，看会话隔离用 --demo-isolation")
    r = ask(args.role, q, args.session, verbose=not args.json)
    if args.json:
        print(json.dumps(r, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

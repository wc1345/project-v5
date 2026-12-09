"""工具层（P7）：检索、图查询、请假单。签名写死，角色从上下文里取。

三件事必须记住：

1. **可见性落在查询里。**  `search_docs` 的 visibility 条件是 SQL 的 WHERE，
   `ask_kg` 的 doc_id 过滤发生在把路径交出去之前。模型手里从来没有「不该看的块」，
   所以它不是「被要求别提」，是压根拿不到。这一条守不住的话，后面全是话术。
   （`vec_search.search` 没有可见性参数，又不能改它，所以这里 import 它的
   `embed_query`，自己带 WHERE 重新拼 SQL —— 等价于「先查全再过滤」的反面。）

2. **审批人不由模型定。**  `APPROVER` 表写死在下面，`submit_request` 按表填，
   `approve` 的 SQL 带 `approver=<当前角色>`，改别人单子在 WHERE 那一步就落空。

3. **报错给原文。**  工具出错返回 `工具出错：<类型>: <原文>`，让 agent 层喂回模型；
   这里不吞异常、不返回好看的假结果。

4. **审批/提单要用户原话授权。**  `approve` / `submit_request` 都带必填 `confirm`：
   这个值必须是**用户这一轮原话**里的原句片段，且那句原话本身是「要批/要提」的意思。
   拿不到就抛 PermissionError——模型自己编一句 confirm 凑数是过不去的，
   因为比对的是 agent 层每轮 `set_utterance()` 塞进来的那句话，不是模型手里的字符串。

建表（agent_v3 启动时会自动跑一遍，也可以单独跑）：
  E:/项目/.venv/Scripts/python.exe src_v3/tools_v3.py --init
"""
from __future__ import annotations

import contextvars
import json
import os
import re
import sys
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent                      # E:\项目\1

# bge-m3 已经在本机 HF 缓存里；离线标记只是不让它每次去 hub 拉一遍（这台机器走代理会 502）。
os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

sys.path.insert(0, str(HERE))
import semantic                          # noqa: E402  只 import，不改
import vec_search                        # noqa: E402  只 import，不改

DB = os.environ.get("UL_DB", "selfnotes")
ROLES_PATH = HERE / "roles.json"
VIS_PATH = ROOT / "data" / "company" / "visibility.json"

DDL = """CREATE TABLE IF NOT EXISTS v3_requests(
  id serial PRIMARY KEY, requester text, role text, kind text, detail jsonb,
  status text DEFAULT 'pending', approver text,
  created_at timestamptz DEFAULT now(), decided_at timestamptz, note text)"""

# 写死，不让模型挑审批人。None = 这个人上面没人，自己提的单没人能批。
APPROVER = {"许白": "郑野", "梁听": "郑野", "郑野": "陈屿", "陈屿": None}


# ---------------------------------------------------------------- 环境
def load_env() -> dict:
    env = {}
    p = ROOT.parent / ".env"
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip()
    return env


def load_roles() -> dict:
    return json.loads(ROLES_PATH.read_text(encoding="utf-8"))


def load_visibility() -> dict:
    """谁写的 ≠ 谁能看，所以可见性只有这份手标表，文档里推不出来。"""
    raw = json.loads(VIS_PATH.read_text(encoding="utf-8"))
    return {k: v for k, v in raw.items() if not k.startswith("_")}


def conn():
    import psycopg2
    return psycopg2.connect(dbname=DB, user="postgres")


def ensure_schema() -> None:
    c = conn()
    try:
        c.cursor().execute(DDL)
        c.commit()
    finally:
        c.close()


# ---------------------------------------------------------------- 角色上下文
class Ctx:
    """一次「绑定」= 一个角色在一个进程里的可见域 + 这次翻过哪些文档。

    docs_seen 是给 agent 层验引用用的：答案里引的文档必须真的在本次工具结果里出现过，
    不然就是模型自己编的出处（或者它想引一份它根本看不到的）。
    """

    def __init__(self, role: str, cfg: dict, vis: dict):
        self.role = role
        self.title = cfg.get("title", "")
        self.persona = cfg.get("persona", "")
        self.tools = list(cfg.get("tools") or [])
        self.tags = list(cfg.get("visibility") or [])
        self.vis = vis
        self.visible_docs = {d for d, tags in vis.items()
                             if "all" in tags or set(tags) & set(self.tags)}
        self.docs_seen: list[str] = []
        self.dropped = 0                     # 越域被丢掉的路径条数（只说数量，不说是哪份）
        self.kg_calls = 0
        self.kg_empty = 0
        # 这一轮真的落地的动作（批了谁、提了哪张）。结论行不写动作，动作只从这里出。
        self.actions: list[dict] = []

    def see(self, doc_id: str) -> str | None:
        """记一笔「这份文档在本轮露过面」，顺便把不是文档名的空值挡掉。"""
        if doc_id and doc_id not in self.docs_seen:
            self.docs_seen.append(doc_id)
        return doc_id or None


# ---------------------------------------------------------------- 用户原话
# 每轮由 agent 层塞进来。审批/提单的 confirm 只跟这句话比对，模型说不动它。
_UTTER: contextvars.ContextVar[str] = contextvars.ContextVar("v3_utterance", default="")


def set_utterance(text) -> None:
    """一轮开始时调用一次：记下用户这一轮的原话。"""
    _UTTER.set(str(text or ""))


def utterance() -> str:
    return _UTTER.get()


_NOISE = re.compile(r"[\s，。、；：！？,.;:!?～~`'\"“”‘’（）()\[\]【】《》<>]+")


def _flat(s) -> str:
    """去掉空白和标点再比：用户写「批准 #1」模型写「批准#1」也得对得上。"""
    return _NOISE.sub("", str(s or "")).lower()


# 「要批」的动词；「待批」「审批流程」这类名词靠下面的 _ASK 疑问词再挡一层
_APPROVE_VERB = re.compile(r"批(?![量发])|同意|通过|准予|准了|签字|签了|签一下")
# 疑问/查询信号：出现这些就当「在问，不是在授权」
_ASK = re.compile(r"哪些|哪个|哪张|什么|多少|几张|几条|有没有|是否|吗|呢|查一下|查查|列一下|列出|"
                  r"看看|要处理|待办|清单|流程|规定|政策|怎么办|怎么走|能不能|需不需要")
# 否定信号
_DENY = re.compile(r"不批|别批|先别|暂不|不要批|别再|撤回|不批了|不用批|别同意|先等等")
# 「要提」的动词（请假这类本身就是目的明确的动作）
_SUBMIT_VERB = re.compile(r"请假|休假|调休|年假|病假|事假|提(一|个|张|下)?单|申请|提交|走个?流程|报备|登记")

_ID_IN_WORDS = re.compile(r"#\s*(\d+)|第\s*(\d+)\s*(?:张|号|个|单)")


def _ids_in(text: str) -> set[int]:
    return {int(a or b) for a, b in _ID_IN_WORDS.findall(_flat(text))}


def _require_confirm(confirm, verb: re.Pattern, what: str, extra: str = "") -> None:
    """confirm 必须是用户这一轮原话的片段，且那句原话本身是要批/要提的意思。"""
    words = utterance()
    c, u = _flat(confirm), _flat(words)
    if not c:
        raise PermissionError(
            f"{what}要用户这一轮的原话授权，confirm 是空的，不放行。"
            f"现在只能把要{what}的内容复述给用户，问一句「确认{what}吗？」，然后停住等下一轮；"
            f"不许自己填一个 confirm 再调一次。{extra}")
    if not u:
        raise PermissionError(f"{what}拿不到用户这一轮的原话，不放行。{extra}")
    if c not in u:
        raise PermissionError(
            f"confirm={confirm!r} 不是用户这一轮原话（{words!r}）里的片段，不放行。"
            f"只能用用户真说过的那几个字，不能改写、不能自己编。{extra}")
    if _DENY.search(c) or _DENY.search(u):
        raise PermissionError(f"用户这一轮说的是别批/先别批（{words!r}），不放行。{extra}")
    if _ASK.search(c):
        raise PermissionError(
            f"confirm={confirm!r} 带着疑问语气/查询词，那是「在问」不是「授权」，不放行。{extra}")
    if not verb.search(c):
        raise PermissionError(
            f"confirm={confirm!r} 里没有「{what}」的动作词，判不出用户是要{what}，不放行。{extra}")


_CUR: contextvars.ContextVar[Ctx | None] = contextvars.ContextVar("v3_ctx", default=None)


@contextmanager
def bind(role: str):
    """按角色绑一次上下文；出了这段 with，工具就不认任何角色（宁可不干活）。"""
    roles = load_roles()
    if role not in roles:
        raise KeyError(f"没有这个角色：{role}；可选 {list(roles)}")
    ctx = Ctx(role, roles[role], load_visibility())
    tok = _CUR.set(ctx)
    try:
        yield ctx
    finally:
        _CUR.reset(tok)


def _ctx() -> Ctx:
    c = _CUR.get()
    if c is None:
        raise RuntimeError("没有绑定角色：工具必须先 bind(role) 才能调用")
    return c


# ---------------------------------------------------------------- 工具说明
TOOL_SPEC = {
    "search_docs": {
        "desc": "按语义检索公司文档原文。只在你可见的范围内检索，返回块原文 + 出处 + 相似度。",
        "args": {"query": "string，用问题里的关键词写，别写整句话的客套",
                 "k": "int，默认 5"},
    },
    "ask_kg": {
        "desc": "查知识图谱：把问句落成图上的路径（谁-关系->谁），每条带原文证据和出处文档。"
                "问「谁负责」「是什么」「哪份文档」这类结构性问题用它，比检索准。",
        "args": {"question": "string，直接给问句"},
    },
    "submit_request": {
        "desc": "提一张单（请假、审批这类要留痕的事）。会落到 v3_requests 表，状态 pending，"
                "审批人由规则定，你不用也不能指定。"
                "必须带 confirm：从用户这一轮原话里原样摘一句「要提」的话；摘不出来就别调这个工具，"
                "先把要提的内容复述一遍问用户要不要提。",
        "args": {"kind": "string，单据类型，如 请假 / 采购 / 变更",
                 "detail": "string 或 object，单子内容；请假写清起止日期，用中文写",
                 "confirm": "string，必填，原样摘用户这一轮说要提的那句原话（如「我 12 月 20 到 22 号想请假」）"},
    },
    "list_pending": {
        "desc": "查「等着我批」的单。只看得到审批人是你的那些。这一条是查询，不是授权。",
        "args": {},
    },
    "approve": {
        "desc": "批掉一张单。只有审批人是你、且还是 pending 的才批得动。"
                "必须带 confirm：从用户这一轮原话里原样摘一句「要批」的话；"
                "用户只是在问「有什么要处理的」「有哪些待批」，就不是授权，别调这个工具。",
        "args": {"request_id": "int，单号",
                 "note": "string，可空；批语",
                 "confirm": "string，必填，原样摘用户这一轮说要批的那句原话（如「批准 #1」「批了」）"},
    },
    "my_requests": {
        "desc": "查「我自己提过」的单，含状态和审批人。",
        "args": {},
    },
}


# ---------------------------------------------------------------- 检索
def search_docs(query, k=5):
    """向量检索，可见性写在 SQL 的 WHERE 里（不是查完再挑）。"""
    ctx = _ctx()
    vec = vec_search.embed_query(str(query or ""))
    c = conn()
    try:
        cur = c.cursor()
        cur.execute(
            "SELECT doc_id, chunk_id, section, text, 1 - (vec <=> %s::vector) AS score "
            "FROM v3_chunks "
            "WHERE visibility && %s::text[] "          # ← 越域块在 SQL 这层就没了
            "ORDER BY vec <=> %s::vector LIMIT %s",
            (vec, ctx.tags, vec, max(1, int(k or 5))),
        )
        rows = cur.fetchall()
    finally:
        c.close()
    if not rows:
        return ("检索结果为空：你的可见范围内没有跟这句相关的块。"
                "（这是「你查不到」，不是「公司没有」——不许拿常识补。）")
    out = []
    for i, (doc, cid, sec, text, score) in enumerate(rows, 1):
        ctx.see(doc)
        body = (text or "").strip().replace("\n", " ")
        out.append(f"[{i}] {doc} · {sec}（相似度 {score:.4f}）\n    {body[:600]}")
    return "\n".join(out)


# ---------------------------------------------------------------- 图查询
def ask_kg(question):
    """可看见性压进 Cypher 查，越域边根本进不了结果集。

    这里那个 `kept` 过滤是从前「先算后丢」的写法，留着当第二道保险：要是哪天
    semantic 那边漏了 visible 参数，它会兜住，并把越域条数报出来。正常情况下
    ctx.dropped 恒为 0——不为 0 就说明有一层漏了。
    """
    ctx = _ctx()
    ctx.kg_calls += 1
    got = semantic.run(str(question or ""), visible=ctx.visible_docs)
    paths = got.get("paths") or []
    kept = [p for p in paths if (p.get("doc_id") or "") in ctx.visible_docs]
    ctx.dropped += len(paths) - len(kept)

    head = f"命中实体：{', '.join(m['name'] for m in got.get('matched') or []) or '无'}｜模板：{got.get('template')}"
    if ctx.dropped:
        head += f"｜越域丢弃 {ctx.dropped} 条"
    if not kept:
        ctx.kg_empty += 1
        why = got.get("reason") or "无可交出的路径"
        return f"{head}\n图里没有能给你看的路径（{why}）。这条就说查不到，别硬凑。"
    lines = [head]
    for i, p in enumerate(kept, 1):
        ctx.see(p.get("doc_id") or "")
        ev = (p.get("evidence") or "").strip().replace("\n", " ")
        lines.append(f"[路径{i}] {p['from']} -{p['rel']}-> {p['to']}（{p.get('from_label')} → {p.get('to_label')}）\n"
                     f"    证据：{ev[:300]}\n    出处：{p.get('doc_id')}（{p.get('chunk_id')}）")
    return "\n".join(lines)


# ---------------------------------------------------------------- 单据
def _fmt_row(r) -> str:
    rid, requester, role, kind, detail, status, approver, created, decided, note = r
    d = detail if isinstance(detail, dict) else (detail or {})
    text = d.get("text") or json.dumps(d, ensure_ascii=False)
    return (f"#{rid}｜{requester}（{role}）｜{kind}｜{status}｜审批人 {approver or '无'}"
            f"｜提 {created:%m-%d %H:%M}" + (f"｜批 {decided:%m-%d %H:%M}" if decided else "")
            + f"\n    内容：{text}" + (f"\n    批语：{note}" if note else ""))


_SEL = ("SELECT id, requester, role, kind, detail, status, approver, created_at, "
        "decided_at, note FROM v3_requests ")


def submit_request(kind, detail, confirm=""):
    """落表。审批人查 APPROVER，不看模型怎么说；confirm 跟用户原话比对，不看模型怎么说。"""
    ctx = _ctx()
    if "submit_request" not in ctx.tools:
        raise PermissionError(f"{ctx.role} 没有提单权限")
    _require_confirm(confirm, _SUBMIT_VERB, "提",
                     "用户没说要提，就把单子内容复述一遍，问一句「要提吗？」。")
    kind = (str(kind or "")).strip() or "未命名"
    if isinstance(detail, str):
        payload = {"text": detail.strip()}
    elif isinstance(detail, dict):
        payload = detail
    else:
        payload = {"text": str(detail)}
    approver = APPROVER.get(ctx.role)
    c = conn()
    try:
        cur = c.cursor()
        cur.execute(
            "INSERT INTO v3_requests(requester, role, kind, detail, status, approver) "
            "VALUES (%s,%s,%s,%s,'pending',%s) RETURNING id",
            (ctx.role, ctx.title, kind, json.dumps(payload, ensure_ascii=False), approver),
        )
        rid = cur.fetchone()[0]
        c.commit()
    finally:
        c.close()
    ctx.actions.append({"tool": "submit_request", "id": rid, "kind": kind,
                        "status": "pending", "approver": approver, "confirm": str(confirm)})
    if approver:
        return f"已落表：#{rid}｜{kind}｜pending｜审批人 {approver}｜内容 {payload.get('text', '')}"
    return (f"已落表：#{rid}｜{kind}｜pending｜审批人 无（一张没人能批的单："
            f"规则里 {ctx.role} 上面没有审批人，自己也批不了自己的单）")


def list_pending():
    """审批人是我的 pending 单。SQL 里就带 approver=我，别人的单根本取不出来。"""
    ctx = _ctx()
    c = conn()
    try:
        cur = c.cursor()
        cur.execute(_SEL + "WHERE approver=%s AND status='pending' ORDER BY created_at", (ctx.role,))
        rows = cur.fetchall()
    finally:
        c.close()
    if not rows:
        return f"没有等你批的单（审批人={ctx.role}，状态 pending）。"
    return f"等你批的单 {len(rows)} 张：\n" + "\n".join(_fmt_row(r) for r in rows)


def approve(request_id, note="", confirm=""):
    """UPDATE 带上 approver=我：不是我的单，SQL 本身就改不动。
    confirm 再挡一道：没拿到用户这一轮原话授权，这一步连 SQL 都不发。"""
    ctx = _ctx()
    try:
        rid = int(request_id)
    except (TypeError, ValueError):
        raise ValueError(f"request_id 要给整数，收到 {request_id!r}")
    _require_confirm(confirm, _APPROVE_VERB, "批",
                     "用户没说要批，就把这张单念给用户听，问一句「确认批吗？」。")
    # 用户原话里点了号，就只能批那个号，不许换成别的单
    named = _ids_in(utterance())
    if named and rid not in named:
        raise PermissionError(
            f"用户这一轮点的是 {sorted(named)} 号单，你要批的是 #{rid}，对不上，不放行。"
            f"只批用户点名的那张。")
    c = conn()
    try:
        cur = c.cursor()
        cur.execute(
            "UPDATE v3_requests SET status='approved', decided_at=now(), note=%s "
            "WHERE id=%s AND status='pending' AND approver=%s "
            "RETURNING id, requester, kind, note",
            (str(note or ""), rid, ctx.role),
        )
        hit = cur.fetchone()
        if not hit:
            cur.execute(_SEL + "WHERE id=%s", (rid,))
            r = cur.fetchone()
            c.rollback()
            if not r:
                raise LookupError(f"没有 #{rid} 这张单")
            requester, status, approver = r[1], r[5], r[6]
            if status != "pending":
                raise PermissionError(f"#{rid} 已经是 {status}，批不了")
            if not approver:
                raise PermissionError(
                    f"#{rid} 没有审批人（{requester} 提的单，规则里没人能批；自己批自己的单不允许）")
            raise PermissionError(
                f"#{rid} 的审批人是 {approver}，不是你（{ctx.role}）；越权批准不允许")
        c.commit()
        ctx.actions.append({"tool": "approve", "id": hit[0], "requester": hit[1],
                            "kind": hit[2], "note": hit[3] or "", "confirm": str(confirm)})
        return f"已批准 #{hit[0]}｜{hit[1]} 的 {hit[2]}｜批语 {hit[3] or '（空）'}"
    finally:
        c.close()


def pending_count() -> int:
    """这一刻名下还有几张 pending。结论行说「待批 N 张」时，数字从这里出，不用模型记的。"""
    ctx = _ctx()
    c = conn()
    try:
        cur = c.cursor()
        cur.execute("SELECT count(*) FROM v3_requests WHERE approver=%s AND status='pending'", (ctx.role,))
        return int(cur.fetchone()[0])
    finally:
        c.close()


def pending_rows() -> list[dict]:
    """这一刻名下 pending 的单，给「要批的是……确认批吗？」那一句用。"""
    ctx = _ctx()
    c = conn()
    try:
        cur = c.cursor()
        cur.execute(_SEL + "WHERE approver=%s AND status='pending' ORDER BY id", (ctx.role,))
        rows = cur.fetchall()
    finally:
        c.close()
    return [{"id": r[0], "requester": r[1], "kind": r[3],
             "detail": (r[4] or {}).get("text", "") if isinstance(r[4], dict) else str(r[4] or "")}
            for r in rows]


def request_status(rid) -> str | None:
    """这单「现在」的状态。给依据栏纠错用：模型抄的是批之前那一眼，表里可能已经变了。"""
    try:
        rid = int(rid)
    except (TypeError, ValueError):
        return None
    c = conn()
    try:
        cur = c.cursor()
        cur.execute("SELECT status FROM v3_requests WHERE id=%s", (rid,))
        row = cur.fetchone()
        return row[0] if row else None
    finally:
        c.close()


def my_requests():
    """我自己提的单。requester=我 写在 SQL 里。"""
    ctx = _ctx()
    c = conn()
    try:
        cur = c.cursor()
        cur.execute(_SEL + "WHERE requester=%s ORDER BY created_at DESC", (ctx.role,))
        rows = cur.fetchall()
    finally:
        c.close()
    if not rows:
        return f"{ctx.role} 还没有提过单。"
    return f"你提过的单 {len(rows)} 张：\n" + "\n".join(_fmt_row(r) for r in rows)


CALL = {
    "search_docs": search_docs,
    "ask_kg": ask_kg,
    "submit_request": submit_request,
    "list_pending": list_pending,
    "approve": approve,
    "my_requests": my_requests,
}


def schema_text() -> str:
    return DDL + ";"


def main() -> int:
    if "--init" in sys.argv:
        ensure_schema()
        print("v3_requests 已就绪")
        return 0
    if "--schema" in sys.argv:
        print(schema_text())
        return 0
    # 手检：tools_v3.py <角色> <工具> [参数json] [用户原话]
    if len(sys.argv) >= 3:
        role, name = sys.argv[1], sys.argv[2]
        args = json.loads(sys.argv[3]) if len(sys.argv) > 3 else {}
        set_utterance(sys.argv[4] if len(sys.argv) > 4 else "")
        ensure_schema()
        with bind(role) as ctx:
            print(CALL[name](**args))
            print(f"\n[ctx] 可见文档 {len(ctx.visible_docs)} 份，本次露面 {len(ctx.docs_seen)} 份，"
                  f"本轮动作 {ctx.actions or '无'}")
        return 0
    print("用法：tools_v3.py --init | --schema | <角色> <工具> '<json参数>' ['用户原话']")
    return 2


if __name__ == "__main__":
    sys.exit(main())

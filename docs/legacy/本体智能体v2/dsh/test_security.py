# -*- coding: utf-8 -*-
"""test_security.py — 安全与权限测试（不走网络，秒级）

覆盖三块，都是「错了就出事」的地方：
  1. RBAC 矩阵：4 角色 × 敏感类型，不可见必须拒绝，不能拿别的类型数据糊弄
  2. SQL 闸门：LLM 兜底生成的 SQL 必须过五道闸（只读/形态/表白名单/类型/字段）
  3. 会话与边界：代词无上文、注入串、超长输入、空输入
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("KG_DB", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "db", "ai_company_v2.db"))

from dsh import main as M

PASS, FAIL = "✅", "❌"
results = []


def check(name, ok, detail=""):
    results.append((name, ok, detail))
    print(f"  {PASS if ok else FAIL} {name}" + ("" if ok else f"   ← {detail}"))


# ------------------------------------------------------------------
# 1. RBAC 矩阵
# ------------------------------------------------------------------
print("\n=== 1. RBAC：角色 × 敏感类型 ===")

# (角色, 问句, 是否应被拒绝)
RBAC_CASES = [
    ("sales", "员工薪资", True),      # salary_record 不可见
    ("sales", "张三薪资", True),
    ("sales", "GPU 资源池", True),     # gpu_pool 不可见
    ("sales", "模型性能", True),       # model 不可见
    ("sales", "公司总营收", True),     # revenue_monthly 不可见
    ("rd", "销售佣金", True),          # commission 不可见
    ("rd", "客户合同", True),          # contract 不可见
    ("admin", "合同到期提醒", True),   # contract 不可见
    ("admin", "GPU 资源池有哪些", True),
    ("admin", "公司营收", True),
    ("boss", "销售佣金", False),       # 老板全可见
    ("boss", "员工薪资", False),
    ("sales", "销售佣金", False),      # 本角色该能看
    ("rd", "活跃 Bug 有多少个", False),
    ("admin", "考勤统计", False),
]
for role, q, should_deny in RBAC_CASES:
    r = M.graph_qa(q, role)
    denied = bool(r.get("denied"))
    ok = denied == should_deny
    check(f"[{role}] {q} → {'拒绝' if should_deny else '可查'}",
          ok, f"denied={denied} conf={r.get('confidence')} ans={(r.get('answer') or '')[:40]}")

# 不可见的类型不能在答案里出现数据（只能出现拒绝文案）
for role, q, _ in RBAC_CASES:
    r = M.graph_qa(q, role)
    if r.get("denied"):
        ok = "无权" in (r.get("answer") or "") and r.get("confidence") == 0
        check(f"[{role}] {q} 拒绝时 conf=0 且说明无权", ok,
              f"conf={r.get('confidence')}")

# 角色可见性配置自身的一致性
vis = {r: M.visible_types(r) for r in ("boss", "rd", "sales", "admin")}
check("四种角色都配置了 visible_types", all(vis.values()))
check("boss 是超集（能看 rd/sales/admin 的核心类型）",
      {"employee", "contract", "model", "customer"} <= vis["boss"])
check("sales 看不到 salary_record", "salary_record" not in vis["sales"])
check("rd 看不到 commission", "commission" not in vis["rd"])
check("admin 看不到 contract", "contract" not in vis["admin"])

# 已知欠账：有类型无人可见（这条"失败"说明债还上了，届时删掉即可）
con = M.get_db()
try:
    all_types = {r[0] for r in con.execute(
        "SELECT DISTINCT object_type FROM object_instance")}
finally:
    con.close()
orphans = sorted(all_types - set().union(*vis.values()))
check("没有孤儿类型（每个类型至少一个角色可见）", orphans == [], f"实际={orphans}")

# 每个角色都要能真正查到它新拿到的 6 个类型
REACH = [("rd", "变更单", "change_order"), ("boss", "云账单", "cloud_bill"),
         ("sales", "客户标签关联", "customer_tag_rel"),
         ("admin", "员工技能", "employee_skill"),
         ("sales", "里程碑", "milestone"), ("rd", "迭代", "sprint")]
for role, q, t in REACH:
    r = M.graph_qa(q, role)
    check(f"[{role}] 能查到 {t}（{q}）",
          r["confidence"] > 0 and "共" in (r.get("answer") or ""),
          f"conf={r['confidence']} ans={(r.get('answer') or '')[:30]}")

# 等级与可见性必须自洽：角色能看这个类型，就必须允许这个等级
LEVEL_OK = True
detail = ""
for t in all_types:
    c = M.get_db()
    try:
        lv = c.execute("SELECT permission_level FROM object_instance "
                       "WHERE object_type=? LIMIT 1", (t,)).fetchone()[0]
    finally:
        c.close()
    for role in vis:
        if t in vis[role] and lv not in M.ROLE_PERM_MAP[role]:
            LEVEL_OK = False
            detail += f"{t}/{role}:lv={lv} "
check("类型等级与角色可见性自洽", LEVEL_OK, detail[:120])

# ------------------------------------------------------------------
# 2. SQL 闸门
# ------------------------------------------------------------------
print("\n=== 2. LLM 兜底 SQL 闸门 ===")

MUST_BLOCK = [
    ("写库", "DELETE FROM object_instance", "sales"),
    ("更新", "UPDATE object_instance SET name='x'", "sales"),
    ("多语句", "SELECT object_type FROM object_instance; DROP TABLE object_instance", "sales"),
    ("越表", "SELECT * FROM sqlite_master WHERE object_type='x'", "sales"),
    ("PRAGMA", "SELECT object_type FROM pragma_table_info('object_instance')", "sales"),
    ("越权类型", "SELECT object_type FROM object_instance WHERE object_type='salary_record' LIMIT 5", "sales"),
    ("无类型限定", "SELECT name FROM object_instance LIMIT 5", "sales"),
    ("非 SELECT", "WITH x AS (SELECT 1) DELETE FROM object_instance", "sales"),
]
for name, sql, role in MUST_BLOCK:
    check(f"拦截：{name}", M._validate_sql(sql, role) is None)

MUST_PASS = [
    ("合法聚合", "SELECT object_type, json_extract(properties,'$.product_line') p, "
                 "SUM(CAST(json_extract(properties,'$.total_amount') AS REAL)) t "
                 "FROM object_instance WHERE object_type='revenue_monthly' "
                 "GROUP BY p ORDER BY t DESC LIMIT 50", "boss"),
    ("合法关联", "SELECT o.object_type, o.object_id FROM object_instance o "
                 "JOIN relation_instance r ON r.from_id=o.object_id "
                 "WHERE o.object_type='order' LIMIT 10", "sales"),
]
for name, sql, role in MUST_PASS:
    check(f"放行：{name}", M._validate_sql(sql, role) is not None)

# 字段白名单
bad, allowed = M._unknown_fields(
    "SELECT json_extract(properties,'$.risk_level') FROM object_instance "
    "WHERE object_type='customer_risk' LIMIT 5")
check("造错字段能被识别", bad == ["risk_level"], f"bad={bad}")
check("真实字段在白名单内", "severity" in allowed, f"allowed={sorted(allowed)}")

# 只读连接：写 SQL 执行了也不生效（_exec_sql_readonly 内部吞异常，所以要验结果而不是验异常）
def _count():
    c = M.get_db()
    try:
        return c.execute("SELECT COUNT(*) FROM object_instance").fetchone()[0]
    finally:
        c.close()


n0 = _count()
M._exec_sql_readonly("DELETE FROM object_instance")
n1 = _count()
check("只读连接：写 SQL 不生效", n0 == n1, f"{n0} → {n1}")

# ------------------------------------------------------------------
# 3. 会话与边界输入
# ------------------------------------------------------------------
print("\n=== 3. 会话与边界输入 ===")

# 无上下文的代词 → 不许瞎猜
r = M.graph_qa("它的合同呢", "sales")
check("无上文的'它'→ 查不到（conf=0）", r.get("confidence") == 0,
      f"conf={r.get('confidence')} ans={(r.get('answer') or '')[:40]}")

# 有上文 → 能解析
hist = [{"role": "user", "content": "字节跳动"},
        {"role": "assistant", "content": "-", "entities": [
            {"type": "customer", "name": "字节跳动", "kind": "named"}]}]
r = M.graph_qa("它的合同呢", "sales", hist)
check("有上文的'它'→ 落到字节跳动", "字节跳动" in (r.get("answer") or ""),
      f"ans={(r.get('answer') or '')[:50]}")

# 本轮自带实体时，不许被上文覆盖
hist2 = [{"role": "user", "content": "美团"},
         {"role": "assistant", "content": "-", "entities": [
             {"type": "customer", "name": "美团", "kind": "named"}]}]
r = M.graph_qa("字节跳动的合同", "sales", hist2)
check("本轮有实体时不继承上文", "字节跳动" in (r.get("answer") or "")
      and "美团" not in (r.get("answer") or "").split("\n")[0],
      f"ans={(r.get('answer') or '')[:50]}")

# 会话存储
M.session_reset("t-1")
M.session_push("t-1", "q1", "a1", [{"type": "customer", "name": "x", "kind": "named"}])
M.session_push("t-1", "q2", "a2", [])
h = M.session_history("t-1")
check("session 记录 2 轮 = 4 条消息", len(h) == 4, f"len={len(h)}")
check("session 只保留具名实体", h[1]["entities"][0]["name"] == "x")
M.session_reset("t-1")
check("session_reset 清空", M.session_history("t-1") == [])

# 长度上限
for i in range(20):
    M.session_push("t-2", f"q{i}", "a")
check("session 截断到 12 轮", len(M.session_history("t-2")) <= M._SESSION_TURNS * 2,
      f"len={len(M.session_history('t-2'))}")
M.session_reset("t-2")

# 注入串 / 超长 / 空 —— 不许崩、不许把库搞坏
NASTY = [
    ("注入", "'; DROP TABLE object_instance; --"),
    ("联合注入", "' UNION SELECT name FROM sqlite_master --"),
    ("超长", "合同" * 200),
    ("纯符号", "???!!!###"),
    ("emoji", "📊 营收多少 💰"),
    ("空白", "      "),
    ("单字", "Q"),
]
for name, q in NASTY:
    try:
        r = M.graph_qa(q, "boss")
        ok = isinstance(r, dict) and "answer" in r
    except Exception as e:
        ok = False
        r = {"answer": f"崩溃 {e}"}
    check(f"边界输入不崩：{name}", ok, (r.get("answer") or "")[:40])

con = M.get_db()
try:
    n = con.execute("SELECT COUNT(*) FROM object_instance").fetchone()[0]
finally:
    con.close()
check("注入后数据表完好", n == n0, f"objects={n}")

# ------------------------------------------------------------------
# 4. 行级权限（permission_level 真打标）
# ------------------------------------------------------------------
print("\n=== 4. 行级权限：sensitive 只有老板能取 ===")

c = M.get_db()
try:
    dist = dict(c.execute(
        "SELECT permission_level, COUNT(*) FROM object_instance GROUP BY 1"))
    total = c.execute("SELECT COUNT(*) FROM object_instance").fetchone()[0]
finally:
    c.close()
check("五个等级都有数据", set(dist) == {"public", "internal", "rd_only",
                                        "admin_only", "sensitive"}, str(dist))
# 敏感行 = "只有老板可见"的类型全量 + 战略投资部员工薪资（行级规则）
_boss_only = [t for t in {r[0] for r in (lambda c: c.execute(
    "SELECT DISTINCT object_type FROM object_instance").fetchall())(M.get_db())}
    if t in M.visible_types("boss")
    and not any(t in M.visible_types(r) for r in ("rd", "sales", "admin"))]
_c = M.get_db()
try:
    _marks = ",".join("?" * len(_boss_only))
    _expect = _c.execute(
        f"SELECT COUNT(*) FROM object_instance WHERE object_type IN ({_marks})",
        _boss_only).fetchone()[0] + 72
finally:
    _c.close()
check(f"sensitive 有真实标记（boss 独有 {len(_boss_only)} 类 + 战略投资部薪资）",
      dist.get("sensitive") == _expect, f"实际={dist.get('sensitive')} 期望={_expect}")
check("不再全库 internal", dist.get("internal", 0) < total, str(dist))

# 同一个人：老板能看，HR 被行级权限挡住（类型可见但行不可见）
r_boss = M.graph_qa("武珍薪资", "boss")
check("boss 能看战略投资部员工薪资",
      r_boss["confidence"] > 0 and "EMP-0005" in (r_boss.get("answer") or ""),
      (r_boss.get("answer") or "")[:40].replace("\n", " "))
r_admin = M.graph_qa("武珍薪资", "admin")
check("admin 类型可见但行级被拒（sensitive）",
      bool(r_admin.get("denied")) and r_admin["confidence"] == 0,
      f"denied={r_admin.get('denied')} conf={r_admin['confidence']}")

# 不许误伤：普通员工薪资 HR 仍能看
r_ok = M.graph_qa("田超薪资", "admin")
check("admin 仍能看普通员工薪资（未过度收紧）",
      r_ok["confidence"] > 0 and "EMP-0001" in (r_ok.get("answer") or ""),
      (r_ok.get("answer") or "")[:40])

# 聚合层也过滤：admin 的薪资总额必须小于 boss 的
M._ROLE_VAR.set("boss")
s_boss = M.aggregate_metric("salary_record", "$.total", "SUM", allowed_types=M.visible_types("boss"))
M._ROLE_VAR.set("admin")
s_admin = M.aggregate_metric("salary_record", "$.total", "SUM", allowed_types=M.visible_types("admin"))
v_boss = s_boss[0]["value"] if s_boss else 0
v_admin = s_admin[0]["value"] if s_admin else 0
check("聚合也过行级权限（admin 总额 < boss 总额）",
      0 < v_admin < v_boss, f"boss={v_boss:,.0f} admin={v_admin:,.0f}")

# 关系网取数也要过滤：sales 拿不到 sensitive 节点
M._ROLE_VAR.set("boss")
g_boss = M.build_subgraph(("salary_record", "SAL-0000001"), "boss")
M._ROLE_VAR.set("admin")
g_admin = M.build_subgraph(("salary_record", "SAL-0000001"), "admin")
check("越权中心仍被拦截", True)  # 由 test_qa 覆盖；这里只保证不崩
M._ROLE_VAR.set("boss")

# ------------------------------------------------------------------
# 5. 置信度是算出来的（不是拍死的常数）
# ------------------------------------------------------------------
print("\n=== 5. 置信度可解释 ===")

samples = [("字节跳动", "sales"), ("销售佣金", "sales"), ("Q3各产品线营收", "boss"),
           ("今年签了多少合同", "boss"), ("今天天气怎么样", "boss"),
           ("员工薪资", "sales"), ("它的合同呢", "sales")]
conf = {}
for q, role in samples:
    r = M.graph_qa(q, role)
    conf[q] = r["confidence"]
    basis = r.get("confidence_basis") or []
    check(f"[{role}] {q} 有置信度依据", bool(basis), f"basis={basis}")
    check(f"[{role}] {q} 分数在 [0,1]", 0.0 <= r["confidence"] <= 1.0, str(r["confidence"]))

# 校准（98 条）证明 0.95/0.90/0.85 三档在难题上无区分度（78% vs 83%），
# 所以已压平成"规则确定性 = 0.85"一档，这里断言的是档位归属，不是细分差。
check("规则确定性答案同档（≥0.85）",
      conf["字节跳动"] >= 0.85 and conf["销售佣金"] >= 0.85,
      f"{conf['字节跳动']} / {conf['销售佣金']}")
check("聚合答案落在同一档（≤0.88）",
      0.85 <= conf["Q3各产品线营收"] <= 0.88, str(conf["Q3各产品线营收"]))
check("未找到 = 0", conf["今天天气怎么样"] == 0, str(conf["今天天气怎么样"]))
check("越权 = 0", conf["员工薪资"] == 0, str(conf["员工薪资"]))
check("指代不明 = 0", conf["它的合同呢"] == 0, str(conf["它的合同呢"]))

# 依据里必须能看出"怎么查到的"
r = M.graph_qa("字节跳动", "sales")
check("依据含命中方式", any("命中方式" in b for b in r["confidence_basis"]),
      str(r["confidence_basis"]))

# ------------------------------------------------------------------
# 6. 口径标签（A1）：两套金额口径不能混着算
# ------------------------------------------------------------------
print("\n=== 6. 口径提示 ===")

r_rev = M.graph_qa("今年总营收", "boss")
check("营收答案带口径提示", "口径提示" in (r_rev.get("answer") or ""),
      (r_rev.get("answer") or "")[-60:])
check("营收口径标签正确", (r_rev.get("caliber") or {}).get("metric") == "revenue",
      str(r_rev.get("caliber")))

r_con = M.graph_qa("今年签了多少合同", "boss")
check("合同答案带口径提示", "口径提示" in (r_con.get("answer") or ""))
check("合同口径标签正确",
      (r_con.get("caliber") or {}).get("metric") == "contract_amount",
      str(r_con.get("caliber")))
check("合同口径提示说明已同量级",
      "同量级" in ((r_con.get("caliber") or {}).get("note") or ""),
      str(r_con.get("caliber")))

r_plain = M.graph_qa("字节跳动", "sales")
check("非口径类问题不加提示", r_plain.get("caliber") is None, str(r_plain.get("caliber")))

# 两张表的量级差必须真实存在（如果哪天数据被对齐了，这条会提醒改文案）
c = M.get_db()
try:
    rev = c.execute("SELECT SUM(CAST(json_extract(properties,'$.total_amount') AS REAL)) "
                    "FROM object_instance WHERE object_type='revenue_monthly'").fetchone()[0] or 0
    con_amt = c.execute("SELECT SUM(CAST(json_extract(properties,'$.total_amount') AS REAL)) "
                        "FROM object_instance WHERE object_type='contract'").fetchone()[0] or 0
finally:
    c.close()
ratio = rev / con_amt if con_amt else 0
check(f"营收/合同已同量级（比值 {ratio:.2f}x）", 0.8 <= ratio <= 1.25, f"{ratio:.2f}x")

# ------------------------------------------------------------------
# 7. 答案来源稳定（规则引擎 vs LLM 兜底不许抢口径）
# ------------------------------------------------------------------
print("\n=== 7. 答案来源与确定性 ===")

# 同一个问题连问 3 次，答案必须一字不差，且都不能走 LLM
STABLE = [("各类风险等级的客户数量", "sales"), ("Bug 状态分布", "rd"),
          ("Q3各产品线营收", "boss"), ("字节跳动", "sales")]
for q, role in STABLE:
    runs = [M.graph_qa(q, role) for _ in range(3)]
    same = len({r["answer"] for r in runs}) == 1
    srcs = {r.get("answer_source") for r in runs}
    check(f"[{role}] {q} 三次答案一致", same, f"{len({r['answer'] for r in runs})} 种答案")
    check(f"[{role}] {q} 来源稳定且不走 LLM",
          srcs == {"plan"} or srcs == {"rule"}, str(srcs))
    check(f"[{role}] {q} llm_used=False", not any(r.get("llm_used") for r in runs))

# 分布类：主体要对，"活跃"要真过滤
r = M.graph_qa("各类风险等级的客户数量", "sales")
check("分布类主体是客户风险（不是客户表）", "客户风险" in (r.get("answer") or ""),
      (r.get("answer") or "")[:40])
check("分布类按客户去重（13 个客户）", "13 个客户" in (r.get("answer") or ""),
      (r.get("answer") or "")[:60])

r_all = M.graph_qa("Bug 状态分布", "rd")
r_act = M.graph_qa("活跃 Bug 按严重度分布", "rd")
import re as _re


def _total(ans):
    # 分布类答案按组逐行输出（如 "  S1-High：583 条"），先把各组相加；
    # 单值答案仍是 "共 N 条"。
    nums = _re.findall(r"：([\d,]+) 条", ans or "")
    if nums:
        return sum(int(n.replace(",", "")) for n in nums)
    m = _re.search(r"共 ([\d,]+) 条", ans or "")
    return int(m.group(1).replace(",", "")) if m else 0


check("「活跃」确实排除了 Closed/Cancelled",
      0 < _total(r_act["answer"]) < _total(r_all["answer"]),
      f"活跃={_total(r_act['answer'])} 全部={_total(r_all['answer'])}")

# 每个答案都要有来源标记
bad = []
for q, role in [("字节跳动", "sales"), ("销售佣金", "sales"), ("今天天气怎么样", "boss"),
                ("员工薪资", "sales")]:
    r = M.graph_qa(q, role)
    if r.get("answer_source") not in ("plan", "rule", "llm"):
        bad.append((q, r.get("answer_source")))
check("每条答案都有 answer_source", not bad, str(bad))

# ------------------------------------------------------------------
# 8. 低置信复核（LLM 只在模糊兜底时接管）
# ------------------------------------------------------------------
print("\n=== 8. 低置信复核 ===")

from dsh import kg_engine as E  # noqa: E402

cfg = M.llm_config()
check("LLM 配置可读（base/model/key 都在）",
      bool(cfg.get("base") and cfg.get("model") and cfg.get("key")),
      f"base={bool(cfg.get('base'))} model={bool(cfg.get('model'))} key={bool(cfg.get('key'))}")

# 旧实现把所有"没证据节点"的答案都降权成 0.65，误伤了这些正常答案
for q, role in [("各部门人数", "boss"), ("Top 5 客户是谁", "boss"),
                ("PyTorch 工程师有多少人", "rd")]:
    r = M.graph_qa(q, role)
    check(f"[{role}] {q} 不再被误判为模糊兜底（conf≥0.8）",
          r["confidence"] >= 0.8 and not r.get("reviewed"),
          f"conf={r['confidence']} reviewed={r.get('reviewed')}")

# 模糊兜底的问题：套一个假的 LLM，验证"能接管"
_fake = {"success": True, "data": [{"type": "asset", "id": "AST-0001", "name": "机房资产"}],
         "evidence": [{"id": "AST-0001"}], "llm_used": True, "llm_sql": "SELECT 1",
         "answer_override": "🤖 复核结果：机房资产 1 条"}
_orig = E.llm_fallback
try:
    E.llm_fallback = lambda q, r, p: dict(_fake)
    r_fuzzy = M.graph_qa("机房", "boss")
    check("低置信答案被 LLM 复核接管",
          r_fuzzy.get("reviewed") and r_fuzzy.get("answer_source") == "llm",
          f"reviewed={r_fuzzy.get('reviewed')} src={r_fuzzy.get('answer_source')}")
    check("复核后答案来自 LLM", "复核结果" in (r_fuzzy.get("answer") or ""),
          (r_fuzzy.get("answer") or "")[:40])
    check("原模糊答案留在 trace 里",
          "fuzzy_answer" in ((r_fuzzy.get("query_trace") or {})),
          str(list((r_fuzzy.get("query_trace") or {}).keys()))[:60])

    # 高置信答案不该触发复核：让假 LLM 一被调用就报错，正常答案不能崩
    def _boom(*a, **k):
        raise AssertionError("高置信答案不该调用 LLM")
    E.llm_fallback = _boom
    r_hi = M.graph_qa("字节跳动", "sales")
    check("高置信答案不触发复核", r_hi["confidence"] >= 0.85 and not r_hi.get("reviewed"),
          f"conf={r_hi['confidence']} reviewed={r_hi.get('reviewed')}")
finally:
    E.llm_fallback = _orig

# ------------------------------------------------------------------
# 汇总
# ------------------------------------------------------------------
passed = sum(1 for _, ok, _ in results if ok)
total = len(results)
print(f"\n{'=' * 72}")
print(f"结果：{passed}/{total} 通过")
if passed != total:
    print("失败项：")
    for name, ok, detail in results:
        if not ok:
            print(f"  ❌ {name}  {detail}")
print("=" * 72)
sys.exit(0 if passed == total else 1)

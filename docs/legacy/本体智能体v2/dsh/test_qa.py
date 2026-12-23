"""
test_qa.py — 问答引擎回归测试 v2（48 条）

与 v1 的区别：
  1. v1 只断言"意图字符串对不对"，所以「客户风险最高的有哪些」返回了客户营收榜
     也能算通过。v2 增加 [must] / [must_not] 两个内容断言，答案错了就会被抓住。
  2. 修掉 3 条本来就写错的用例：
       · "今年签了多少合同"：count 语义就是 aggregate，v1 期望 lookup 是错的
       · "张三薪资"：库里根本没有"张三"（190 名员工叫田超/董莉/易亮…），
         改成真实员工 + 真实姓名
       · admin 问合同：admin 的 role 配置里没有 contract，属于越权，
         v1 用别的类型的数据蒙混通过了，v2 改成断言"明确拒绝"
  3. 新增越权矩阵与"查不到就明说"的严格模式用例。

跑法：
  cd d:\\企业本体智能体\\ai企业
  .\\.venv\\Scripts\\python.exe dsh\\test_qa.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("KG_DB", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "db", "ai_company_v2.db"))

from dsh.main import graph_qa

PASS = "✅"
FAIL = "❌"


def C(role, q, intent=None, must=(), must_not=(), denied=False,
      not_found=False, conf_min=0.01, desc="", history=None):
    return {"role": role, "q": q, "intent": intent, "must": list(must),
            "must_not": list(must_not), "denied": denied, "not_found": not_found,
            "conf_min": conf_min, "desc": desc or q, "history": history or []}


_BYTEDANCE_TURN = [
    {"role": "user", "content": "字节跳动"},
    {"role": "assistant", "content": "📋 字节跳动（CUST-001）", "entities": [
        {"type": "customer", "name": "字节跳动", "kind": "named"}]},
]


CASES = [
    # ================= 老板 =================
    C("boss", "Q3利润多少", "aggregate_finance", must=["元"]),
    C("boss", "今年第三季度赚了多少钱", "aggregate_finance"),
    C("boss", "7-9月的盈利情况", "aggregate_finance"),
    C("boss", "Q3各产品线营收", "aggregate_finance"),
    C("boss", "Top 5 客户是谁", "ranking", must=["1."]),
    C("boss", "哪个客户贡献最多营收", "ranking", must=["1."]),
    C("boss", "今年总营收", "aggregate_finance"),
    C("boss", "Q3季度利润", "aggregate_finance", must=["5.56"]),
    C("boss", "三季度赚了多少", "aggregate_finance", must=["5.56"], desc="'赚了多少'必须是利润不是营收"),
    C("boss", "Q3毛利率", "aggregate_finance", must=["%"], desc="毛利率要按百分比呈现"),
    C("boss", "各部门人数", "aggregate_count_emp", must=["研发"]),
    C("boss", "研发投入多少钱", "aggregate_finance"),
    C("boss", "今年签了多少合同", "aggregate", must=["168"]),  # v1 误期望 lookup
    C("boss", "GPU 资源池有哪些", "list"),

    # ================= 研发 =================
    C("rd", "DeepMind Pro", "lookup", must=["DeepMind Pro"]),
    C("rd", "DeepMind Pro 生产版本", "lookup", must=["DeepMind"]),
    C("rd", "活跃 Bug 按严重度分布", "aggregate_count_bug", must=["S1"]),
    C("rd", "Bug 状态分布", "aggregate_count_bug"),
    C("rd", "我们有多少实验", "aggregate"),
    C("rd", "GPU 使用成本最高的实验", "ranking", must=["1."]),
    C("rd", "大模型 v2.0 用了什么数据集", "lookup", must=["数据集"]),
    C("rd", "PyTorch 工程师有多少人", "aggregate_count_emp"),
    C("rd", "最近的 Incident", "list", must=["INC-"]),
    C("rd", "活跃 Bug 有多少个", "aggregate_count_bug"),

    # ================= 销售 =================
    C("sales", "字节跳动", "lookup", must=["字节跳动"]),
    C("sales", "字节跳动的合同", "lookup", must=["字节跳动"]),
    C("sales", "字节跳动买了什么产品", "lookup", must=["字节跳动"]),
    C("sales", "Top10 客户营收排名", "ranking", must=["1."]),
    C("sales", "今年签了多少合同", "aggregate", must=["168"]),  # v1 误期望 lookup
    C("sales", "合同什么时候到期", "lookup", must=["到期"]),
    C("sales", "Q3 新签合同总金额", "aggregate_finance"),
    C("sales", "销售漏斗各阶段数量", "list", must=["漏斗"]),
    C("sales", "销售佣金", "list", must=["COMM-"]),
    C("sales", "客户风险最高的有哪些", "list",
      must=["紧急"], must_not=["营收"], desc="必须是风险榜，不能是营收榜"),
    C("sales", "各类风险等级的客户数量", "list",
      must=["客户风险", "个客户"], desc="分布类要按客户去重，且主体是客户风险不是客户"),

    # ================= 行政 =================
    C("admin", "各部门人数", "aggregate_count_emp"),
    C("admin", "研发部有多少人", "aggregate_count_emp"),
    C("admin", "田超薪资", "lookup", must=["田超"]),      # v1 用了库里不存在的"张三"
    C("admin", "2026 年资产盘点", "list", must=["条"]),
    C("admin", "采购申请", "list"),
    C("admin", "培训记录", "list"),
    C("admin", "考勤统计", "aggregate", must=["条"]),

    # ================= 严格模式 / 越权 =================
    C("admin", "张三薪资", None, must=["没有名为"], not_found=True,
      conf_min=0.0, desc="库里没有张三 → 必须明说查不到，不能兜底列别人薪资"),
    C("admin", "合同到期提醒", None, must=["无权"], denied=True,
      conf_min=0.0, desc="admin 角色不含 contract → 必须拒绝"),
    C("admin", "哪些合同要到期了", None, must=["无权"], denied=True, conf_min=0.0),
    C("admin", "GPU 资源池有哪些", None, must=["无权"], denied=True, conf_min=0.0,
      desc="admin 角色不含 gpu_pool → 必须拒绝"),
    C("sales", "员工薪资", None, must=["无权"], denied=True, conf_min=0.0,
      desc="sales 角色不含 salary_record → 必须拒绝"),
    C("sales", "GPU 资源池", None, must=["无权"], denied=True, conf_min=0.0,
      desc="sales 角色不含 gpu_pool → 必须拒绝"),
    C("rd", "销售佣金", None, must=["无权"], denied=True, conf_min=0.0,
      desc="rd 角色不含 commission → 必须拒绝"),

    # ================= 空问题 / 乱问（不许崩、不许编） =================
    C("boss", "今天天气怎么样", None, must=[], not_found=True, conf_min=0.0),
    C("rd", "asdfghjkl", None, must=[], not_found=True, conf_min=0.0),
    # 会撞到"list 意图 + 无实体 + 无可见类型"的路径（曾 UnboundLocalError 崩溃）
    C("boss", "帮我看看情况", None, must=[], not_found=True, conf_min=0.0),
    C("boss", "谁最能打", None, must=[], not_found=True, conf_min=0.0),

    # ================= 多轮对话（P1） =================
    C("sales", "它的合同呢", None, must=["字节跳动"], history=_BYTEDANCE_TURN,
      desc="代词'它'→ 上一轮的 字节跳动"),
    C("sales", "它的联系方式", None, must=["字节跳动"], history=_BYTEDANCE_TURN,
      desc="代词消解后仍应落到同一客户"),
    C("sales", "这家客户的风险", None, must=[], history=_BYTEDANCE_TURN,
      desc="'这家客户'→ 上一轮实体，不许崩"),
    C("sales", "它今年有多少营收", "aggregate_finance", must=["订单营收"],
      history=_BYTEDANCE_TURN, desc="代词消解 + 客户级营收（sales 看不到公司总营收）"),
    C("sales", "字节跳动今年营收", "aggregate_finance", must=["订单营收"]),

    # ============ 复杂问法补测（此前答非所问，现为确定性策略） ============
    C("sales", "字节跳动执行中的合同金额是多少？", None,
      must=["执行中", "5 条", "8,570.69 万元"],
      desc="具名实体 + 状态筛选 + 金额合计"),
    C("sales", "哪些客户合同总额高于订单总额？", None,
      must=["合同总额高于订单总额", "国家电网", "3.19 亿元"],
      desc="客户维度两路金额比较（不许答成全局合同 vs 订单）"),
    C("admin", "平均薪资最高的部门是哪个？", None,
      must=["采购部", "29,310 元/月"],
      desc="salary_record→employee→department 均值排名"),
    C("boss", "哪些故障造成了超过 120 分钟的停机？", None,
      must=["233 起", "92,981 分钟"],
      desc="阈值清单：downtime_min > 120"),
    C("rd", "活跃 Bug 数量最多的项目是哪个？", None,
      must=["活跃口径", "39 个 Bug"],
      desc="必须按活跃状态过滤后排名"),
    C("boss", "今年第一季度比去年第一季度营收少了多少？", None,
      must=["2026 Q1：8.56 亿元", "2025 Q1：11.16 亿元", "少 2.60 亿元"],
      desc="季度同比差额，结论方向必须跟提问一致"),
    C("boss", "每个项目平均有多少个里程碑？", None,
      must=["4.46", "535", "120"],
      desc="平均值：里程碑数 ÷ 项目数"),
    C("admin", "资产原值合计最高的部门是哪个？", None,
      must=["IT 运维部", "1,338.07 万元"],
      desc="分组度量 Top（资产原值按部门合计）"),
    C("rd", "在用的 GPU 资源池里，平均利用率最低的是哪个？", None,
      must=["没有状态为「在用」"], must_not=["None", "0 元"],
      desc="库里没有该状态时必须明说，不能返回 None—0 元"),
    C("rd", "运行中的 GPU 资源池里，平均利用率最低的是哪个？", None,
      must=["运行中", "GPU-0007", "42.9%"],
      desc="状态存在时按利用率升序"),
    C("admin", "那资产原值合计还有哪些部门", None,
      must=["按「部门」合计", "IT 运维部"],
      desc="省略式分组问法：'还有哪些<维度>' = group_by 该维度，不能答全局合计"),
    C("sales", "合同金额还有哪些状态", None,
      must=["按「状态」合计", "执行中", "已完成"],
      desc="'还有哪些状态' 同样按状态分组"),
]


def check(c: dict, r: dict) -> list[str]:
    errs = []
    intent = r.get("parsed_intent", "")
    conf = float(r.get("confidence") or 0)
    ans = r.get("answer") or ""

    if c["intent"] and intent != c["intent"]:
        errs.append(f"意图 {intent} ≠ 期望 {c['intent']}")
    if conf < c["conf_min"]:
        errs.append(f"confidence {conf:.2f} < {c['conf_min']}")
    if c["denied"] and not r.get("denied"):
        errs.append("未标记越权拒绝")
    for s in c["must"]:
        if s not in ans:
            errs.append(f"答案缺「{s}」")
    for s in c["must_not"]:
        if s in ans:
            errs.append(f"答案不该含「{s}」")
    if c["not_found"]:
        if conf > 0:
            errs.append(f"应为查不到(conf=0)，实际 {conf:.2f}")
        if "没有找到" not in ans and "没有名为" not in ans:
            errs.append("查不到时答案应说明")
    return errs


def run_all(verbose: bool = True) -> bool:
    passed, failed = 0, []
    for c in CASES:
        r = graph_qa(c["q"], c["role"], c["history"])
        errs = check(c, r)
        ok = not errs
        passed += ok
        if not ok:
            failed.append((c, r, errs))
        if verbose:
            print(f"  {PASS if ok else FAIL} [{c['role']:6s}] {c['q'][:26]:<26s} "
                  f"意图={r.get('parsed_intent', ''):<20s} conf={float(r.get('confidence') or 0):.2f}"
                  + ("" if ok else "   ← " + "；".join(errs)))

    total = len(CASES)
    print(f"\n{'=' * 72}")
    print(f"结果：{passed}/{total} 通过")
    if failed:
        print("\n失败详情：")
        for c, r, errs in failed:
            print(f"  ❌ [{c['role']}] {c['q']}")
            if c["desc"] != c["q"]:
                print(f"     用例意图：{c['desc']}")
            print(f"     {'；'.join(errs)}")
            print(f"     答案：{(r.get('answer') or '')[:200].replace(chr(10), ' / ')}")
    print("=" * 72)
    return passed == total


if __name__ == "__main__":
    sys.exit(0 if run_all() else 1)

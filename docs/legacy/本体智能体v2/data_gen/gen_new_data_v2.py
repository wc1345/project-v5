# -*- coding: utf-8 -*-
"""gen_new_data_v2.py — 新数据生成器（批次 A：manifest + S0 主数据 15 张 + L1 大模型 API 平台 9 张）

设计要点（对应 docs/新数据生成方案.md）：
  · 旧库名册沿用：客户 35 家（真实知名企业）从 raw/canonical 读取，新数据补 25 家虚构行业企业至 60 家
  · 自顶向下：月营收目标曲线（2025-01≈480万 → 2026-11≈2150万）→ 按业务线占比 → API 线拆到客户/日
  · 自底向上：日用量按租户×模型生成，月末按目标缩放（差异作为折扣/其他收入记录，偏差 <0.5%）
  · seed 派生：master seed = 20261214，每表 hash 派生，重跑单表不影响他表
  · 输出统一 UTF-8 BOM CSV；时间右端点 2026-12-13（12 月在途：日用量有、月账单只出到 11 月）
"""
from __future__ import annotations

import csv
import hashlib
import json
import sys
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path
from random import Random

ROOT = Path(__file__).resolve().parents[1]
LEGACY = ROOT / "data" / "raw" / "canonical" / "object_instance.csv"
OUT = ROOT / "新数据"          # 独立于旧 data 目录：本体智能体v2\新数据\
MASTER_SEED = "20261214"
END_DAY = date(2026, 12, 13)          # 数据右端点：12 月只生成在途日用量
BILL_END = (2026, 11)                  # 月账单只出到 11 月

START = date(2025, 1, 1)
ALL_DAYS = [START + timedelta(days=i) for i in range((END_DAY - START).days + 1)]
MONTHS = [(2025, m) for m in range(1, 13)] + [(2026, m) for m in range(1, 13)]

# 单表重跑 / 断点续跑（评审 #15）：--table 只重写指定表，--resume 跳过已存在的表
_ONLY: set[str] | None = None
_RESUME = False
_HASH: dict[str, str] = {}
_FILE: dict[str, str] = {}          # 英文表名 → 中文相对路径（落盘文件名中文化）

from names_cn import cn as cn_name


def rng_for(name: str) -> Random:
    h = hashlib.sha256(f"{MASTER_SEED}:{name}".encode()).hexdigest()
    return Random(int(h[:16], 16))


def ds(d: date) -> str:
    return d.isoformat()


def next_workday(d: date) -> date:
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d


def rdate(rng: Random, y: int, m: int, d: int, off: int) -> date:
    """start_date + rng 偏移天数（替代不存在的 Random.date）"""
    return date(y, m, d) + timedelta(days=rng.randint(0, off))


def month_days(y: int, m: int) -> list[date]:
    return [d for d in ALL_DAYS if d.year == y and d.month == m]


def write_csv(subdir: str, name: str, header: list[str], rows: list[dict]) -> int:
    p = OUT / subdir / f"{cn_name(name)}.csv"
    _FILE[name] = f"{subdir}/{cn_name(name)}.csv"
    if (_ONLY is not None and name not in _ONLY) or (_RESUME and p.exists()):
        # 单表重跑/断点续跑：不重写，直接回读已有行数
        if not p.exists():
            return 0
        with open(p, encoding="utf-8-sig", newline="") as f:
            n = sum(1 for _ in csv.reader(f)) - 1
        _HASH[name] = hashlib.sha256(p.read_bytes()).hexdigest()[:16]
        return max(0, n)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=header, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    _HASH[name] = hashlib.sha256(p.read_bytes()).hexdigest()[:16]
    return len(rows)


# ---------------------------------------------------------------- 旧库名册
def load_legacy() -> dict:
    """从 raw/canonical 只读提取：客户名册+属性、员工名、产品线、产品名。"""
    cust: dict[str, dict] = {}
    emps: list[str] = []
    plines: list[str] = []
    prods: list[str] = []
    with open(LEGACY, encoding="utf-8") as f:
        for row in csv.DictReader(f):
            t = row["object_type"]
            try:
                props = json.loads(row["properties"])
            except Exception:
                props = {}
            if t == "customer":
                nm = props.get("name") or row["name"]
                if nm and nm not in cust:
                    cust[nm] = props
            elif t == "employee":
                nm = props.get("name") or row["name"]
                if nm and nm not in emps:
                    emps.append(nm)
            elif t == "product_line" and row["name"] not in plines:
                plines.append(row["name"])
            elif t == "product" and row["name"] not in prods:
                prods.append(row["name"])
    return {"customers": cust, "employees": emps, "plines": plines, "prods": prods}


LEG = load_legacy()

# ---------------------------------------------------------------- 收入曲线（自顶向下）
LINE_SHARE = {"大模型API": 0.15, "GPU算力": 0.32, "解决方案": 0.38, "Agent平台": 0.10, "其他": 0.05}


def rev_target(y: int, m: int) -> float:
    idx = (y - 2025) * 12 + (m - 1)
    base = 4_800_000 * (1.068 ** idx)
    r = rng_for(f"rev:{y}-{m}")
    base *= 1 + r.uniform(-0.03, 0.03)
    if m in (10, 11, 12) and y == 2026:
        base *= 1.06                     # Q4 年底采购小高峰
    return base


def api_target(y: int, m: int) -> float:
    return rev_target(y, m) * LINE_SHARE["大模型API"]


# ---------------------------------------------------------------- S0 主数据
LOST_DATES = {"永辉超市": "2025-09-30", "好望角物流": "2026-10-31"}   # 流失客户及停用日（剧情）


def err_rate(model: str, m: int) -> float:
    """模型 × 月的错误率基准（与 模型月性能.error_rate 同源，11 月流量高峰上浮 1.9 倍）"""
    k = sum(ord(ch) for ch in model) % 4
    return round((0.0020 + 0.0005 * k) * (1.9 if m == 11 else 1.0), 4)


def gen_customers():
    rng = rng_for("S0:customer")
    rows = []
    legacy_names = list(LEG["customers"].keys())
    new_defs = [
        ("泰和证券", "金融", "大型企业", "上海"), ("中州银行", "金融", "大型企业", "郑州"),
        ("安泰财险", "金融", "中型企业", "北京"), ("恒立期货", "金融", "中型企业", "杭州"),
        ("麓山银行", "金融", "中型企业", "长沙"), ("晋北能源集团", "能源", "大型企业", "大同"),
        ("粤海电力设计院", "能源", "中型企业", "广州"), ("同泰医疗集团", "医疗", "大型企业", "广州"),
        ("芙蕖康养集团", "医疗", "中型企业", "长沙"), ("江州市大数据局", "政务", "大型企业", "江州"),
        ("临江新区政务服务中心", "政务", "中型企业", "江州"), ("伟立机器人", "制造", "中型企业", "苏州"),
        ("汉德重工", "制造", "大型企业", "徐州"), ("青云航空制造", "制造", "大型企业", "西安"),
        ("东海精密制造", "制造", "中型企业", "宁波"), ("好望角物流", "物流", "中型企业", "青岛"),
        ("东津港务集团", "物流", "大型企业", "宁波"), ("惠买电商", "电商", "中型企业", "义乌"),
        ("拾光视频", "互联网", "中型企业", "成都"), ("蓝鲸出海科技", "互联网", "中型企业", "深圳"),
        ("云梯教育科技", "教育", "中型企业", "武汉"), ("麦穗农业科技", "农业", "小型企业", "寿光"),
        ("环宇质检集团", "专业服务", "中型企业", "上海"), ("白鹭智驾", "汽车", "中型企业", "苏州"),
        ("枫桥律师事务所", "专业服务", "小型企业", "杭州"),
    ]
    lost = LOST_DATES                                # 流失 2 家（好望角有挽留剧情）
    alias = {"蓝鲸出海科技": "鲸渡科技", "白鹭智驾": "白鹭自动驾驶"}
    ka = ["字节跳动", "美团", "中国移动", "度小满", "国家电网"]
    for i, nm in enumerate(legacy_names + [x[0] for x in new_defs], 1):
        cid = f"CUS-{i:04d}"
        if nm in legacy_names:
            p = LEG["customers"][nm]
            scale_norm = {"上市公司": "大型企业", "大型集团": "大型企业", "小企业/初创": "小型企业",
                          "中小型企业": "中型企业", "小微企业": "小型企业"}
            industry, scale, region = p.get("industry", "其他"), scale_norm.get(p.get("scale", "中型企业"), p.get("scale", "中型企业")), p.get("region", "华东")
            first = p.get("first_contact", "2023-06-01")
        else:
            industry, scale, region = dict((x[0], (x[1], x[2], x[3])) for x in new_defs)[nm]
            first = ds(next_workday(rdate(rng_for(f"cust:first:{nm}"), 2025, 1, 1,
                                         rng_for(f"cust:first2:{nm}").randint(0, 500))))
        status = "流失" if nm in lost else ("在营" if nm not in alias else "在营")
        coop = "流失" if nm in lost else "在营"
        rows.append({
            "customer_id": cid, "display": f"{nm}（{cid}）", "name": nm,
            "industry": industry, "scale": scale, "region": region,
            "cooperation_status": coop, "status": status,
            "alias": alias.get(nm, ""), "first_contract_date": first,
            "tier": "标杆KA" if nm in ka else ("流失客户" if nm in lost else ""),
        })
    return rows, legacy_names + [x[0] for x in new_defs]


CUSTOMERS, CUST_NAMES = gen_customers()
CUST_BY_NAME = {r["name"]: r for r in CUSTOMERS}
KA5 = ["字节跳动", "美团", "中国移动", "度小满", "国家电网"]
GROWTH = ["泰和证券", "中州银行", "安泰财险", "晋北能源集团", "同泰医疗集团", "江州市大数据局",
          "伟立机器人", "汉德重工", "东津港务集团", "拾光视频", "白鹭智驾", "快手", "哔哩哔哩",
          "拼多多", "携程", "蚂蚁集团", "京东", "阅文集团"]
TAIL = [c for c in CUST_NAMES if c not in KA5 + GROWTH + ["永辉超市", "好望角物流"]]
LEADS = ["康和医联体", "快麦电商", "江州轨道交通集团", "麓湖文旅集团", "青枫律师事务所",
         "三晋焦煤集团", "海鲸直播", "极目无人机科技", "沅江水务集团", "河图数科",
         "松鹤药业", "天目山茶业"]

SALES_POOL = []  # 销售对接人，员工生成后回填


def gen_employees():
    rng = rng_for("S0:employee")
    names_pool = [n for n in LEG["employees"]]           # 190 个旧库名（天然含 3 对同名）
    rng.shuffle(names_pool)
    need = 150
    names = names_pool[:need]
    depts = [("总经办", 3, 2021), ("产品部", 6, 2021), ("平台研发部", 38, 2021), ("算法研究部", 34, 2021),
             ("售前方案部", 8, 2022), ("销售部", 18, 2021), ("市场部", 5, 2023), ("客户成功部", 7, 2024),
             ("人事行政部", 8, 2021), ("财务部", 5, 2021), ("交付一部", 12, 2025), ("交付二部", 6, 2026)]
    rows, k = [], 0
    pos_map = {"总经办": ["CEO", "总裁助理", "董事会秘书"], "产品部": ["产品总监", "产品经理", "产品运营"],
               "平台研发部": ["研发总监", "高级工程师", "工程师", "SRE"], "算法研究部": ["首席科学家", "算法专家", "算法工程师"],
               "售前方案部": ["售前总监", "售前顾问"], "销售部": ["销售VP", "大客户经理", "销售经理", "销售"],
               "市场部": ["市场经理", "市场专员"], "客户成功部": ["客户成功经理", "客户成功专员"],
               "人事行政部": ["HRBP", "行政专员"], "财务部": ["财务经理", "会计"],
               "交付一部": ["交付总监", "项目经理", "实施工程师"], "交付二部": ["交付经理", "实施工程师"]}
    emp_rows = []
    dept_head = {}
    for dname, size, founded in depts:
        for j in range(size):
            eid = f"EMP-{k+1:04d}"
            nm = names[k]
            year = founded if j == 0 else min(2026, founded + int((k * 7) % max(1, 2026 - founded + 1)))
            if j == 0:
                year = min(founded, 2024)
            hire = min(next_workday(date(year, rng.randint(1, 12) if year > 2021 else rng.randint(2, 10), rng.randint(1, 28))), END_DAY)
            pos = pos_map[dname][min(j, len(pos_map[dname]) - 1)]
            if j == 0 and dname != "总经办":
                pos = pos_map[dname][0]
                dept_head[dname] = nm
            emp_rows.append({
                "employee_id": eid, "display": f"{nm}（{eid}）", "name": nm,
                "email": f"{eid.lower()}@zhiyun-ai.cn",
                "phone": f"199{rng.randint(0, 9999):04d}{rng.randint(0, 9999):04d}",
                "department": dname, "position": pos,
                "level": f"M{max(1, min(9, {'CEO': 9}.get(pos, rng.randint(2, 7) if '总监' in pos or '专家' in pos or 'VP' in pos else rng.randint(1, 5))))}",
                "hire_date": ds(hire), "status": "在职", "leave_date": "",
                "permission_level": "internal",
            })
            k += 1
    # 离职剧情（2026-05 核心工程师交接）：1 名算法专家 + 1 名交付项目经理
    for pos_want in ("算法专家", "项目经理"):
        cand = [r for r in emp_rows if r["position"] == pos_want and r["status"] == "在职"]
        if cand:
            c = cand[0]
            c["status"], c["leave_date"] = "离职", "2026-05-31"
    global SALES_POOL
    SALES_POOL = [r["name"] for r in emp_rows if r["department"] == "销售部"] + \
                 [r["name"] for r in emp_rows if r["department"] == "售前方案部"]
    return emp_rows


EMPLOYEES = gen_employees()
EMP_BY_NAME = {r["name"]: r for r in EMPLOYEES}


def gen_org():
    head_map, headcount = {}, defaultdict(int)
    for e in EMPLOYEES:
        headcount[e["department"]] += 1
        head_map.setdefault(e["department"], e["name"])
    dep_def = [("DEP-001", "总经办", "2021-03-01"), ("DEP-002", "产品部", "2021-04-01"),
               ("DEP-003", "平台研发部", "2021-04-01"), ("DEP-004", "算法研究部", "2021-05-01"),
               ("DEP-005", "售前方案部", "2022-06-01"), ("DEP-006", "销售部", "2021-06-01"),
               ("DEP-007", "市场部", "2023-02-01"), ("DEP-008", "客户成功部", "2024-03-01"),
               ("DEP-009", "人事行政部", "2021-05-01"), ("DEP-010", "财务部", "2021-04-01"),
               ("DEP-011", "交付一部", "2025-01-06"), ("DEP-012", "交付二部", "2026-02-02")]
    dep_rows = [{"department_id": i, "display": f"{n}（{i}）", "name": n,
                 "head": head_map.get(n, ""), "founded": f, "headcount": headcount.get(n, 0)}
                for i, n, f in dep_def]
    teams = [("平台一组", "平台研发部"), ("平台二组", "平台研发部"), ("推理优化组", "平台研发部"), ("网关组", "平台研发部"),
             ("预训练组", "算法研究部"), ("后训练组", "算法研究部"), ("多模态组", "算法研究部"), ("评测组", "算法研究部"),
             ("交付一组", "交付一部"), ("交付二组", "交付一部"), ("交付运维组", "交付一部"), ("交付三组", "交付二部"),
             ("交付四组", "交付二部"), ("产品组", "产品部"), ("设计组", "产品部"), ("华东销售组", "销售部"),
             ("华北销售组", "销售部"), ("金融行业组", "销售部"), ("成功一组", "客户成功部"), ("成功二组", "客户成功部"),
             ("方案组", "售前方案部"), ("数据蒸馏组", "算法研究部")]
    team_rows = [{"team_id": f"TEAM-{i+1:02d}", "display": f"{n}（TEAM-{i+1:02d}）", "name": n, "department": d}
                 for i, (n, d) in enumerate(teams)]
    return dep_rows, team_rows


def gen_products():
    line_map = {
        "大模型 API 平台": ["DeepMind-Lite API", "Vision-Multimodal API"],
        "行业智能客服 SaaS": ["GeneralCustomer", "MediBot", "RetailBot", "EduBot"],
        "AI Agent 开发平台": ["AgentBuilder-LowCode", "AgentOps", "AgentMarket"],
        "数据标注平台": ["LabelText", "LabelImage", "LabelAgent"],
        "计算机视觉解决方案": ["WarehouseVision", "FaceAuth", "TrafficAnalyze"],
        "NLP 行业解决方案": ["ContractReview", "ComplianceCheck", "SentimentAnalyze"],
        "AI 基础设施服务": ["GPUCloud", "MLOps-One", "InferenceOpt"],
        "智能推荐系统": ["RecSys-Content", "RecSys-Finance", "RecSys-Ecom", "RecSys-Edu"],
    }
    seen, rows, i = set(), [], 0
    for pl in LEG["plines"]:
        i += 1
        rows.append({"product_line_id": f"PL-{i:02d}", "display": f"{pl}（PL-{i:02d}）", "name": pl})
    i = 0
    for prod in LEG["prods"]:
        if prod in seen:
            continue
        seen.add(prod)
        i += 1
        bl = next((pl for pl, ps in line_map.items() if prod in ps), LEG["plines"][0])
        rows.append({"product_id": f"PRD-{i:03d}", "display": f"{prod}（PRD-{i:03d}）", "name": prod,
                     "product_line": bl, "business_line": bl})
    return rows[:34]


def _owner(rng) -> str:
    return SALES_POOL[rng.randrange(len(SALES_POOL))] if SALES_POOL else ""


# 服务目录（9 项）
SV_API = "DeepMind 系列 API 服务"
SV_VIS = "Vision 多模态 API 服务"
SV_GPU = "GPU 算力租用"
SV_TRAIN = "大模型训练托管"
SV_AGENT = "AgentBuilder 平台订阅"
SV_OPS = "AgentOps 智能运维（增值）"
SV_NLP = "合同审查解决方案"
SV_CV = "视觉行业解决方案"
SV_FIN = "模型微调与私有化部署"
SERVICES = [SV_API, SV_VIS, SV_GPU, SV_TRAIN, SV_AGENT, SV_OPS, SV_NLP, SV_CV, SV_FIN]
SV_LINE = {SV_API: "大模型API", SV_VIS: "大模型API", SV_GPU: "GPU算力", SV_TRAIN: "GPU算力",
           SV_AGENT: "Agent平台", SV_OPS: "Agent平台", SV_NLP: "解决方案", SV_CV: "解决方案", SV_FIN: "解决方案"}

IND_SERVICES = {
    "金融": [SV_NLP, SV_API, SV_VIS], "能源": [SV_GPU, SV_CV], "医疗": [SV_VIS, SV_CV],
    "政务": [SV_NLP, SV_CV], "制造": [SV_CV, SV_GPU], "物流": [SV_CV, SV_API],
    "电商": [SV_API, SV_AGENT], "互联网": [SV_API, SV_AGENT], "教育": [SV_API],
    "汽车": [SV_VIS], "农业": [SV_CV], "专业服务": [SV_NLP],
}
# 重点 API 用量客户：必须有 API/多模态类服务（供 L1 租户与日用量分布使用）
HEAVY_CUSTS = {"美团", "快手", "哔哩哔哩", "拼多多", "阅文集团", "爱奇艺", "网易云音乐",
               "白鹭智驾", "拾光视频", "中州银行", "携程", "泰和证券"}
# 收入曲线自 2025-01 起跑 → 大客户必须在 2025 上半年前接入（固定接入日期，避免缩放被钳）
EARLY_ACCESS = {"字节跳动": "2025-01-06", "美团": "2025-01-08", "快手": "2025-01-13",
                "哔哩哔哩": "2025-01-15", "拼多多": "2025-01-20", "中国移动": "2025-02-05",
                "度小满": "2025-02-12", "京东": "2025-02-18", "蚂蚁集团": "2025-02-24",
                "阅文集团": "2025-03-03", "爱奇艺": "2025-03-10", "网易云音乐": "2025-03-17",
                "携程": "2025-03-24", "泰和证券": "2025-04-01", "中州银行": "2025-04-08",
                "白鹭智驾": "2025-04-14", "恒立期货": "2025-04-22", "拾光视频": "2025-05-06"}


def gen_service_rel():
    rng = rng_for("S0:service_rel")
    rows = []
    ka_map = {
        "字节跳动": [SV_API, SV_AGENT, SV_OPS, SV_NLP, SV_TRAIN],
        "美团": [SV_VIS, SV_AGENT, SV_TRAIN],
        "中国移动": [SV_GPU, SV_FIN, SV_API],
        "度小满": [SV_FIN, SV_NLP, SV_API],
        "国家电网": [SV_GPU, SV_CV],
    }
    lost_set = {"永辉超市": ("2025-09-30", "已到期"), "好望角物流": ("2026-10-31", "合作中")}
    for cust, svcs in ka_map.items():
        for s in svcs:
            rows.append({"customer_name": cust, "service_name": s, "business_line": SV_LINE[s],
                         "start": EARLY_ACCESS.get(cust, ds(next_workday(rdate(rng, 2025, 1, 1, 120)))),
                         "status": "合作中", "owner": _owner(rng)})
    for cust in CUST_NAMES:
        if cust in ka_map:
            continue
        ind = CUST_BY_NAME[cust]["industry"]
        cand = IND_SERVICES.get(ind, [SV_API])
        n = 1 if cust in TAIL else rng.randint(1, 2)
        chosen = rng.sample(cand, min(n, len(cand)))
        api_like = [s for s in cand if s in (SV_API, SV_VIS)]
        if cust in HEAVY_CUSTS and api_like and not any(s in api_like for s in chosen):
            chosen.append(api_like[0])
        for s in chosen:
            st, status = ("2025-03-01", "合作中")
            if cust in lost_set:
                st, status = lost_set[cust][0], lost_set[cust][1]
            if cust in EARLY_ACCESS:
                st = EARLY_ACCESS[cust]
            rows.append({"customer_name": cust, "service_name": s, "business_line": SV_LINE[s],
                         "start": ds(next_workday(rdate(rng, 2025, 2, 1, 600))),
                         "status": status, "owner": _owner(rng)})
    for lead in LEADS:
        for s in rng.sample([SV_API, SV_VIS, SV_NLP, SV_CV], rng.randint(1, 2)):
            rows.append({"customer_name": lead, "service_name": s, "business_line": SV_LINE[s],
                         "start": ds(next_workday(rdate(rng, 2026, 6, 1, 150))),
                         "status": "洽谈中", "owner": _owner(rng)})
    return rows


def gen_leads_followups():
    rng = rng_for("S0:lead")
    _st = rng_for("S0:lead_stage")
    _stages = ["初访", "初访", "初访", "初访", "方案", "方案", "方案", "报价", "报价", "赢单", "赢单", "输单"]
    _wins = ["拾光视频", "伟立机器人"]                      # 老客增购型线索（赢单后落到在册客户）
    lead_rows = [{"lead_id": f"LEAD-{i+1:02d}", "display": f"{n}（LEAD-{i+1:02d}）", "name": n,
                  "source": rng.choice(["展会", "转介绍", "官网询价", "市场活动"]),
                  "intent_level": rng.choice(["高", "高", "中", "中", "低"]),
                  "est_scale": rng.choice(["50-100 万", "100-300 万", "300-800 万"]),
                  "region": rng.choice(["华东", "华北", "华南", "华中"]), "owner": _owner(rng),
                  "stage": _stages[i],
                  "converted_customer_id": CUST_BY_NAME[_wins.pop(0)]["customer_id"] if _stages[i] == "赢单" else "",
                  "won_date": (ds(next_workday(date(2026, 9, 10) + timedelta(days=_st.randint(0, 50))))
                               if _stages[i] == "赢单" else ""),
                  "created": ds(next_workday(rdate(rng, 2026, 3, 1, 280)))}
                 for i, n in enumerate(LEADS)]
    fu = []
    i = 0
    for ld in lead_rows:
        for _ in range(rng.randint(2, 4)):
            i += 1
            fu.append({"followup_id": f"FUP-{i:04d}", "target_name": ld["name"], "date":
                       ds(next_workday(rdate(rng, 2026, 4, 1, 240))),
                       "type": rng.choice(["电话沟通", "上门拜访", "POC 演示", "商务谈判"]),
                       "summary": rng.choice(["确认需求范围与预算区间", "演示 API 调用与计费流程",
                                              "对比竞品报价，客户倾向我方", "POC 通过，进入商务流程",
                                              "客户内部评审延期两周", "等待采购流程审批"]),
                       "next_action": rng.choice(["一周内回访", "发送正式报价单", "安排技术对接", "推动合同流程"]),
                       "owner": ld["owner"]})
    for cust in KA5 + GROWTH[:8]:
        for m in range(2, 13):
            i += 1
            fu.append({"followup_id": f"FUP-{i:04d}", "target_name": cust,
                       "date": ds(next_workday(date(2026, m, rng.randint(3, 26)))),
                       "type": "客户回访", "summary": "季度回访：确认用量与续约意向，收集新需求",
                       "next_action": "更新客户健康度与商机台账", "owner": _owner(rng)})
    return lead_rows, fu


def gen_contracts_orders(sol_plan=None):
    rng = rng_for("S0:contract")
    contracts, orders = [], []
    ci = 0

    def add_contract(cust, ctype, amount, sign, status, pline):
        nonlocal ci
        ci += 1
        cid = f"HT-{ci:04d}"
        exp = sign + timedelta(days=365 if ctype != "交付" else 240)
        contracts.append({"contract_id": cid,
                          "display": f"{cust}·{ctype}合同·{sign.strftime('%Y-%m')}（{cid}）",
                          "customer_name": cust, "type": ctype, "product_line": pline,
                          "total_amount": amount, "sign_date": ds(sign), "start_date": ds(sign),
                          "expiry_date": ds(exp), "status": status, "owner": _owner(rng)})
        n = rng.randint(2, 4)
        cuts = sorted(rng.sample(range(1, max(2, amount)), n - 1))
        parts = [b - a for a, b in zip([0] + cuts, cuts + [amount])]
        for j, amt in enumerate(parts):
            od = f"ORD-{len(orders)+1:04d}"
            st = rng.choices(["已执行", "执行中", "已作废"], [0.55, 0.43, 0.02])[0] if status in ("生效", "执行中", "已到期") else "待执行"
            orders.append({"order_id": od, "display": f"{cust}·订单·{sign.strftime('%Y-%m')}（{od}）",
                           "contract_id": cid, "customer_name": cust, "amount": amt,
                           "order_date": ds(sign + timedelta(days=rng.randint(0, 20))),
                           "status": st if st != "已执行" else ("执行中" if status == "执行中" else st),
                           "product_line": pline})
        return cid

    ka_spec = {
        "字节跳动": [("框架", 2_000_000, date(2025, 1, 8), "执行中"), ("订阅", 680_000, date(2025, 1, 15), "已到期"),
                    ("交付", 3_800_000, date(2025, 6, 10), "执行中"), ("交付", 4_200_000, date(2026, 3, 12), "执行中"),
                    ("订阅", 1_250_000, date(2026, 1, 9), "执行中")],
        "美团": [("框架", 1_500_000, date(2025, 2, 14), "执行中"), ("订阅", 450_000, date(2025, 2, 20), "执行中"),
                 ("订阅", 620_000, date(2026, 2, 10), "执行中")],
        "中国移动": [("框架", 1_800_000, date(2025, 3, 6), "执行中"), ("交付", 2_600_000, date(2025, 9, 18), "执行中"),
                     ("订阅", 250_000, date(2025, 10, 15), "执行中")],
        "度小满": [("交付", 1_800_000, date(2025, 4, 9), "执行中"), ("订阅", 680_000, date(2025, 4, 22), "执行中"),
                   ("订阅", 180_000, date(2025, 10, 21), "执行中")],
        "国家电网": [("框架", 2_200_000, date(2025, 5, 8), "执行中"), ("交付", 3_800_000, date(2025, 11, 13), "验收中")],
    }
    for cust, items in ka_spec.items():
        for ctype, amt, sign, st in items:
            add_contract(cust, ctype, amt, sign, st, "大模型 API 平台" if ctype == "订阅" else "NLP 行业解决方案")
    for cust in GROWTH:
        n = rng.randint(2, 3)
        for _ in range(n):
            amt = rng.choice([200_000, 350_000, 500_000, 680_000, 800_000])
            sign = next_workday(rdate(rng, 2025, 2, 1, 600))
            st = rng.choices(["执行中", "已到期", "生效"], [0.5, 0.3, 0.2])[0]
            ctype = rng.choice(["订阅", "框架"])       # 交付类合同统一由 L4 项目组合生成，避免"合同有项目无"
            add_contract(cust, ctype, amt, sign, st, "大模型 API 平台")
    for cust in TAIL:
        for _ in range(rng.randint(1, 2)):
            amt = rng.choice([30_000, 50_000, 80_000, 120_000, 150_000])
            sign = next_workday(rdate(rng, 2025, 3, 1, 640))
            st = rng.choices(["执行中", "已到期"], [0.6, 0.4])[0]
            add_contract(cust, "试用" if rng.random() < 0.2 else "订阅", amt, sign, st, "大模型 API 平台")
    # 已终止 2 份 + 流失客户合同
    add_contract("苏宁易购", "交付", 260_000, date(2024, 12, 18), "已终止", "NLP 行业解决方案")
    add_contract("永辉超市", "订阅", 55_000, date(2025, 2, 11), "已终止", "大模型 API 平台")

    # 批次 C：解决方案项目合同（L4 项目组合；预算 = 该项目确认收入总额，避免"合同有、项目无"）
    if sol_plan:
        ctype_status = {"已验收": "验收中", "验收中": "验收中", "交付中": "执行中",
                        "立项": "草签", "已终止": "已终止"}
        for p in sol_plan["projects"]:
            if p["flagship"] or p["status"] == "已终止" or p["budget"] <= 0:
                continue
            sign = next_workday(date(p["start"][0], p["start"][1], 6))
            amt = int(round(p["budget"]))
            p["budget"] = float(amt)
            p["contract_id"] = add_contract(p["customer_name"], "交付", amt, sign,
                                            ctype_status[p["status"]], "NLP 行业解决方案")
    return contracts, orders


def gen_finance_docs(orders, revd):
    """发票/回款/退款。开票口径 = 订单开票（可分期）+ 月账单开票（GPU/Agent/其他），
    使「已开票额 ≈ 公司营收」，并保留分期开票 / 分次回款 / 未开票 / 作废 / 逾期 / 坏账。

      · 订单开票：按订单额分期（<30 万 1 期全额；30~120 万 预付款+验收款；≥120 万 预付款+进度款+验收款），
        各期合计 = 订单额（勾稽⑤：Σ订单发票 ≤ 订单额）；后期未到开票时点即「未开票」→ 订单处于部分开票
      · 月账单开票：GPU算力 / Agent平台 / 其他 按（月 × 客户）开票，金额 = revenue_detail 当月收入，
        order_id 为空、source = 月账单、billing_stage = 月结
      · 状态：已开票 / 未开票（右端点前 7 天内应开未开）/ 已作废（开票信息有误红冲）
      · 回款：大额发票约 1/3 分 2 笔到账（60%/40%），其中约 15% 尾款未到账（部分回款）；
        滞后发票 0~60 天，约 6% 完全不回款；永辉超市 2025-08 起开票未回款（坏账剧情）
    """
    rng = rng_for("S0:finance")
    invoices, receipts, refunds = [], [], []
    open_cut = END_DAY - timedelta(days=7)          # 该日之后应开未开 → 未开票

    def add(cust, amount, issued, order_id="", source="订单", stage="全额", tag=""):
        iid = f"INV-{len(invoices)+1:05d}"
        label = f"{cust}·{tag}发票" if tag else f"{cust}·{stage}发票"
        invoices.append({"invoice_id": iid, "display": f"{label}（{iid}）", "order_id": order_id,
                         "source": source, "billing_stage": stage, "customer_name": cust,
                         "amount": round(amount, 2),
                         "issued": ds(issued) if issued else "",
                         "status": "已开票" if issued else "未开票"})
        return invoices[-1]

    for o in orders:                                 # 订单开票（按金额分期，合计 = 订单额）
        if o["status"] == "已作废":
            continue
        amt = float(o["amount"])
        if amt >= 1_200_000:
            plan = [("预付款", 0.30, 0), ("进度款", 0.40, 75), ("验收款", 0.30, 180)]
        elif amt >= 300_000:
            plan = [("预付款", 0.40, 0), ("验收款", 0.60, 90)]
        else:
            plan = [("预付款", 1.0, 0)]
        sign = date.fromisoformat(o["order_date"])
        allocated = 0.0
        for k, (stage, w, off) in enumerate(plan):
            part = round(amt - allocated, 2) if k == len(plan) - 1 else round(amt * w, 2)
            allocated = round(allocated + part, 2)
            d0 = next_workday(sign + timedelta(days=off + rng.randint(3, 12)))
            add(o["customer_name"], part, d0 if d0 <= open_cut else None,
                order_id=o["order_id"], stage=stage)

    for r in revd:                                   # 月账单开票（GPU / Agent / 其他）
        if r["business_line"] not in ("GPU算力", "Agent平台", "其他") or float(r["amount"]) <= 0:
            continue
        y, m = int(r["month"][:4]), int(r["month"][5:])
        ny, nm = (y + 1, 1) if m == 12 else (y, m + 1)
        d0 = next_workday(date(ny, nm, 3) + timedelta(days=rng.randint(0, 7)))
        add(r["customer_name"], float(r["amount"]), d0 if d0 <= open_cut else None,
            source="月账单", stage="月结", tag=f"{m}月账单")

    for inv in invoices:                             # 开票信息有误红冲（约 0.6%）
        if inv["status"] == "已开票" and rng.random() < 0.006:
            inv["status"] = "已作废"

    def pay(inv, amt, day, late, inst):
        rid = f"REC-{len(receipts)+1:05d}"
        receipts.append({"receipt_id": rid,
                         "display": f"{inv['customer_name']}·回款·第{inst}期（{rid}）",
                         "invoice_id": inv["invoice_id"], "customer_name": inv["customer_name"],
                         "amount": round(amt, 2), "received": ds(next_workday(day)),
                         "installment": str(inst), "days_late": late,
                         "status": "逾期" if late > 45 else "已回款"})

    for inv in invoices:
        if inv["status"] != "已开票":
            continue
        if inv["customer_name"] == "永辉超市" and inv["issued"] >= "2025-08-01":
            continue                              # 1 笔坏账：已流失客户开票未回款
        if date.fromisoformat(inv["issued"]) > END_DAY - timedelta(days=40):
            continue                              # 在途应收：开票未到回款期
        if rng.random() < 0.06:
            continue                              # 未回款（催收中）
        late = rng.choice([0, 5, 10, 15, 20, 25, 30, 38, 45, 52, 60])
        base = date.fromisoformat(inv["issued"]) + timedelta(days=rng.randint(0, 20) + late)
        if base > END_DAY:
            base = END_DAY - timedelta(days=3)
        amt = float(inv["amount"])
        if amt >= 300_000 and rng.random() < 0.35:  # 分次回款：首期 60% + 尾款 40%
            first = round(amt * 0.6, 2)
            rest = round(amt - first, 2)
            pay(inv, first, base, late, 1)
            if rng.random() < 0.70:                 # 30% 只收到首期 → 部分回款
                d2 = base + timedelta(days=rng.randint(15, 45))
                if d2 > END_DAY:
                    d2 = END_DAY - timedelta(days=2)
                pay(inv, rest, d2, late + rng.randint(0, 15), 2)
        else:
            pay(inv, amt, base, late, 1)
    for cust, amt, reason in [("苏宁易购", 80_000, "服务未达验收标准，协商退款"), ("慧停车科技", 35_000, "重复下单，作废重开"),
                              ("麦穗农业科技", 20_000, "试点未达标退款"), ("永辉超市", 15_000, "合同终止尾款退回")]:
        refunds.append({"refund_id": f"REF-{len(refunds)+1:02d}", "customer_name": cust, "amount": amt,
                        "reason": reason, "refund_date": ds(rdate(rng, 2025, 6, 1, 400)),
                        "status": "已退款"})
    return invoices, receipts, refunds


def gen_competition():
    """5 家竞对 × 20 条 = 100 条输赢单情报（评审 #10：按产品线标注被谁压制）"""
    rng = rng_for("S0:competition")
    comps = [("月之暗面（Kimi）", "低价抢单，常以 7 折打包报价", 0.35),
             ("智谱 AI", "政企案例多，国产化适配完整", 0.50),
             ("百川智能", "行业微调包丰富，POC 响应快", 0.45),
             ("阿里云通义", "云生态捆绑销售，账期灵活", 0.55),
             ("百度智能云文心", "央企/军工资质与交付团队规模占优", 0.50)]
    custs = ["安泰财险", "中州银行", "泰和证券", "江州市大数据局", "伟立机器人",
             "好望角物流", "汉德重工", "云梯教育科技", "同泰医疗集团", "环宇质检集团",
             "白鹭智驾", "东津港务集团", "粤海电力设计院", "晋北能源集团", "麓山银行",
             "恒立期货", "惠买电商", "拾光视频", "青云航空制造", "枫桥律师事务所"]
    products = ["合同审查解决方案", "GPU 算力", "AgentBuilder", "Vision 多模态"]
    win_reason = {"合同审查解决方案": "法条库与条款比对准确率更高",
                  "GPU 算力": "卡时单价低且可弹性扩卡",
                  "AgentBuilder": "低代码模板贴合业务、上线周期短",
                  "Vision 多模态": "私有化部署经验与识别准确率占优"}
    lose_reason = {"合同审查解决方案": "对手有同级行业案例且报价更低",
                   "GPU 算力": "对手机房更近、时延更低或承诺国产卡替代",
                   "AgentBuilder": "对手生态模板更多、按席位赠送",
                   "Vision 多模态": "对手提供行业微调包与免费 POC"}
    rows, k = [], 0
    for ci, (cname, edge, _wr) in enumerate(comps):
        for di in range(20):
            k += 1
            cust = custs[(di + ci * 3) % 20]
            prod = products[(di + ci) % 4]
            if k == 1:                       # 保留竞标失败复盘剧情：安泰财险 · 月之暗面 低价 30%
                cust, prod, res, pv = "安泰财险", "合同审查解决方案", "失单", 0.70
                note = "对手低价 30%，打包报价取胜（2026-08 竞标复盘）"
            else:
                res = "赢单" if rng.random() < (0.62 if ci in (1, 3) else 0.52) else "失单"
                pv = round(rng.uniform(0.68, 1.12), 2)
                note = (win_reason if res == "赢单" else lose_reason)[prod] + f"（对手特点：{edge}）"
            day = date(2025, 8, 1) + timedelta(days=rng.randint(0, 470))
            if day > date(2026, 11, 30):
                day = date(2026, 11, 30)
            rows.append({"intel_id": f"CI-{k:03d}", "competitor": cname, "deal_customer": cust,
                         "our_product": prod, "result": res, "price_vs_competitor": pv,
                         "deal_date": ds(next_workday(day)), "notes": note})
    return rows


def gen_assets():
    """公司资产主档 60 行：GPU 卡组 5 行（在用 1,570 卡，cluster_id 绑定 gpu_cluster，卡数合计相等）；
    服务器 15 · 笔记本 30 · 办公设备 10 = 非集群资产 136 件，1,570 + 136 = 1,706。"""
    rng = rng_for("S0:asset")
    rows = []
    cl_by_region = {c[1].split("-")[-1]: c[0] for c in GPU_CLUSTERS}
    usage_of = {"在用": "在用", "闲置": "备件", "报废": "报废"}

    def add(name, cat, model, owner, dept, pdate, qty, price, status="在用", cluster_id=""):
        aid = f"AST-{len(rows) + 1:04d}"
        rows.append({"asset_id": aid, "display": f"{name}（{aid}）", "name": name, "category": cat,
                     "model": model, "owner_name": owner, "department": dept,
                     "purchase_date": ds(pdate), "quantity": qty, "unit_price": price,
                     "status": status, "cluster_id": cluster_id,
                     "usage_type": "在用" if cluster_id else usage_of.get(status, "在用")})

    # GPU 卡组（5 行，数量合计必须等于 gpu_cluster.total_cards = 1,570）
    gpu_owner = [e["name"] for e in EMPLOYEES if e["department"] == "平台研发部" and e["status"] == "在职"]
    for i, (region, model, cards, price, online) in enumerate([
            ("张北", "A800", 560, 80000, date(2024, 11, 20)),
            ("庆阳", "H100", 240, 250000, date(2025, 3, 18)),
            ("杭州", "A800", 320, 80000, date(2024, 11, 20)),
            ("广州", "A100", 280, 100000, date(2025, 6, 12)),
            ("襄阳", "4090", 170, 16000, date(2025, 9, 8))]):
        add(f"{region} 集群 {model} 卡组", "GPU卡", model, gpu_owner[i % len(gpu_owner)],
            "平台研发部", online, cards, price, cluster_id=cl_by_region.get(region, ""))

    servers = ["推理服务器（8 卡）", "训练服务器（8 卡）", "对象存储节点", "API 网关服务器",
               "数据库服务器", "监控与日志节点", "备份服务器", "交付测试服务器"]
    for i in range(15):
        nm = servers[i % len(servers)] + ("" if i < len(servers) else f" 组 {i // len(servers) + 1}")
        add(nm, "服务器", ["Dell R750", "H3C R4900", "浪潮 NF5280M6"][i % 3],
            gpu_owner[(i + 2) % len(gpu_owner)], "平台研发部",
            date(2023, 6, 1) + timedelta(days=rng.randint(0, 900)), rng.randint(2, 8),
            round(rng.uniform(6.5, 14.0), 1) * 10000)

    owner_pool = [e["name"] for e in EMPLOYEES if e["status"] == "在职"]
    for i in range(30):
        nm = ["MacBook Pro 14", "ThinkPad X1 Carbon", "华为 MateBook X Pro", "Dell XPS 15"][i % 4]
        dept = EMPLOYEES[0]["department"]
        e = next(x for x in EMPLOYEES if x["name"] == owner_pool[(i * 5) % len(owner_pool)])
        dept = e["department"]
        add(f"办公笔记本 {nm}", "笔记本", nm, e["name"], dept,
            date(2023, 3, 1) + timedelta(days=rng.randint(0, 1200)), 1,
            round(rng.uniform(0.8, 1.9), 1) * 10000,
            "报废" if i in (7, 21) else ("闲置" if i in (11, 26) else "在用"))

    admin = [e["name"] for e in EMPLOYEES if e["department"] == "人事行政部"]
    for i in range(10):
        nm = ["激光打印机", "会议室大屏", "视频会议终端", "工位显示器", "网络交换机"][i % 5]
        add(nm, "办公设备", ["HP M501", "MAXHUB 75", "罗技 Rally", "Dell U2723", "H3C S5130"][i % 5],
            admin[i % len(admin)], "人事行政部",
            date(2023, 1, 10) + timedelta(days=rng.randint(0, 1300)), rng.randint(1, 6),
            round(rng.uniform(0.15, 1.2), 2) * 10000)
    return rows


# ---------------------------------------------------------------- L1 大模型 API 平台
# 目录价（元/百万 token），企业版目录价
PRICE_ROWS = [
    ("DeepMind-Lite", "v1.0", "2025-01-01", "2025-08-31", 32768, 2.0, 8.0),
    ("DeepMind-Lite", "v1.5", "2025-09-01", "2026-06-30", 32768, 1.5, 6.0),
    ("DeepMind-Lite", "v1.6", "2026-07-01", "2026-12-31", 32768, 1.5, 6.0),
    ("DeepMind Pro", "v1.5", "2025-01-01", "2025-08-31", 131072, 18.0, 72.0),
    ("DeepMind Pro", "v1.5", "2025-09-01", "2026-04-30", 131072, 15.0, 60.0),
    ("DeepMind Pro", "v2.0", "2026-05-01", "2026-09-30", 131072, 15.0, 60.0),
    ("DeepMind Pro", "v2.1", "2026-10-01", "2026-12-31", 131072, 14.0, 58.0),
    ("Vision-Multimodal", "v1.0", "2025-01-01", "2025-12-31", 65536, 22.0, 88.0),
    ("Vision-Multimodal", "v1.2", "2026-01-01", "2026-12-31", 65536, 20.0, 80.0),
    ("DeepMind Voice", "v1.0", "2026-06-01", "2026-12-31", 16384, 25.0, 90.0),
]
MODELS = ["DeepMind Pro", "DeepMind-Lite", "Vision-Multimodal", "DeepMind Voice"]
MODEL_CN = {"DeepMind Pro": "DeepMind Pro", "DeepMind-Lite": "DeepMind-Lite",
            "Vision-Multimodal": "Vision-Multimodal", "DeepMind Voice": "DeepMind Voice"}


def price_at(model: str, day: date):
    cands = [r for r in PRICE_ROWS if r[0] == model and r[2] <= ds(day) and (not r[3] or ds(day) <= r[3])]
    if not cands:
        return None
    return max(cands, key=lambda r: r[2])


def gen_l1_masters():
    rng = rng_for("L1:tenant")
    # API 服务关系中的客户（仅正式客户，线索不建租户）→ 租户
    svc = {r["customer_name"]: r for r in SERVICE_REL
           if r["service_name"] in (SV_API, SV_VIS) and r["customer_name"] in CUST_BY_NAME}
    trial_pool = [c for c in TAIL if c not in svc][:20]
    tenants, keys, plans = [], [], []
    heavy = {"美团": (1.1e8, ["Vision-Multimodal"]), "快手": (2.4e7, ["DeepMind Pro"]),
             "哔哩哔哩": (1.4e7, ["Vision-Multimodal", "DeepMind-Lite"]),
             "拼多多": (1.3e7, ["DeepMind-Lite"]), "阅文集团": (8e6, ["DeepMind Pro"]),
             "爱奇艺": (7e6, ["Vision-Multimodal"]), "网易云音乐": (6e6, ["DeepMind-Lite"]),
             "白鹭智驾": (5e6, ["Vision-Multimodal"]), "拾光视频": (4e6, ["DeepMind-Lite"]),
             "中州银行": (3.5e6, ["DeepMind-Lite"]), "携程": (3e6, ["DeepMind-Lite"]),
             "泰和证券": (2.6e6, ["Vision-Multimodal", "DeepMind-Lite"])}
    bulk = {"字节跳动": ("DeepMind Pro", 300_000), "中国移动": ("DeepMind-Lite", 250_000),
            "度小满": ("DeepMind-Lite", 180_000), "京东": ("DeepMind-Lite", 150_000),
            "蚂蚁集团": ("Vision-Multimodal", 200_000), "恒立期货": ("DeepMind Pro", 120_000)}
    tier_of = {c: "企业" for c in KA5}
    for c in GROWTH:
        tier_of[c] = "企业" if CUST_BY_NAME[c]["scale"] == "大型企业" else "标准"
    count = 0
    for cust, rel in sorted(svc.items()):
        if cust in lost_set_names:
            continue
        count += 1
        if count > 24 and cust not in KA5 and cust not in heavy:
            continue                            # 控制租户总量
        tier = tier_of.get(cust, "标准")
        mode = "包量" if cust in bulk else "按量"
        tid = f"TN-{count:04d}"
        svc_nm = "大模型API" if rel["service_name"] == SV_API else "多模态API"
        tenants.append({"tenant_id": tid, "display": f"{cust}·{svc_nm}（{tid}）",
                        "customer_name": cust, "tier": tier, "billing_mode": mode,
                        "quota_tps": {"企业": 500, "标准": 100, "试用": 20}[tier],
                        "access_date": EARLY_ACCESS.get(cust, rel["start"]), "status": "合作中",
                        "daily_base": heavy.get(cust, (rng.randint(120, 800) * 1e4 if tier == "企业" else rng.randint(8, 40) * 1e4, []))[0],
                        "models": heavy.get(cust, (0, [bulk.get(cust, ("DeepMind-Lite",))[0]]))[1] or
                        ([bulk[cust][0]] if cust in bulk else rng.sample(MODELS[:3], rng.choice([1, 1, 2, 2])))})
    for cust, (model, fee) in bulk.items():
        if not any(t["customer_name"] == cust for t in tenants):
            count += 1
            tid = f"TN-{count:04d}"
            tenants.append({"tenant_id": tid, "display": f"{cust}·大模型API（{tid}）", "customer_name": cust,
                            "tier": "企业", "billing_mode": "包量", "quota_tps": 300,
                            "access_date": EARLY_ACCESS.get(cust, ds(next_workday(rdate(rng_for(f"acc:{cust}"), 2025, 2, 1, 90)))),
                            "status": "合作中", "daily_base": rng.randint(20, 60) * 1e4, "models": [model]})
    # 试用租户
    for cust in trial_pool[:45 - len(tenants)]:
        count += 1
        tid = f"TN-{count:04d}"
        st_date = rdate(rng, 2026, 5, 1, 180)
        tenants.append({"tenant_id": tid, "display": f"{cust}·大模型API试用（{tid}）", "customer_name": cust,
                        "tier": "试用", "billing_mode": "按量", "quota_tps": 20,
                        "access_date": ds(next_workday(st_date)), "status": "试用中",
                        "daily_base": rng.randint(3, 30) * 1e4, "models": ["DeepMind-Lite"]})
    # 密钥
    ki = 0
    for t in tenants:
        for _ in range(rng.randint(1, 2)):
            ki += 1
            key_id = f"KEY-{ki:04d}"
            revoked = (t["customer_name"] == "拾光视频" and ki in (17, 18))
            keys.append({"key_id": key_id, "tenant_id": t["tenant_id"], "env": rng.choice(["生产", "测试"]),
                         "created": t["access_date"],
                         "revoked": "2026-09-18" if revoked else "", "status": "已吊销" if revoked else "启用"})
    # 套餐
    pi = 0
    for t in tenants:
        for m in t["models"]:
            pi += 1
            if t["billing_mode"] == "包量":
                fee = bulk[t["customer_name"]][1]
                plans.append({"plan_id": f"QP-{pi:02d}", "tenant_id": t["tenant_id"], "model_name": m,
                              "billing_mode": "包量", "monthly_token_quota": int(fee / 12 / 8 * 1e6) // 10000 * 10000,
                              "annual_fee": fee, "overage_unit_price": 0, "discount": 0.65})
            else:
                disc = {"企业": 0.90, "标准": 0.95, "试用": 1.0}[t["tier"]]
                plans.append({"plan_id": f"QP-{pi:02d}", "tenant_id": t["tenant_id"], "model_name": m,
                              "billing_mode": "按量", "monthly_token_quota": int(t["daily_base"] * 30 * 1.2),
                              "annual_fee": 0, "overage_unit_price": 0, "discount": disc})
    return tenants, keys, plans


lost_set_names = {"永辉超市", "苏宁易购"}
SERVICE_REL = gen_service_rel()
TENANTS, KEYS, PLANS = gen_l1_masters()
TENANT_BY_ID = {t["tenant_id"]: t for t in TENANTS}
BULK_BY_CUST = {"字节跳动": ("DeepMind Pro", 300_000), "中国移动": ("DeepMind-Lite", 250_000),
                "度小满": ("DeepMind-Lite", 180_000), "京东": ("DeepMind-Lite", 150_000),
                "蚂蚁集团": ("Vision-Multimodal", 200_000), "恒立期货": ("DeepMind Pro", 120_000)}


def gen_usage_and_billing():
    rng = rng_for("L1:usage")
    in_ratio = {"DeepMind Pro": 0.40, "DeepMind-Lite": 0.45, "Vision-Multimodal": 0.55, "DeepMind Voice": 0.5}
    p50 = {"DeepMind Pro": 620, "DeepMind-Lite": 240, "Vision-Multimodal": 980, "DeepMind Voice": 410}
    p95 = {"DeepMind Pro": 1850, "DeepMind-Lite": 820, "Vision-Multimodal": 2600, "DeepMind Voice": 1500}
    usage, monthly_gross = [], {m: 0.0 for m in MONTHS}
    bulk_month = {m: 0.0 for m in MONTHS}
    # 包量租户月摊销
    for cust, (model, fee) in BULK_BY_CUST.items():
        t = next((x for x in TENANTS if x["customer_name"] == cust), None)
        if not t:
            continue
        acc = date.fromisoformat(t["access_date"])
        for (y, m) in MONTHS:
            first, last = date(y, m, 1), date(y, m, 28)
            if acc > last:
                continue
            frm = max(acc, first)
            ndays = sum(1 for d in month_days(y, m) if d >= frm and d <= END_DAY)
            if ndays == 0:
                continue
            per = round(fee / 365, 2)
            bulk_month[(y, m)] += per * ndays
    # 按量原始生成
    raw_rows = []
    for t in TENANTS:
        if t["billing_mode"] == "包量":
            continue
        acc = date.fromisoformat(t["access_date"])
        base = t["daily_base"]
        end = END_DAY
        loss = LOST_DATES.get(t["customer_name"])     # 流失后停用：日用量不再产生
        for d in ALL_DAYS:
            if d < acc or d > end or (loss and ds(d) > loss):
                continue
            for m in t["models"]:
                pr = price_at(m, d)
                if not pr:
                    continue
                wk = 1.0 if d.weekday() < 5 else 0.4
                mon_bump = 1.15 if d.month == 11 else 1.0
                tok = base * wk * mon_bump * rng.uniform(0.75, 1.3) / len(t["models"])
                ti = int(tok * in_ratio[m])
                to = int(tok * (1 - in_ratio[m]))
                req = max(1, int(tok / 900))
                # 错误数 = 请求数 × 模型月错误率（与 模型月性能 同源，行内保留小噪声）
                err = max(0, int(req * err_rate(m, d.month) * rng.uniform(0.75, 1.25)))
                raw_rows.append({"date": ds(d), "tenant_id": t["tenant_id"], "model_name": m,
                                 "requests": req, "tokens_in": ti, "tokens_out": to,
                                 "cache_hit_rate": round(rng.uniform(0.22, 0.46), 3), "error_count": err,
                                 "p50_latency_ms": int(p50[m] * rng.uniform(0.85, 1.2)),
                                 "p95_latency_ms": int(p95[m] * rng.uniform(0.9, 1.25))})
                gross = ti / 1e6 * pr[5] + to / 1e6 * pr[6]
                monthly_gross[(d.year, d.month)] += gross
    # 月度缩放：按量(毛额×折扣) + 包量摊销 = 目标；scale 为对齐系数（钳 0.25~30）
    plan_disc = {}
    for p in PLANS:
        plan_disc[(p["tenant_id"], p["model_name"])] = p["discount"] if p["billing_mode"] == "按量" else 1.0
    usage_rows = []
    for (y, m) in MONTHS:
        tgt = api_target(y, m)
        need = tgt - bulk_month[(y, m)]
        pref = f"{y}-{m:02d}"
        wd = 0.0
        for r in raw_rows:
            if r["date"].startswith(pref):
                pr = price_at(r["model_name"], date.fromisoformat(r["date"]))
                disc = plan_disc.get((r["tenant_id"], r["model_name"]), 1.0)
                wd += (r["tokens_in"] / 1e6 * pr[5] + r["tokens_out"] / 1e6 * pr[6]) * disc
        scale = max(0.25, min(30.0, need / wd)) if wd > 0 else 0
        for r in raw_rows:
            if r["date"].startswith(pref):
                pr = price_at(r["model_name"], date.fromisoformat(r["date"]))
                disc = plan_disc.get((r["tenant_id"], r["model_name"]), 1.0)
                ti = int(r["tokens_in"] * scale)
                to = int(r["tokens_out"] * scale)
                gross_b = round(ti / 1e6 * pr[5] + to / 1e6 * pr[6], 2)
                billed = round(gross_b * disc, 2)
                usage_rows.append({**r, "tokens_in": ti, "tokens_out": to, "requests": max(1, int(r["requests"] * scale)),
                                   "error_count": int(r["error_count"] * scale), "gross_amount": gross_b,
                                   "billing_mode": "按量", "billed_amount": billed})
        # 包量租户日摊销行
        for cust, (model, fee) in BULK_BY_CUST.items():
            t = next((x for x in TENANTS if x["customer_name"] == cust), None)
            if not t or model not in t["models"]:
                continue
            per = round(fee / 365, 2)
            for d in month_days(y, m):
                if ds(d) < t["access_date"] or d > END_DAY:
                    continue
                pr = price_at(model, d)
                tok = t["daily_base"] * (1.0 if d.weekday() < 5 else 0.4) * rng.uniform(0.8, 1.2)
                ti, to = int(tok * in_ratio[model]), int(tok * (1 - in_ratio[model]))
                req = max(1, int(tok / 900))
                usage_rows.append({"date": ds(d), "tenant_id": t["tenant_id"], "model_name": model,
                                   "requests": req, "tokens_in": ti, "tokens_out": to,
                                   "cache_hit_rate": round(rng.uniform(0.3, 0.5), 3),
                                   "error_count": max(0, int(req * 0.0042)),
                                   "p50_latency_ms": int(p50[model] * rng.uniform(0.85, 1.2)),
                                   "p95_latency_ms": int(p95[model] * rng.uniform(0.9, 1.25)),
                                   "billing_mode": "包量", "gross_amount": per, "billed_amount": per})
    usage_rows.sort(key=lambda r: (r["date"], r["tenant_id"], r["model_name"]))
    # 月账单：base=毛额，discount=毛额-净额，amount=净额（Σ日净额 == 月净额，勾稽②）
    agg = {}
    for r in usage_rows:
        key = (r["date"][:7], r["tenant_id"], r["model_name"])
        a = agg.setdefault(key, {"gross": 0.0, "net": 0.0})
        a["gross"] += r.get("gross_amount", r["billed_amount"])
        a["net"] += r["billed_amount"]
    bills = []
    for (month, tid, model), v in sorted(agg.items()):
        if month > f"{BILL_END[0]}-{BILL_END[1]:02d}":
            continue
        t = TENANT_BY_ID[tid]
        base = round(v["gross"], 2)
        disc_amt = round(max(0.0, base - v["net"]), 2)
        bills.append({"month": month, "tenant_id": tid, "display": t["display"], "model_name": model,
                      "base_amount": base, "overage_amount": 0.0, "discount_amount": disc_amt,
                      "amount": round(v["net"], 2), "status": "已出账"})
    return usage_rows, bills


def gen_incidents():
    rng = rng_for("L1:incident")
    rows = []
    paid = [t for t in TENANTS if t["tier"] in ("企业", "标准")]
    for i in range(55):
        if i < 3:
            d = date(2026, 11, rng.choice([5, 12, 24]))
            typ, t = "限流429", TENANT_BY_ID["TN-0001"] if i == 0 else rng.choice(paid)
        elif i == 3:
            d, typ, t = date(2026, 9, 18), "密钥泄漏", next((x for x in TENANTS if x["customer_name"] == "拾光视频"))
        else:
            d = rdate(rng, 2025, 2, 1, 640)
            typ = rng.choices(["限流429", "超时5xx", "质量回退"], [0.45, 0.4, 0.15])[0]
            t = rng.choice(paid)
        rows.append({"incident_id": f"INC-{i+1:03d}", "date": ds(next_workday(d) if d.weekday() >= 5 else d),
                     "tenant_id": t["tenant_id"], "display": t["display"], "model_name": t["models"][0],
                     "type": typ, "duration_min": rng.randint(8, 180), "affected_requests": rng.randint(200, 120000),
                     "compensation": 0 if typ == "限流429" else rng.choice([2000, 5000, 12000, 20000]),
                     "root_cause": {"限流429": "大促流量超配额，触发租户级限流", "超时5xx": "下游推理节点抖动",
                                    "质量回退": "模型灰度版本回归指标异常", "密钥泄漏": "客户侧密钥外泄，已吊销并轮换"}[typ],
                     "status": "已闭环"})
    rows.sort(key=lambda r: r["date"])
    return rows


def gen_perf_health():
    rng = rng_for("L1:perf")
    eval_by = {"DeepMind Pro": [("2025-01", 82.0), ("2025-09", 84.5), ("2026-05", 88.8), ("2026-10", 89.4)],
               "DeepMind-Lite": [("2025-03", 72.0), ("2025-09", 75.5), ("2026-07", 78.2)],
               "Vision-Multimodal": [("2025-04", 79.0), ("2026-01", 81.5)],
               "DeepMind Voice": [("2026-06", 76.0)]}
    base_p95 = {"DeepMind Pro": 1850, "DeepMind-Lite": 820, "Vision-Multimodal": 2600, "DeepMind Voice": 1500}
    perf = []
    for (y, m) in MONTHS:
        for mdl in MODELS:
            pts = [v for vm, v in eval_by.get(mdl, []) if vm <= f"{y}-{m:02d}"]
            if not pts:
                continue
            perf.append({"month": f"{y}-{m:02d}", "model_name": mdl,
                         "avg_p95_latency": int(base_p95[mdl] * rng.uniform(0.92, 1.12)),
                         "error_rate": (rng.uniform(0.001, 0.006), err_rate(mdl, m))[1],
                         "eval_score": pts[-1] + rng.uniform(-0.3, 0.3),
                         "uptime": round(rng.uniform(0.9955, 0.9998), 5), "status": "已发布"})
    health = []
    for t in TENANTS:
        if t["tier"] == "试用":
            continue
        acc = date.fromisoformat(t["access_date"])
        for (y, m) in MONTHS:
            if date(y, m, 1) < acc.replace(day=1):
                continue
            risk, reason = "低", "用量稳定增长"
            if t["customer_name"] == "好望角物流" and date(2025, 8, 1) <= date(y, m, 1) <= date(2026, 10, 1):
                risk, reason = "高", "tokens 连续三月下滑，竞品测试中"
            elif t["customer_name"] == "永辉超市" and date(2025, 6, 1) <= date(y, m, 1) <= date(2025, 9, 1):
                risk, reason = "高", "活跃天数骤降，商务未续约"
            elif rng.random() < 0.12:
                risk, reason = "中", "活跃天数下降或用量波动"
            health.append({"month": f"{y}-{m:02d}", "tenant_id": t["tenant_id"], "display": t["display"],
                           "active_days": rng.randint(18, 30), "tokens_trend": rng.choice(["上升", "持平", "下滑"]) if risk == "低" else "下滑",
                           "risk": risk, "risk_reason": reason})
    return perf, health


# ---------------------------------------------------------------- L2 GPU 算力
# 集群：id, 区域, 型号, 卡数, 目录价(元/卡时), 上线日, 单卡功耗kW, 单卡月折旧, 单卡月运维, 单卡月机柜
GPU_CLUSTERS = [
    ("GPU-CL-01", "华北-张北", "A800", 560, 6.8, date(2024, 6, 1), 0.55, 1500, 150, 200),
    ("GPU-CL-02", "华北-庆阳", "H100", 240, 15.0, date(2026, 8, 1), 0.80, 3300, 260, 260),
    ("GPU-CL-03", "华东-杭州", "A800", 320, 6.8, date(2025, 4, 1), 0.55, 1500, 150, 200),
    ("GPU-CL-04", "华南-广州", "A100", 280, 9.5, date(2025, 10, 1), 0.50, 2300, 130, 220),
    ("GPU-CL-05", "华中-襄阳", "4090", 170, 2.5, date(2026, 10, 1), 0.35, 500, 40, 90),
]
GPU_CL = {c[0]: c for c in GPU_CLUSTERS}
GPU_TOTAL_CARDS = sum(c[3] for c in GPU_CLUSTERS)
ELEC_PRICE = 0.45          # 元/kWh
PUE = 1.2


def gpu_target(y: int, m: int) -> float:
    return rev_target(y, m) * LINE_SHARE["GPU算力"]


def agent_target(y: int, m: int) -> float:
    return rev_target(y, m) * LINE_SHARE["Agent平台"]


def _order_status(start: date, end: date | None) -> str:
    if start > END_DAY:
        return "待生效"
    if end and end < END_DAY:
        return "已完成"
    return "执行中"


def gen_gpu_orders():
    """GPU 订单：重点客户包年大单 + 长尾按月小单 + 短租（按卡时）。"""
    rng = rng_for("L2:gpu_order")
    rows = []

    def add(cluster_id, cust, cards, price, mode, start, end, svc, cancel=False):
        c = GPU_CL[cluster_id]
        oid = f"GORD-{len(rows)+1:04d}"
        end2 = end or END_DAY                       # 开放式租约以数据右端点为合同期末
        months = max(1.0, round((end2 - start).days / 30, 1))
        amount = round(cards * 24 * 30 * price * months, 2)
        rows.append({"order_id": oid,
                     "display": f"{cust}·{c[1]}GPU租用·{cards}卡（{oid}）",
                     "cluster_id": cluster_id, "customer_name": cust, "service_name": svc,
                     "gpu_model": c[2], "cards": cards, "unit_price_per_card_hour": price,
                     "billing_mode": mode, "start_date": ds(start),
                     "end_date": ds(end2), "amount": amount,
                     "status": "已取消" if cancel else _order_status(start, end2)})

    big = [
        ("GPU-CL-01", "字节跳动", 260, 6.12, "包年", date(2024, 7, 1), None, SV_TRAIN),
        ("GPU-CL-01", "中国移动", 170, 6.46, "包年", date(2024, 9, 1), None, SV_GPU),
        ("GPU-CL-01", "汉德重工", 60, 6.80, "包年", date(2025, 3, 1), None, SV_GPU),
        ("GPU-CL-02", "中国移动", 70, 13.50, "包年", date(2026, 8, 1), None, SV_TRAIN),
        ("GPU-CL-02", "美团", 60, 14.25, "包年", date(2026, 8, 1), None, SV_TRAIN),
        ("GPU-CL-02", "字节跳动", 50, 13.50, "包年", date(2026, 9, 1), None, SV_TRAIN),
        ("GPU-CL-03", "美团", 120, 6.46, "包年", date(2025, 4, 1), None, SV_TRAIN),
        ("GPU-CL-03", "度小满", 60, 6.46, "包年", date(2025, 5, 1), None, SV_GPU),
        ("GPU-CL-03", "快手", 40, 6.80, "包年", date(2025, 7, 1), None, SV_GPU),
        ("GPU-CL-03", "白鹭智驾", 30, 6.80, "按月", date(2025, 9, 1), None, SV_GPU),
        ("GPU-CL-04", "国家电网", 90, 8.55, "包年", date(2025, 10, 1), None, SV_GPU),
        ("GPU-CL-04", "东津港务集团", 45, 9.03, "包年", date(2026, 1, 1), None, SV_GPU),
        ("GPU-CL-04", "泰和证券", 35, 9.50, "按月", date(2026, 3, 1), None, SV_GPU),
        ("GPU-CL-04", "中州银行", 35, 9.50, "按月", date(2026, 5, 1), None, SV_GPU),
        ("GPU-CL-05", "晋北能源集团", 65, 2.50, "包年", date(2026, 10, 1), None, SV_GPU),
        ("GPU-CL-05", "青云航空制造", 45, 2.38, "按月", date(2026, 10, 1), None, SV_GPU),
        ("GPU-CL-05", "伟立机器人", 25, 2.50, "按月", date(2026, 11, 1), None, SV_GPU),
    ]
    for b in big:
        add(*b)

    # 长尾按月小单：每集群 5 卡一单（客户池排除 KA）
    tail_pool = [c for c in TAIL if c not in ("永辉超市", "好望角物流")]
    tail_plan = {"GPU-CL-01": 8, "GPU-CL-02": 8, "GPU-CL-03": 8, "GPU-CL-04": 12, "GPU-CL-05": 5}
    pool = tail_pool[:]
    rng.shuffle(pool)
    pi = 0
    for cid, n in tail_plan.items():
        online = GPU_CL[cid][5]
        for _ in range(n):
            cust = pool[pi % len(pool)]
            pi += 1
            start = online + timedelta(days=rng.randint(0, 400))
            start = date(start.year, start.month, 1)
            if start > END_DAY:
                continue
            ended = rng.random() < 0.35 and start + timedelta(days=95) < END_DAY
            end = start + timedelta(days=rng.choice([92, 95, 183])) if ended else None
            add(cid, cust, 5, GPU_CL[cid][4], "按月", start, end, SV_GPU)

    # 短租（按卡时，30~90 天）
    short_pool = [c for c in TAIL if c not in ("永辉超市",)]
    for _ in range(25):
        cid = rng.choice([c[0] for c in GPU_CLUSTERS])
        online = GPU_CL[cid][5]
        start = max(online, date(2025, 2, 1)) + timedelta(days=rng.randint(0, 600))
        if start > END_DAY:
            continue
        cards = rng.randint(1, 3)
        end = start + timedelta(days=rng.randint(30, 90))
        add(cid, rng.choice(short_pool), cards, round(GPU_CL[cid][4] * 1.05, 2), "按卡时", start, end, SV_GPU)

    # 1 单取消（流失客户好望角物流 2026-10 终止）
    add("GPU-CL-03", "好望角物流", 10, 6.80, "按月", date(2026, 11, 1), None, SV_GPU, cancel=True)
    rows.sort(key=lambda r: r["start_date"])
    return rows


def gen_gpu():
    """L2：集群主档 / 订单 / 日卡时 / 月收入 / 月成本 / 硬件故障 / 训练任务。

    收入模型：月目标 = rev_target×32%；订单卡时容量 → 统一利用率 u_m 反解对齐；
    utilized_hours = cards×24×u_m；amount = utilized×单价；月收入 = Σ日用量（勾稽③精确）。
    """
    rng = rng_for("L2:usage")
    orders = gen_gpu_orders()
    rel_rng = rng_for("S0:service_rel")
    for o in orders:
        if o["status"] != "已取消":
            _ensure_rel(o["customer_name"], o["service_name"], date.fromisoformat(o["start_date"]), rel_rng)
    cluster_rows = [{"cluster_id": c[0], "display": f"{c[1]}·{c[2]}集群（{c[0]}）", "region": c[1],
                     "gpu_model": c[2], "total_cards": c[3], "unit_price_per_card_hour": c[4],
                     "online_date": ds(c[5]), "power_kw_per_card": c[6], "status": "在线"}
                    for c in GPU_CLUSTERS]

    def span(o):
        s = date.fromisoformat(o["start_date"])
        e = date.fromisoformat(o["end_date"]) if o["end_date"] else END_DAY
        return s, min(e, END_DAY)

    live = [o for o in orders if o["status"] in ("执行中", "已完成")]
    # 月度卡时容量（按已售订单卡数×24×单价）
    cap = {}
    for (y, m) in MONTHS:
        for d in month_days(y, m):
            for o in live:
                s, e = span(o)
                if s <= d <= e:
                    cy = cap.setdefault((y, m), 0.0)
                    cap[(y, m)] = cy + o["cards"] * 24 * o["unit_price_per_card_hour"]
    util = {}
    for (y, m) in MONTHS:
        c = cap.get((y, m), 0.0)
        tgt = gpu_target(y, m)
        util[(y, m)] = max(0.50, min(0.97, tgt / c)) if c else 0.0

    usage = []
    for d in ALL_DAYS:
        (y, m) = (d.year, d.month)
        u = util.get((y, m), 0.0)
        if u <= 0:
            continue
        for o in live:
            s, e = span(o)
            if not (s <= d <= e):
                continue
            uu = u
            if o["cluster_id"] == "GPU-CL-01" and date(2026, 6, 15) <= d <= date(2026, 6, 18):
                uu = u * 0.88                      # 张北掉卡 47 卡，4 天利用率下滑
            ch = o["cards"] * 24
            uh = round(ch * uu, 3)
            usage.append({"date": ds(d), "order_id": o["order_id"], "cluster_id": o["cluster_id"],
                          "customer_name": o["customer_name"], "gpu_model": o["gpu_model"],
                          "cards": o["cards"], "card_hours": ch, "utilized_hours": uh,
                          "idle_hours": round(ch - uh, 3), "utilization_rate": round(uu, 4),
                          "amount": round(uh * o["unit_price_per_card_hour"], 2)})

    # 月收入（勾稽③：Σ 日用量 = 月收入）
    rev_agg = defaultdict(lambda: {"orders": set(), "ch": 0.0, "uh": 0.0, "amt": 0.0})
    for r in usage:
        k = (r["date"][:7], r["cluster_id"])
        a = rev_agg[k]
        a["orders"].add(r["order_id"])
        a["ch"] += r["card_hours"]
        a["uh"] += r["utilized_hours"]
        a["amt"] += r["amount"]
    revenue = []
    for (mo, cid), a in sorted(rev_agg.items()):
        if mo > f"{BILL_END[0]}-{BILL_END[1]:02d}":
            continue
        c = GPU_CL[cid]
        online = c[5]
        days = sum(1 for d in ALL_DAYS if ds(d) == mo + "-01" or (d.year == int(mo[:4]) and d.month == int(mo[5:])))
        phys = c[3] * 24 * days
        revenue.append({"month": mo, "cluster_id": cid, "display": f"{c[1]}·{c[2]}集群（{cid}）",
                        "orders_count": len(a["orders"]), "card_hours": round(a["ch"], 2),
                        "utilized_hours": round(a["uh"], 2),
                        "utilization_rate": round(a["uh"] / phys, 4) if phys else 0,
                        "revenue": round(a["amt"], 2)})

    # 月成本（折旧 + 电费 + 运维 + 机柜）
    cost = []
    for (mo, cid), a in sorted(rev_agg.items()):
        if mo > f"{BILL_END[0]}-{BILL_END[1]:02d}":
            continue
        c = GPU_CL[cid]
        days = sum(1 for d in ALL_DAYS if d.year == int(mo[:4]) and d.month == int(mo[5:]) and d <= END_DAY)
        card_months = c[3] * days / 30.0
        elec = round(a["uh"] * c[6] * PUE * ELEC_PRICE, 2)
        maint = round(card_months * c[8], 2)
        rack = round(card_months * c[9], 2)
        depr = round(card_months * c[7], 2)
        total = round(elec + maint + rack + depr, 2)
        rev = round(a["amt"], 2)
        cost.append({"month": mo, "cluster_id": cid, "display": f"{c[1]}·{c[2]}集群（{cid}）",
                     "utilized_hours": round(a["uh"], 2), "electricity_cost": elec,
                     "maintenance_cost": maint, "rack_cost": rack, "depreciation_cost": depr,
                     "total_cost": total, "revenue": rev,
                     "gross_margin": round((rev - total) / rev, 4) if rev else 0})

    # 硬件故障：62 条（含 2026-06-15 张北掉卡 47 卡）
    fail_types = [("显存ECC错误", 0.35), ("GPU掉卡", 0.25), ("网卡链路抖动", 0.2), ("电源模块故障", 0.12), ("NVLink降速", 0.08)]
    failures = []
    for i in range(62):
        if i == 0:
            d, cid, cards, hrs, typ = date(2026, 6, 15), "GPU-CL-01", 47, 33, "GPU掉卡"
            cause = "交换机固件升级后 PCIe 链路批量掉卡，触发训练任务中断"
            act = "更换背板并回滚固件，卡时补偿客户"
        else:
            cid = rng.choice([c[0] for c in GPU_CLUSTERS])
            online = GPU_CL[cid][5]
            d = max(online, date(2025, 1, 15)) + timedelta(days=rng.randint(0, 660))
            if d > END_DAY:
                d = END_DAY - timedelta(days=rng.randint(0, 20))
            cards = rng.randint(1, 8)
            hrs = rng.randint(1, 26)
            typ = rng.choices([t for t, _ in fail_types], [w for _, w in fail_types])[0]
            cause = {"显存ECC错误": "单卡显存 ECC 校验失败，隔离下线",
                     "GPU掉卡": "驱动异常导致 GPU 掉卡，节点重启恢复",
                     "网卡链路抖动": "IB 链路误码率升高，切换备用链路",
                     "电源模块故障": "电源模块告警，热备切换",
                     "NVLink降速": "NVLink 速率降级，调度层摘除"}[typ]
            act = rng.choice(["更换备件并回插验证", "隔离节点，调度迁移", "厂商上门更换", "固件升级后观察"])
        failures.append({"failure_id": f"HF-{i+1:03d}", "date": ds(d),
                         "cluster_id": cid, "display": f"{GPU_CL[cid][1]}·{GPU_CL[cid][2]}集群（{cid}）",
                         "gpu_model": GPU_CL[cid][2], "affected_cards": cards,
                         "downtime_hours": hrs, "type": typ, "root_cause": cause,
                         "action": act, "affected_orders": rng.randint(1, 4),
                         "status": "已恢复" if d < END_DAY - timedelta(days=2) else "处理中"})
    failures.sort(key=lambda r: r["date"])

    # 训练任务：60 个（含 2026-06-15 失败 ×6）
    train_custs = ["字节跳动", "美团", "中国移动", "泰和证券", "青云航空制造", "中州银行",
                   "白鹭智驾", "晋北能源集团", "度小满", "同泰医疗集团"]
    jobs = []
    for i in range(60):
        cust = rng.choice(train_custs)
        if i < 6:
            cid, cards = "GPU-CL-01", rng.choice([16, 32, 32, 48, 64, 8])
            start = date(2026, 6, rng.choice([13, 13, 14, 14, 15, 15]))
            status, note = "失败", "受 2026-06-15 张北掉卡影响中断，已重跑"
            hours = rng.randint(2, 30)
        else:
            cid = rng.choice(["GPU-CL-01", "GPU-CL-02", "GPU-CL-03", "GPU-CL-04"])
            online = GPU_CL[cid][5]
            cards = rng.choice([8, 16, 32, 64])
            start = max(online, date(2025, 2, 1)) + timedelta(days=rng.randint(0, 620))
            if start > END_DAY:
                start = END_DAY - timedelta(days=rng.randint(0, 40))
            hours = rng.randint(3, 240)
            end = start + timedelta(hours=hours)
            if end > END_DAY + timedelta(days=2):
                status, note = "运行", "训练进行中"
            elif rng.random() < 0.18:
                status, note = "失败", rng.choice(["loss 不收敛，人工中止", "数据管道异常退出"])
            else:
                status, note = "成功", "指标达标，模型已入库"
        end = start + timedelta(hours=hours)
        if status == "失败" and i < 6:
            end = date(2026, 6, 15) + timedelta(hours=3)
            hours = max(1, (end - start).total_seconds() / 3600)
        if status == "运行":
            end = None
        cost_amt = round((hours if end else (END_DAY - start).days * 24) * cards * GPU_CL[cid][4] * 0.85, 2)
        jobs.append({"job_id": f"TJ-{i+1:03d}",
                     "display": f"{cust}·训练任务·{GPU_CL[cid][2]}×{cards}（TJ-{i+1:03d}）",
                     "customer_name": cust, "cluster_id": cid, "gpu_model": GPU_CL[cid][2],
                     "cards": cards, "started": ds(start), "finished": ds(end) if end else "",
                     "duration_hours": round(hours, 1), "tokens_trained_b": round(cards * hours * 0.013, 1),
                     "cost": cost_amt, "status": status, "note": note})
    jobs.sort(key=lambda r: r["started"])

    # 目标对齐
    act = defaultdict(float)
    for row in revenue:
        act[row["month"]] += row["revenue"]
    dev = []
    for (y, m) in MONTHS[:23]:
        mo = f"{y}-{m:02d}"
        tgt = gpu_target(y, m)
        a = act.get(mo, 0.0)
        dev.append({"month": mo, "target": round(tgt, 2), "actual": round(a, 2),
                    "dev_pct": round((a - tgt) / tgt * 100, 2) if tgt else 0})
    return {"cluster": cluster_rows, "order": orders, "usage": usage, "revenue": revenue,
            "cost": cost, "failure": failures, "job": jobs, "dev": dev}


# ---------------------------------------------------------------- L3 低代码 Agent 平台
AGENT_PLANS = {
    # 平台年费, 标准席位数, 席位单价(元/席/年), 每月含调用量, 应用数
    "基础版": {"fee": 60_000, "seats": 45, "seat_price": 2_000, "included": 20_000, "apps": 1},
    "专业版": {"fee": 350_000, "seats": 250, "seat_price": 2_000, "included": 100_000, "apps": 2},
    "旗舰版": {"fee": 1_500_000, "seats": 750, "seat_price": 2_000, "included": 400_000, "apps": 3},
}
OVERAGE_PRICE = 0.30              # 元/次（超出包含量的调用）

AGENT_TEMPLATES = [
    ("TPL-01", "智能客服助手", "客服", "DeepMind-Lite", 1400),
    ("TPL-02", "合同审查 Agent", "法务", "DeepMind Pro", 2600),
    ("TPL-03", "工单分诊 Agent", "运维", "DeepMind-Lite", 900),
    ("TPL-04", "报表分析 Agent", "数据分析", "DeepMind Pro", 2100),
    ("TPL-05", "销售线索评分", "营销", "DeepMind-Lite", 800),
    ("TPL-06", "招聘筛选助手", "人力", "DeepMind Pro", 1800),
    ("TPL-07", "周报生成 Agent", "办公", "DeepMind-Lite", 1600),
    ("TPL-08", "舆情监测 Agent", "营销", "DeepMind-Lite", 1100),
    ("TPL-09", "知识库问答", "知识管理", "DeepMind Pro", 2200),
    ("TPL-10", "财务对账 Agent", "财务", "DeepMind Pro", 1900),
    ("TPL-11", "设备巡检 Agent", "运维", "Vision-Multimodal", 1300),
    ("TPL-12", "质检复核 Agent", "制造", "Vision-Multimodal", 1500),
    ("TPL-13", "保险理赔初审", "保险", "DeepMind Pro", 2400),
    ("TPL-14", "信贷尽调助手", "金融", "DeepMind Pro", 2500),
    ("TPL-15", "投研纪要 Agent", "金融", "DeepMind Pro", 2300),
    ("TPL-16", "门店运营助手", "零售", "DeepMind-Lite", 1200),
    ("TPL-17", "物流调度 Agent", "物流", "DeepMind-Lite", 1000),
    ("TPL-18", "培训陪练 Agent", "教育", "DeepMind Voice", 1700),
]
TPL_BY_ID = {t[0]: t for t in AGENT_TEMPLATES}
TPL_TPR = {t[0]: t[4] for t in AGENT_TEMPLATES}

APP_NAMES = ["智能客服助手", "合同审查助手", "工单分诊", "经营日报", "线索评分", "招聘初筛",
             "质检复核", "设备巡检", "知识库问答", "财务对账", "理赔初审", "投研纪要",
             "门店助手", "物流调度", "培训陪练", "舆情监测", "报表分析", "周报助手"]


def _ensure_rel(cust: str, svc: str, start: date, rng, status: str = "合作中"):
    """补 service_rel（客户×服务唯一），保证"卖什么/和谁合作"可回答。"""
    if any(r["customer_name"] == cust and r["service_name"] == svc for r in SERVICE_REL):
        return
    SERVICE_REL.append({"customer_name": cust, "service_name": svc, "business_line": SV_LINE[svc],
                        "start": ds(start), "status": status, "owner": _owner(rng)})


def gen_agent(usage_rows):
    """L3：模板 / 订阅 / 应用 / 席位 / 调用量 / 运维监控 / 月账单。

    收入模型：月目标 = rev_target×10%；固定项（订阅摊销+席位摊销+运维）先行，
    差额由调用超额补齐（调用量按月度系数反解）；月账单 = 固定项 + 超额（勾稽②）。
    跨线：BYOK 应用的 llm_tokens = 该客户当月 L1 tokens × r(0.12~0.28)，走客户自有租户。
    """
    rng = rng_for("L3:agent")
    rel_rng = rng_for("S0:service_rel")

    # 客户当日 L1 tokens（用于 BYOK 映射）
    cust_day_tok = defaultdict(float)
    cust_mon_tok = defaultdict(float)
    for r in usage_rows:
        t = int(r["tokens_in"]) + int(r["tokens_out"])
        cust = TENANT_BY_ID[r["tenant_id"]]["customer_name"]
        cust_day_tok[(cust, r["date"])] += t
        cust_mon_tok[(cust, r["date"][:7])] += t

    # 订阅清单：KA 早期试点 → 2026 扩容；成长客户 2025H2 起；长尾 2026H2 起
    subs_spec = [("字节跳动", "专业版", date(2025, 1, 6)),
                 ("字节跳动", "旗舰版", date(2026, 1, 15)),
                 ("字节跳动", "旗舰版", date(2026, 8, 3)),
                 ("美团", "专业版", date(2025, 4, 7)),
                 ("美团", "专业版", date(2026, 4, 20))]
    g_prof = GROWTH[:5]
    for i, c in enumerate(g_prof):
        subs_spec.append((c, "专业版", next_workday(date(2025, 9 + i % 4, 5 + i * 3))))
    for i, c in enumerate(GROWTH[5:18]):
        if i < 2:
            st = next_workday(date(2025, 2 + i, 10))
        else:
            st = next_workday(date(2026, 1 + (i - 2) % 9, 3 + i))
        subs_spec.append((c, "基础版", st))
    tail_subs = [c for c in TAIL if c not in ("永辉超市", "好望角物流")][:32]
    for i, c in enumerate(tail_subs):
        m = 6 + i % 7
        subs_spec.append((c, "基础版", next_workday(date(2026, m, 2 + (i * 5) % 26))))
    subs_spec.sort(key=lambda x: x[2])

    subscriptions, seat_rows, apps, ops_rows = [], [], [], []
    expired_set = set()
    for i, (cust, plan, start) in enumerate(subs_spec):
        sid = f"SUB-{i+1:04d}"
        p = AGENT_PLANS[plan]
        seats = p["seats"] + (rng.choice([-10, 0, 0, 15]) if plan != "基础版" else rng.choice([-5, 0, 0]))
        end = start + timedelta(days=365)
        status = "生效"
        if end < END_DAY:
            if cust in growth_renew and plan == "专业版":
                status = "续订"
            else:
                status = "到期"
                expired_set.add(sid)
        subscriptions.append({"subscription_id": sid, "display": f"{cust}·AgentBuilder{plan}（{sid}）",
                             "customer_name": cust, "plan": plan, "seats": seats,
                             "seat_unit_price": p["seat_price"], "annual_fee": p["fee"],
                             "start_date": ds(start), "end_date": ds(end),
                             "included_runs_month": p["included"], "status": status})
        _ensure_rel(cust, SV_AGENT, start, rel_rng)
        # 席位使用（按月）
        for (y, m) in MONTHS:
            mo_first = date(y, m, 1)
            if mo_first < date(start.year, start.month, 1) or mo_first > date(end.year, end.month, 1):
                continue
            ad = max(0.82, min(0.99, rng.uniform(0.84, 0.99)))
            seat_rows.append({"month": f"{y}-{m:02d}", "subscription_id": sid,
                              "display": f"{cust}·AgentBuilder{plan}（{sid}）",
                              "customer_name": cust, "seats_total": seats,
                              "seats_active": int(seats * ad), "active_rate": round(ad, 4),
                              "amount": round(seats * p["seat_price"] / 12, 2)})

    # 应用：订阅客户按套餐应用数生成，部分为 BYOK（走客户自有 L1 租户）
    tenant_custs = {t["customer_name"] for t in TENANTS}
    first_tok = {}
    for (c, dt), v in cust_day_tok.items():
        if v > 0 and (c not in first_tok or dt < first_tok[c]):
            first_tok[c] = dt
    byok_custs = set()
    app_i = 0
    sub_by_cust = defaultdict(list)
    for s in subscriptions:
        sub_by_cust[s["customer_name"]].append(s)
    custs_with_app = [c for c in sub_by_cust if c not in ("永辉超市", "好望角物流")]
    byok_left = 10
    for cust in custs_with_app:
        subs = sorted(sub_by_cust[cust], key=lambda s: s["start_date"])
        n = sum(AGENT_PLANS[s["plan"]]["apps"] for s in subs[-1:]) if subs else 1
        if cust in KA5:
            n = 5 if cust == "字节跳动" else 4
        for j in range(n):
            app_i += 1
            tpl = rng.choice(AGENT_TEMPLATES)[0]
            name = rng.choice(APP_NAMES)
            sub = subs[0]                        # 应用挂在最早订阅下（后续套餐升级不重复建应用）
            pub = max(date.fromisoformat(sub["start_date"]), date(2025, 1, 5)) + timedelta(days=rng.randint(2, 40))
            if pub > date.fromisoformat(sub["end_date"]):       # 应用挂到覆盖其发布日的订阅
                later = [x for x in subs if x["start_date"] <= ds(pub) <= x["end_date"]]
                sub = later[-1] if later else subs[-1]
                if not later:
                    pub = min(pub, date.fromisoformat(sub["end_date"]))
            byok = (byok_left > 0 and cust in tenant_custs and cust not in byok_custs
                    and first_tok.get(cust, "9999-12-31") <= ds(pub)
                    and rng.random() < 0.5)
            if byok:
                byok_left -= 1
                byok_custs.add(cust)
            status = "已发布"
            if pub > END_DAY:
                status, pub = "开发中", None
            elif rng.random() < 0.10 and pub + timedelta(days=120) < END_DAY:
                status = "已下线"
            apps.append({"app_id": f"APP-{app_i:04d}",
                         "display": f"{cust}·{name}（APP-{app_i:04d}）",
                         "customer_name": cust, "template_id": tpl, "template_name": TPL_BY_ID[tpl][1],
                         "subscription_id": sub["subscription_id"],
                         "model_source": "客户自有租户" if byok else "平台统一服务",
                         "version": f"v{rng.randint(1, 4)}.{rng.randint(0, 9)}",
                         "created": ds(max(date.fromisoformat(sub["start_date"]), pub - timedelta(days=rng.randint(5, 40))) if pub else
                                       max(date.fromisoformat(sub["start_date"]),
                                           min(date(2026, 11, 1), date.fromisoformat(sub["end_date"])))),
                         "published": ds(pub) if pub else "",
                         "offline": ds(pub + timedelta(days=rng.randint(120, 260))) if status == "已下线" else "",
                         "status": status, "seats_used": rng.randint(5, 60)})
    # 开发中应用（拟上线）
    for k in range(85 - len(apps)):
        cust = rng.choice(GROWTH)
        app_i += 1
        tpl = rng.choice(AGENT_TEMPLATES)[0]
        _s = sub_by_cust[cust][-1]                  # 开发中应用也落在订阅期内
        _cr = date(2026, 10, 1) + timedelta(days=rng.randint(0, 60))
        _cr = max(date.fromisoformat(_s["start_date"]), min(_cr, date.fromisoformat(_s["end_date"])))
        apps.append({"app_id": f"APP-{app_i:04d}",
                     "display": f"{cust}·{rng.choice(APP_NAMES)}（APP-{app_i:04d}）",
                     "customer_name": cust, "template_id": tpl, "template_name": TPL_BY_ID[tpl][1],
                     "subscription_id": _s["subscription_id"],
                     "model_source": "平台统一服务", "version": "v0.9",
                     "created": ds(_cr),
                     "published": "", "offline": "", "status": "开发中",
                     "seats_used": rng.randint(3, 20)})

    # AgentOps 监控（字节 8 万/年 + 成长客户 4 家 2~5 万/年）
    ops_spec = [("字节跳动", 80_000, date(2025, 3, 1))]
    for c, fee in zip(GROWTH[5:9], [50_000, 30_000, 20_000, 25_000]):
        ops_spec.append((c, fee, next_workday(date(2026, 3, 5 + len(ops_spec) * 4))))
    mons = []
    for i, (cust, fee, start) in enumerate(ops_spec):
        _ensure_rel(cust, SV_OPS, start, rel_rng)
        for (y, m) in MONTHS:
            mo_first = date(y, m, 1)
            if mo_first < date(start.year, start.month, 1) or mo_first > BILL_MONTH_END:
                continue
            mons.append({"monitor_id": f"AOPS-{i+1:02d}-{y}{m:02d}",
                         "display": f"{cust}·AgentOps 监控（{y}-{m:02d}）",
                         "customer_name": cust, "month": f"{y}-{m:02d}",
                         "apps_monitored": rng.randint(2, 6), "alerts": rng.randint(0, 14),
                         "mttr_min": rng.randint(12, 90), "sla_uptime": round(rng.uniform(0.993, 0.9999), 5),
                         "fee_month": round(fee / 12, 2), "status": "已结算"})
    return subscriptions, seat_rows, apps, mons, cust_day_tok


growth_renew = {"泰和证券", "中州银行", "晋北能源集团"}
BILL_MONTH_END = date(2026, 11, 30)


def _sub_active(s, mo: str) -> bool:
    return s["start_date"][:7] <= mo <= s["end_date"][:7]


def gen_agent_usage(subscriptions, apps, mons, cust_day_tok):
    """调用量 + 月账单：固定项先行，超额用月度系数 s 反解，使月收入对齐 Agent 目标。"""
    rng = rng_for("L3:usage")
    pub_apps = [a for a in apps if a["status"] in ("已发布", "已下线")]
    base = {}
    for a in pub_apps:
        c = a["customer_name"]
        if c == "字节跳动":
            b = rng.randint(9000, 20000)
        elif c in KA5:
            b = rng.randint(5000, 12000)
        elif c in GROWTH:
            b = rng.randint(1500, 4500)
        else:
            b = rng.randint(400, 1500)
        base[a["app_id"]] = b

    # BYOK 比例：同客户合计 ≤0.30（该客户 L1 tokens 的 30% 以内）
    ratio = {a["app_id"]: rng_for("byok:" + a["app_id"]).uniform(0.10, 0.16)
             for a in pub_apps if a["model_source"] == "客户自有租户"}
    ssum = defaultdict(float)
    for a in pub_apps:
        if a["app_id"] in ratio:
            ssum[a["customer_name"]] += ratio[a["app_id"]]
    for a in pub_apps:
        if a["app_id"] in ratio and ssum[a["customer_name"]] > 0.30:
            ratio[a["app_id"]] *= 0.30 / ssum[a["customer_name"]]

    # 逐日底稿：平台应用按 base 缩放；BYOK 应用由客户 L1 tokens 反推
    recs = []                      # (date, app_id, cust, base, tpr, byok_tokens)
    sub_end = {s["subscription_id"]: s["end_date"] for s in subscriptions}
    for a in pub_apps:
        start = date.fromisoformat(a["published"])
        stop = date.fromisoformat(a["offline"]) if a["offline"] else END_DAY
        stop = min(stop, END_DAY, date.fromisoformat(sub_end.get(a["subscription_id"], ds(END_DAY))))
        byok = a["app_id"] in ratio
        tpr = TPL_TPR[a["template_id"]]
        for d in ALL_DAYS:
            if not (start <= d <= stop):
                continue
            if byok:
                tok = int(ratio[a["app_id"]] * cust_day_tok.get((a["customer_name"], ds(d)), 0))
                recs.append((ds(d), a["app_id"], a["customer_name"], 0, tpr, tok, byok))
            else:
                wk = 1.0 if d.weekday() < 5 else 0.35
                recs.append((ds(d), a["app_id"], a["customer_name"],
                             max(1, int(base[a["app_id"]] * wk)), tpr, 0, byok))

    pl_month = defaultdict(float)      # (mo, cust) -> 平台版底稿调用量
    by_month = defaultdict(float)      # (mo, cust) -> BYOK 调用量
    for (dt, aid, cust, b, tpr, tok, byok) in recs:
        mo = dt[:7]
        if byok:
            by_month[(mo, cust)] += max(1, int(tok / tpr))
        else:
            pl_month[(mo, cust)] += b

    def fixed_of(mo):
        per = defaultdict(lambda: {"sub": 0.0, "seat": 0.0, "inc": 0.0, "ops": 0.0})
        for s in subscriptions:
            if _sub_active(s, mo):
                p = per[s["customer_name"]]
                p["sub"] += s["annual_fee"] / 12
                p["seat"] += s["seats"] * s["seat_unit_price"] / 12
                p["inc"] += s["included_runs_month"]
        for mon in mons:
            if mon["month"] == mo:
                per[mon["customer_name"]]["ops"] += mon["fee_month"]
        return per

    def overage_of(mo, per, s):
        """超额只统计平台统一服务调用的应用（BYOK 应用走客户自有租户，不产生平台超额）。"""
        tot = 0.0
        for cust, p in per.items():
            runs = pl_month.get((mo, cust), 0.0) * s
            tot += max(0.0, runs - p["inc"]) * OVERAGE_PRICE
        return tot

    scales, billing, dev = {}, [], []
    for (y, m) in MONTHS:
        mo = f"{y}-{m:02d}"
        per = fixed_of(mo)
        if not per:
            continue
        fixed_amt = sum(p["sub"] + p["seat"] + p["ops"] for p in per.values())
        if mo > f"{BILL_END[0]}-{BILL_END[1]:02d}":
            scales[mo] = 1.0
            continue
        need = max(0.0, agent_target(y, m) - fixed_amt)
        lo, hi = 0.0, 40.0
        if overage_of(mo, per, hi) < need:
            s = hi
        else:
            for _ in range(48):
                mid = (lo + hi) / 2
                if overage_of(mo, per, mid) < need:
                    lo = mid
                else:
                    hi = mid
            s = (lo + hi) / 2
        scales[mo] = max(0.05, s)

    # 生成日调用量
    usage_rows = []
    over_by_cust = defaultdict(float)
    for (dt, aid, cust, b, tpr, tok, byok) in recs:
        mo = dt[:7]
        if byok:
            runs = int(tok / tpr)               # BYOK：由客户自有租户 tokens 反推调用次数（0 表示当日无流量）
            llm = tok
            scales.setdefault(mo, 1.0)
        else:
            runs = max(1, int(b * scales.get(mo, 1.0)))
            llm = int(runs * tpr * rng.uniform(0.92, 1.08))
        err = int(runs * rng.uniform(0.002, 0.02) * (2.2 if dt[:7] == "2026-11" else 1.0))
        usage_rows.append({"date": dt, "app_id": aid, "customer_name": cust, "runs": runs,
                           "llm_tokens": llm, "success_runs": runs - err, "error_runs": err,
                           "success_rate": round((runs - err) / runs, 4) if runs else 1.0,
                           "avg_latency_ms": rng.randint(680, 4200)})
        if not byok and runs:
            over_by_cust[(mo, cust)] += runs
    usage_rows.sort(key=lambda r: (r["date"], r["app_id"]))

    # 月账单（勾稽②：固定项 + 超额 = 账单金额）
    for (y, m) in MONTHS:
        mo = f"{y}-{m:02d}"
        per = fixed_of(mo)
        if not per or mo > f"{BILL_END[0]}-{BILL_END[1]:02d}":
            continue
        for cust, p in sorted(per.items()):
            over = round(max(0.0, over_by_cust.get((mo, cust), 0.0) - p["inc"]) * OVERAGE_PRICE, 2)
            amount = round(p["sub"] + p["seat"] + over + p["ops"], 2)
            billing.append({"month": mo, "customer_name": cust,
                            "display": f"{cust}·AgentBuilder 月账单（{mo}）",
                            "subscription_amount": round(p["sub"], 2),
                            "seat_amount": round(p["seat"], 2),
                            "overage_amount": over, "ops_amount": round(p["ops"], 2),
                            "amount": amount, "status": "已出账"})
    act = defaultdict(float)
    for b in billing:
        act[b["month"]] += b["amount"]
    for (y, m) in MONTHS[:23]:
        mo = f"{y}-{m:02d}"
        tgt = agent_target(y, m)
        a = act.get(mo, 0.0)
        dev.append({"month": mo, "target": round(tgt, 2), "actual": round(a, 2),
                    "dev_pct": round((a - tgt) / tgt * 100, 2) if tgt else 0})
    return usage_rows, billing, dev


# ================================================================ 批次 C：L4 行业解决方案
SOLUTION_SHARE = LINE_SHARE["解决方案"]


def sol_target(y: int, m: int) -> float:
    return rev_target(y, m) * SOLUTION_SHARE


FLAGSHIP_SPEC = [
    # 客户, 产品, 阶段, 开始, 月数, 合同额（= 既有 KA 交付合同金额）, 项目状态
    ("字节跳动", "ContractReview 合同审查", "一期", (2025, 7), 6, 3_800_000, "已验收"),
    ("字节跳动", "ContractReview 合同审查", "二期", (2026, 3), 9, 4_200_000, "交付中"),
    ("中国移动", "智能客服 MediBot", "智能客服升级", (2025, 10), 8, 2_600_000, "已验收"),
    ("度小满", "DeepMind-Lite 风控微调", "风控模型微调", (2025, 5), 7, 1_800_000, "已验收"),
    ("国家电网", "WarehouseVision 电网巡检", "电网巡检一期", (2025, 12), 12, 3_800_000, "验收中"),
]

SOL_BY_IND = {
    "金融": ["ContractReview 合同审查", "ComplianceCheck 合规检查", "DeepMind-Lite 风控微调"],
    "能源": ["ComplianceCheck 合规检查", "WarehouseVision 设备巡检"],
    "医疗": ["MediBot 医疗问答", "Vision 影像辅助诊断"],
    "政务": ["FaceAuth 身份核验", "ContractReview 合同审查"],
    "制造": ["WarehouseVision 视觉质检", "DeepMind-Lite 工艺微调"],
    "物流": ["WarehouseVision 仓储视觉", "智能客服 MediBot"],
    "电商": ["智能客服 MediBot", "ContractReview 合同审查"],
    "互联网": ["ContractReview 合同审查", "智能客服 MediBot"],
    "教育": ["智能客服 MediBot"],
    "汽车": ["WarehouseVision 视觉质检"],
    "农业": ["WarehouseVision 视觉质检"],
    "专业服务": ["ContractReview 合同审查"],
}


def _midx(y: int, m: int) -> int:
    return (y - 2025) * 12 + (m - 1)


def plan_solution():
    """L4 项目组合 + 月度确认收入计划（须在合同生成前调用：常规项目预算由收入目标反解）。"""
    rng = rng_for("L4:plan")
    projects = []
    for i, (cust, prod, stage, st, months, budget, status) in enumerate(FLAGSHIP_SPEC, 1):
        projects.append({"key": f"PRJ-F{i}", "customer_name": cust, "product_name": prod,
                         "stage": stage, "start": st, "months": months, "budget": float(budget),
                         "status": status, "flagship": True, "weight": 1.0, "contract_id": "",
                         "start_idx": _midx(*st), "end_idx": _midx(*st) + months - 1,
                         "monthly": round(budget / months, 2)})
    custs = [c for c in GROWTH] + [c for c in TAIL if c != "永辉超市"]
    rng.shuffle(custs)
    starts = ([(2025, 1)] * 12 + [(2025, m) for m in range(2, 13)] + [(2026, m) for m in range(1, 7)]
              + [(2025, 3), (2025, 6), (2025, 9), (2026, 1), (2026, 4)])
    for i, st in enumerate(starts[:34], 1):
        cust = custs[i % len(custs)]
        ind = CUST_BY_NAME[cust]["industry"]
        months = rng.choice([5, 6, 7, 8, 9, 10, 12])
        projects.append({"key": f"PRJ-R{i:02d}", "customer_name": cust,
                         "product_name": rng.choice(SOL_BY_IND.get(ind, ["ContractReview 合同审查"])),
                         "stage": "", "start": st, "months": months, "budget": 0.0, "status": "",
                         "flagship": False, "weight": round(rng.uniform(0.55, 1.6), 3),
                         "contract_id": "", "start_idx": _midx(*st),
                         "end_idx": _midx(*st) + months - 1, "monthly": 0.0})
    projects.append({"key": "PRJ-T01", "customer_name": "苏宁易购", "product_name": "ComplianceCheck 合规检查",
                     "stage": "已终止", "start": (2025, 3), "months": 4, "budget": 260_000.0,
                     "status": "已终止", "flagship": False, "weight": 0.0, "contract_id": "",
                     "start_idx": _midx(2025, 3), "end_idx": _midx(2025, 6), "monthly": 0.0})
    projects.append({"key": "PRJ-N01", "customer_name": "临江新区政务服务中心",
                     "product_name": "FaceAuth 身份核验", "stage": "POC 立项", "start": (2026, 12),
                     "months": 8, "budget": 3_200_000.0, "status": "立项", "flagship": False,
                     "weight": 0.0, "contract_id": "", "start_idx": _midx(2026, 12),
                     "end_idx": _midx(2026, 12) + 7, "monthly": 0.0})

    # 月度确认收入：月初先给旗舰项目定额，余额按权重分给常规项目（→ 预算=确认总额）
    recog = []
    targets = []
    for i, (y, m) in enumerate(MONTHS[:23]):
        mo = f"{y}-{m:02d}"
        tgt = sol_target(y, m)
        targets.append({"month": mo, "target": round(tgt, 2)})
        fixed = 0.0
        for p in projects:
            if not p["flagship"] or not (p["start_idx"] <= i <= p["end_idx"]):
                continue
            amt = p["monthly"]
            if i == p["end_idx"]:
                amt = round(p["budget"] - p["monthly"] * (p["months"] - 1), 2)
            recog.append({"month": mo, "customer_name": p["customer_name"],
                          "project_key": p["key"], "amount": amt})
            fixed += amt
        active = [p for p in projects if not p["flagship"] and p["status"] not in ("已终止", "立项")
                  and p["start_idx"] <= i <= p["end_idx"]]
        wsum = sum(p["weight"] for p in active)
        resid = max(0.0, tgt - fixed)
        for p in active:
            amt = round(resid * p["weight"] / wsum, 2)
            recog.append({"month": mo, "customer_name": p["customer_name"],
                          "project_key": p["key"], "amount": amt})
            p["budget"] = round(p["budget"] + amt, 2)

    for p in projects:
        if p["flagship"] or p["status"] in ("已终止", "立项"):
            continue
        p["status"] = ("已验收" if p["end_idx"] <= 20 else
                       ("验收中" if p["end_idx"] <= 22 else "交付中"))
    # 项目确认收入 = Σ 月度确认（终止/立项为 0）
    got = defaultdict(float)
    for r in recog:
        got[r["project_key"]] += r["amount"]
    for p in projects:
        p["recognized"] = round(got.get(p["key"], 0.0), 2)
    return {"projects": projects, "recog": recog, "targets": targets}


def gen_solution(plan, contracts):
    """L4：项目/里程碑/迭代/任务/缺陷/用例/执行/发布/验收/SLA/变更 = 11 张表。"""
    rng = rng_for("L4:gen")
    pm_pool = [r["name"] for r in EMPLOYEES if r["department"] in ("交付一部", "交付二部")
               and any(k in r["position"] for k in ("项目经理", "交付经理", "交付总监"))]
    dev_pool = [r["name"] for r in EMPLOYEES if r["department"] in
                ("交付一部", "交付二部", "平台研发部", "算法研究部")]
    if not pm_pool:
        pm_pool = [r["name"] for r in EMPLOYEES][:10]
    leave_of = {r["name"]: r["leave_date"] for r in EMPLOYEES if r["leave_date"]}
    hire_of = {r["name"]: r["hire_date"] for r in EMPLOYEES}

    # 合同回填：按 (客户, 金额) 匹配已生成的交付合同
    cmap = defaultdict(list)
    for c in contracts:
        if c["type"] == "交付":
            cmap[(c["customer_name"], round(float(c["total_amount"]), 2))].append(c["contract_id"])
    for p in plan["projects"]:
        if not p["contract_id"]:
            cand = cmap.get((p["customer_name"], round(p["budget"], 2)), [])
            p["contract_id"] = cand[0] if cand else ""

    projects, milestones, sprints, tasks, bugs = [], [], [], [], []
    cases, runs, deploys, accepts, slas, changes = [], [], [], [], [], []
    frac = [0.15, 0.45, 0.75, 1.0]
    mnames = ["方案评审", "POC 通过", "上线试运行", "终验"]
    modules = ["合同解析", "OCR 识别", "规则引擎", "接口层", "权限中心", "报表看板", "部署运维"]
    bug_titles = ["长文本截断导致条款漏抽", "并发上传时 OCR 超时", "规则命中优先级错误",
                  "导出 Excel 表头错位", "鉴权过期未刷新", "批量任务进度不更新",
                  "特殊字符导致解析失败", "大文件预览卡顿", "字段映射遗漏", "日志脱敏不彻底"]
    task_titles = ["接口联调", "数据清洗脚本", "规则配置化改造", "性能压测", "灰度发布方案",
                   "前端表单校验", "增量训练数据准备", "权限模型对接", "监控告警接入", "验收材料整理"]

    tid = bid = cid = rid = did = 0
    for i, p in enumerate(plan["projects"], 1):
        pid = f"PRJ-{i:04d}"
        y, m = p["start"]
        start = next_workday(date(y, m, 5))
        em_y, em_m = ((y + (m - 1 + p["months"] - 1) // 12), ((m - 1 + p["months"] - 1) % 12 + 1))
        planned_end = date(em_y, em_m, 1) + timedelta(days=32)
        planned_end = date(planned_end.year, planned_end.month, 1) - timedelta(days=1)
        actual_end = ""
        if p["status"] == "已验收":
            actual_end = ds(min(planned_end + timedelta(days=rng.randint(0, 20)), END_DAY))
            if date.fromisoformat(actual_end) < start:
                actual_end = ds(start)
        pm = next((n for n in pm_pool[i % len(pm_pool):] + pm_pool[:i % len(pm_pool)]
                   if leave_of.get(n, "9999-12-31") >= ds(planned_end)
                   and hire_of.get(n, "0000-00-00") <= ds(start)), pm_pool[i % len(pm_pool)])
        devs = [n for n in dev_pool if leave_of.get(n, "9999-12-31") >= ds(planned_end)] or dev_pool
        disp_stage = f"·{p['stage']}" if p["stage"] else ""
        projects.append({"project_id": pid,
                         "display": f"{p['customer_name']}·{p['product_name']}{disp_stage}（{pid}）",
                         "customer_name": p["customer_name"], "product_name": p["product_name"],
                         "contract_id": p["contract_id"], "start": ds(start),
                         "planned_end": ds(planned_end), "actual_end": actual_end,
                         "status": p["status"], "pm_name": pm,
                         "budget": round(p["budget"], 2), "recognized_amount": p["recognized"]})
        # 里程碑
        dur = (planned_end - start).days
        for k, f in enumerate(frac):
            plan_d = start + timedelta(days=int(dur * f))
            delay = 0
            if p["status"] == "已验收":
                st, delay = "已完成", 0
                if k >= 2 and rng.random() < 0.22:
                    delay = rng.randint(4, 26)
                    st = "已延期"
                actual = ds(min(plan_d + timedelta(days=delay), END_DAY))
            elif p["status"] == "验收中":
                st = "已完成" if k <= 2 else "未开始"
                actual = ds(min(plan_d + timedelta(days=rng.randint(-3, 12)), END_DAY)) if k <= 2 else ""
            elif p["status"] == "交付中":
                st = "已完成" if k <= 1 else "未开始"
                actual = ds(min(plan_d + timedelta(days=rng.randint(-3, 15)), END_DAY)) if k <= 1 else ""
            elif p["status"] == "已终止":
                st = "已完成" if k <= 1 else "未开始"
                actual = ds(min(plan_d, END_DAY)) if k <= 1 else ""
            else:
                st, actual = "未开始", ""
            milestones.append({"milestone_id": f"MS-{len(milestones)+1:04d}", "project_id": pid,
                               "name": mnames[k], "plan_date": ds(plan_d), "actual_date": actual,
                               "status": st, "delay_days": delay if st == "已延期" else 0})
        # 迭代（按月，覆盖开发期）
        sp_ids = []
        cur = start
        while cur < min(planned_end, END_DAY):
            nxt = min(cur + timedelta(days=27), planned_end)
            sid = f"SPR-{len(sprints)+1:04d}"
            sp_ids.append(sid)
            done = nxt <= END_DAY
            sprints.append({"sprint_id": sid, "project_id": pid,
                            "sprint_name": f"{cur.strftime('%Y-%m')} 迭代", "start": ds(cur),
                            "end": ds(nxt), "status": "已完成" if done and p["status"] != "立项" else "进行中"})
            cur = nxt + timedelta(days=1)
        # 任务（每项目 220 条，均匀落到迭代）
        if not sp_ids:
            sp_ids = [""]
        for k in range(220):
            tid += 1
            spr = sp_ids[k % len(sp_ids)]
            s_row = next((s for s in sprints if s["sprint_id"] == spr), None)
            done = s_row is not None and s_row["status"] == "已完成"
            if p["status"] == "立项":
                st = "待办"
            elif p["status"] == "已终止":
                st = rng.choices(["待办", "已完成"], [0.6, 0.4])[0]
            else:
                st = rng.choices(["已完成", "进行中", "待办"], [0.9, 0.07, 0.03])[0] if done else "进行中"
            created = max(start, min(END_DAY, date.fromisoformat(s_row["start"]) + timedelta(days=rng.randint(0, 5)) if s_row else start))
            cands = [n for n in devs if hire_of.get(n, "0000-00-00") <= ds(created)] or devs
            tasks.append({"task_id": f"TASK-{tid:05d}", "project_id": pid, "sprint_id": spr,
                          "title": rng.choice(task_titles), "assignee": cands[rng.randrange(len(cands))],
                          "status": st, "hours": round(rng.uniform(2, 12), 1),
                          "priority": rng.choices(["P0", "P1", "P2", "P3"], [0.06, 0.2, 0.48, 0.26])[0],
                          "created": ds(created),
                          "finished": ds(min(created + timedelta(days=rng.randint(1, 6)), END_DAY)) if st == "已完成" else ""})
        # 缺陷（每项目 58 条）
        for k in range(58):
            bid += 1
            sev = rng.choices(["P0", "P1", "P2", "P3"], [0.05, 0.18, 0.45, 0.32])[0]
            st = rng.choices(["Closed", "Fixing", "Open", "Cancelled"], [0.68, 0.16, 0.12, 0.04])[0]
            fd = max(start, min(END_DAY, start + timedelta(days=rng.randint(5, max(6, min(dur, 400))))))
            cands = [n for n in devs if hire_of.get(n, "0000-00-00") <= ds(fd)] or devs
            bugs.append({"bug_id": f"BUG-{bid:05d}", "project_id": pid, "title": rng.choice(bug_titles),
                         "severity": sev, "status": st,
                         "found_stage": rng.choices(["系统测试", "验收测试", "生产"], [0.62, 0.28, 0.10])[0],
                         "assignee": cands[rng.randrange(len(cands))], "found_date": ds(fd),
                         "closed_date": ds(min(fd + timedelta(days=rng.randint(1, 15)), END_DAY))
                         if st in ("Closed", "Cancelled") else ""})
        # 用例（每项目 85 条）+ 执行
        case_ids = []
        for k in range(85):
            cid += 1
            c_row = {"case_id": f"TC-{cid:05d}", "project_id": pid,
                     "module": rng.choice(modules), "name": f"{rng.choice(modules)}-校验点{k % 12 + 1}",
                     "priority": rng.choices(["P0", "P1", "P2"], [0.15, 0.5, 0.35])[0],
                     "created": ds(max(start, min(END_DAY, start + timedelta(days=rng.randint(0, max(1, min(dur, 120)))))))}
            cases.append(c_row)
            case_ids.append(c_row)
        for k, c_row in enumerate(case_ids):
            for _ in range(rng.choice([2, 3])):
                rid += 1
                res = rng.choices(["通过", "失败", "阻塞"], [0.93, 0.055, 0.015])[0]
                rd = date.fromisoformat(c_row["created"]) + timedelta(days=rng.randint(1, 40))
                runs.append({"run_id": f"TR-{rid:05d}", "case_id": c_row["case_id"], "project_id": pid,
                             "result": res, "duration_sec": round(rng.uniform(3, 180), 1),
                             "run_date": ds(min(rd, END_DAY)),
                             "executor": devs[rng.randrange(len(devs))]})
        # 发布记录（每项目 5 条）
        for k in range(5):
            did += 1
            env = ["测试", "预发", "生产", "生产", "生产"][k]
            dd = max(start, min(END_DAY, start + timedelta(days=int(max(1, dur) * (0.25 + 0.15 * k)))))
            res = rng.choices(["成功", "失败", "回滚"], [0.94, 0.04, 0.02])[0]
            deploys.append({"deploy_id": f"DEP-{did:04d}", "project_id": pid, "env": env,
                            "version": f"v{(k // 2) + 1}.{k % 2}.0", "deployed": ds(dd),
                            "result": res, "rollback": "是" if res == "回滚" else "否"})
        # 验收单
        if p["status"] == "已验收" and actual_end:
            acc_res = "有保留通过" if rng.random() < 0.25 else "通过"
            accepts.append({"acceptance_id": f"ACC-{len(accepts)+1:03d}", "project_id": pid,
                            "date": actual_end, "result": acc_res,
                            "issues": "遗留 2 项非阻塞问题，30 天内闭环" if acc_res == "有保留通过" else "无"})
        # SLA 月报（按活跃月，总量控制在 ~90 行）
        if len(slas) < 90 and p["status"] in ("已验收", "验收中", "交付中"):
            cur_m = _midx(y, m)
            for k in range(min(11, max(1, p["months"]))):
                if len(slas) >= 90:
                    break
                idx = cur_m + k
                if idx > 22:
                    break
                yy, mm = 2025 + idx // 12, idx % 12 + 1
                breach = rng.choices([0, 0, 1, 2], [0.62, 0.2, 0.13, 0.05])[0]
                slas.append({"sla_id": f"SLA-{len(slas)+1:03d}", "project_id": pid,
                             "month": f"{yy}-{mm:02d}",
                             "availability": round(rng.uniform(99.30, 99.99), 2),
                             "response_min": rng.randint(8, 45), "breach_count": breach,
                             "status": "达标" if breach == 0 else "轻微违约"})
    # 变更单 18 条
    reasons = ["客户新增数据源接入", "需求范围扩大（二期功能提前）", "合规要求补充审计日志",
               "性能指标上调（并发×2）", "部署环境由公有云改为信创私有云", "验收标准细化"]
    for p in rng.sample(plan["projects"], 18):
        changes.append({"change_id": f"CO-{len(changes)+1:03d}",
                        "project_id": f"PRJ-{plan['projects'].index(p)+1:04d}",
                        "reason": rng.choice(reasons),
                        "fee_delta": round(rng.uniform(-0.08, 0.22) * max(p["budget"], 100_000), 2),
                        "status": rng.choices(["已生效", "审批中", "已驳回"], [0.72, 0.22, 0.06])[0],
                        "date": ds(next_workday(rdate(rng, 2025, 6, 1, 480)))})
    return {"project": projects, "milestone": milestones, "sprint": sprints, "task": tasks,
            "bug": bugs, "test_case": cases, "test_run": runs, "deploy_record": deploys,
            "acceptance": accepts, "sla_record": slas, "change_order": changes}


# ================================================================ 批次 C：R0 研发层
def gen_r0():
    """model_version / experiment / dataset——自研模型演进，与 model_catalog、training_job 互证。"""
    rng = rng_for("R0")
    ds_rows = [
        ("DS-通用对话-中文", "通用对话", 1860, "v3.2", "2025-01-10", "自有采集+授权语料"),
        ("DS-通用对话-多轮", "通用对话", 940, "v2.0", "2025-03-18", "自有采集"),
        ("DS-代码补全-多语言", "代码", 620, "v1.4", "2025-02-06", "开源许可（Apache-2.0）"),
        ("DS-代码理解-仓库级", "代码", 380, "v1.1", "2025-08-22", "开源许可（MIT）"),
        ("DS-中文长文本-合同", "中文长文本", 210, "v2.3", "2025-04-09", "客户授权（脱敏）"),
        ("DS-中文长文本-财报", "中文长文本", 165, "v1.2", "2025-07-15", "公开披露文件"),
        ("DS-法律条文与判例", "专业领域", 96, "v4.0", "2025-05-20", "公开法规库"),
        ("DS-金融风控对话", "专业领域", 128, "v1.6", "2025-06-11", "客户授权（脱敏）"),
        ("DS-医疗问答-脱敏", "专业领域", 74, "v1.0", "2025-09-03", "客户授权（脱敏）"),
        ("DS-电网巡检图文", "多模态", 320, "v1.3", "2025-10-12", "客户授权"),
        ("DS-仓储货架图像", "多模态", 285, "v2.1", "2025-11-08", "客户授权"),
        ("DS-证件与活体", "多模态", 150, "v1.5", "2026-01-14", "客户授权（脱敏）"),
        ("DS-合同审查指令集", "指令数据", 42, "v1.8", "2025-08-05", "专家标注"),
        ("DS-客服多轮指令集", "指令数据", 58, "v2.2", "2025-12-19", "专家标注"),
        ("DS-合规偏好对（RLHF）", "偏好数据", 26, "v1.1", "2026-02-24", "专家标注"),
        ("DS-代码偏好对（DPO）", "偏好数据", 18, "v1.0", "2026-03-30", "内部评审"),
        ("DS-多语言翻译平行语料", "通用对话", 410, "v1.2", "2026-04-16", "开源许可（CC-BY-4.0）"),
        ("DS-语音转写-客服", "语音", 230, "v1.0", "2026-06-09", "客户授权（脱敏）"),
        ("DS-工艺质检缺陷库", "多模态", 92, "v1.1", "2026-07-21", "客户授权"),
        ("DS-政务问答知识库", "专业领域", 63, "v1.0", "2026-09-02", "公开政务信息"),
        ("DS-安全对齐红队集", "安全", 12, "v2.0", "2026-05-18", "内部构建"),
        ("DS-长上下文评测集", "评测", 8, "v1.3", "2026-08-27", "内部构建"),
        ("DS-合同审查评测集", "评测", 5, "v2.0", "2026-01-30", "专家标注"),
        ("DS-多模态评测集", "评测", 7, "v1.2", "2026-06-25", "内部构建"),
        ("DS-行业术语词典", "知识库", 3, "v5.1", "2025-12-01", "公开资料整理"),
    ]
    dataset = [{"dataset_id": f"DS-{i:03d}", "display": f"{r[0]}（DS-{i:03d}）", "dataset_name": r[0],
                "domain": r[1], "size_gb": r[2], "version": r[3], "created": r[4], "license": r[5],
                "status": "可用"} for i, r in enumerate(ds_rows, 1)]

    mv_def = [
        ("DeepMind-Lite", "v0.9", "2025-01-02", 32768, 71.5, 118, "已下线", "内测版本，2025-08 停用"),
        ("DeepMind-Lite", "v1.0", "2025-01-06", 32768, 74.2, 146, "已发布", "首个商用版本"),
        ("DeepMind-Lite", "v1.5", "2025-09-01", 32768, 79.4, 132, "已发布", "降价 25%，与目录价 v1.5 对齐"),
        ("DeepMind-Lite", "v1.6", "2026-07-01", 32768, 81.1, 121, "已发布", "长文本稳定性提升"),
        ("DeepMind-Lite", "v1.7", "2026-11-20", 32768, 83.6, 108, "研发中", "算法组在训，目标 12 月灰度"),
        ("DeepMind Pro", "v0.9", "2025-01-03", 131072, 78.9, 420, "已下线", "内部验证版本"),
        ("DeepMind Pro", "v1.0", "2025-01-08", 131072, 82.3, 512, "已发布", "旗舰版本首发"),
        ("DeepMind Pro", "v1.5", "2025-03-18", 131072, 84.1, 486, "已发布", "推理链路重构"),
        ("DeepMind Pro", "v1.6", "2025-09-01", 131072, 85.6, 455, "已发布", "降价与限流优化同步发布"),
        ("DeepMind Pro", "v2.0", "2026-05-01", 131072, 89.2, 398, "已发布", "架构升级，评测分 82→89（发布评审会）"),
        ("DeepMind Pro", "v2.1", "2026-10-01", 131072, 90.4, 372, "已发布", "上下文与工具调用增强"),
        ("DeepMind Pro", "v2.2", "2026-12-10", 131072, 91.0, 350, "研发中", "目标 2027Q1 发布"),
        ("Vision-Multimodal", "v0.8", "2025-01-04", 65536, 69.8, 96, "已下线", "早期多模态验证"),
        ("Vision-Multimodal", "v1.0", "2025-01-10", 65536, 76.4, 128, "已发布", "图文理解商用首发"),
        ("Vision-Multimodal", "v1.2", "2026-01-05", 65536, 83.2, 112, "已发布", "文档图表解析增强"),
        ("Vision-Multimodal", "v1.3", "2026-10-15", 65536, 85.7, 104, "研发中", "视频帧理解"),
        ("DeepMind Voice", "v1.0", "2026-06-01", 16384, 78.3, 88, "已发布", "语音入线首发"),
        ("DeepMind Voice", "v1.1", "2026-12-05", 16384, 80.1, 76, "研发中", "方言与噪声场景优化"),
    ]
    model_version = [{"model_name": r[0], "version": r[1], "release_date": r[2],
                      "context_window": r[3], "eval_score": r[4], "train_cost_wan": r[5],
                      "status": r[6], "display": f"{r[0]} {r[1]}（MV-{i:03d}）", "note": r[7]}
                     for i, r in enumerate(mv_def, 1)]

    eng = [r["name"] for r in EMPLOYEES if r["department"] in ("算法研究部", "平台研发部")]
    exp = []
    for i in range(60):
        mv = mv_def[i % len(mv_def)]
        model, ver = mv[0], mv[1]
        dset = dataset[i % len(dataset)]
        method = ["SFT", "RLHF", "DPO", "继续预训练", "SFT"][i % 5]
        base = round(rng.uniform(68, 88), 1)
        gain = round(rng.uniform(0.4, 4.6), 1)
        begin = date(2025, 2, 1) + timedelta(days=(i * 11) % 640)
        exp.append({"exp_id": f"EXP-{i+1:03d}", "model_name": model, "target_version": ver,
                    "dataset_name": dset["dataset_name"], "method": method,
                    "metric_name": "eval_score", "baseline": base, "result": round(base + gain, 1),
                    "conclusion": "采纳" if gain >= 1.0 else "不采纳（收益不足）",
                    "started": ds(begin), "finished": ds(min(begin + timedelta(days=rng.randint(6, 45)), END_DAY)),
                    "engineer_name": eng[i % len(eng)]})
    return {"model_version": model_version, "experiment": exp, "dataset": dataset}


# ================================================================ 批次 C：C0 公司层
OTHER_CUSTS = ["麦穗农业科技", "云梯教育科技", "枫桥律师事务所", "环宇质检集团",
               "东津港务集团", "汉德重工", "惠买电商", "伟立机器人"]
OTHER_W = [0.18, 0.16, 0.14, 0.13, 0.11, 0.10, 0.09, 0.09]
LEVEL_BASE = {"M1": 13_000, "M2": 17_000, "M3": 22_000, "M4": 28_000, "M5": 35_000,
              "M6": 45_000, "M7": 55_000, "M9": 110_000}
DEPT_FACTOR = {"算法研究部": 1.10, "平台研发部": 1.05, "销售部": 1.00, "售前方案部": 1.00,
               "交付一部": 0.98, "交付二部": 0.98, "产品部": 1.00, "总经办": 1.05,
               "市场部": 0.95, "客户成功部": 0.95, "人事行政部": 0.90, "财务部": 0.92}
COST_CENTERS = ["人力成本", "GPU机房成本", "研发投入", "市场费用", "行政费用", "交付外包",
                "折旧摊销", "税费及附加", "财务费用", "所得税费用"]


def gen_salary():
    """salary_record + attendance_monthly：月度全量，sensitive 仅高管。"""
    rng = rng_for("C0:salary")
    salary, att = [], []
    for e in EMPLOYEES:
        hire = e["hire_date"][:7]
        leave = e["leave_date"][:7] if e["leave_date"] else "2026-11"
        base0 = LEVEL_BASE.get(e["level"], 22_000) * DEPT_FACTOR.get(e["department"], 1.0)
        for (y, m) in MONTHS[:23]:
            mo = f"{y}-{m:02d}"
            if mo < hire or mo > leave:
                continue
            base = round(base0 * (1 + 0.004 * ((y - 2025) * 12 + m - 1)), 2)     # 年度调薪
            bonus = round(base * rng.uniform(0.05, 0.28), 2)
            ins = round(base * 0.30, 2)
            total = round(base + bonus + ins, 2)
            salary.append({"employee_id": e["employee_id"], "name": e["name"],
                           "department": e["department"], "month": mo, "base_salary": base,
                           "performance_bonus": bonus, "social_insurance": ins, "total_cost": total,
                           "sensitive": "1" if e["level"] == "M9" else "0"})
            sprint = 1 if y == 2026 and m in (3, 4, 5, 6, 9, 10) else 0
            work_days = 21 if m in (2,) else 22
            att.append({"employee_id": e["employee_id"], "name": e["name"], "month": mo,
                        "work_days": work_days, "late_count": rng.choices([0, 1, 2, 3], [0.55, 0.28, 0.13, 0.04])[0],
                        "leave_days": rng.choices([0, 1, 2, 3], [0.62, 0.24, 0.10, 0.04])[0],
                        "overtime_hours": round(rng.uniform(6, 26) + (10 if sprint else 0), 1),
                        "absent_days": rng.choices([0, 0, 0, 1], [0.9, 0.06, 0.03, 0.01])[0]})
    return salary, att


def gen_company(api_bills, gpu, agent_bills, recog):
    """revenue_monthly / revenue_detail / cost_record / budget / salary / attendance / satisfaction。"""
    rng = rng_for("C0:revenue")
    t2c = {t["tenant_id"]: t["customer_name"] for t in TENANTS}
    api = defaultdict(float)
    gpuc = defaultdict(float)
    agc = defaultdict(float)
    solc = defaultdict(float)
    for b in api_bills:
        api[(b["month"], t2c.get(b["tenant_id"], ""))] += float(b["amount"])
    for r in gpu["usage"]:
        if r["date"][:7] <= "2026-11":
            gpuc[(r["date"][:7], r["customer_name"])] += float(r["amount"])
    for b in agent_bills:
        agc[(b["month"], b["customer_name"])] += float(b["amount"])
    for r in recog:
        solc[(r["month"], r["customer_name"])] += float(r["amount"])

    def msum(dd, mo):
        return sum(v for (k, c), v in dd.items() if k == mo and c)

    other = {}
    for (y, m) in MONTHS[:23]:
        mo = f"{y}-{m:02d}"
        resid = rev_target(y, m) - (msum(api, mo) + msum(gpuc, mo) + msum(agc, mo) + msum(solc, mo))
        for c, w in zip(OTHER_CUSTS, OTHER_W):
            other[(mo, c)] = round(resid * w, 2)

    detail = []
    for dd, line in [(api, "大模型API"), (gpuc, "GPU算力"), (agc, "Agent平台"),
                     (solc, "解决方案"), (other, "其他")]:
        for (mo, c), amt in sorted(dd.items()):
            if not c or amt <= 0:
                continue
            detail.append({"month": mo, "customer_name": c, "business_line": line,
                           "amount": round(amt, 2)})

    gpu_cost_m = defaultdict(float)
    for r in gpu["cost"]:
        gpu_cost_m[r["month"]] += float(r["total_cost"])
    salary, att = gen_salary()
    sal_m = defaultdict(float)
    sal_dept_q = defaultdict(float)
    for r in salary:
        sal_m[r["month"]] += r["total_cost"]
        q = f"{r['month'][:4]}Q{(int(r['month'][5:]) - 1) // 3 + 1}"
        sal_dept_q[(q, r["department"])] += r["total_cost"]

    rev_rows, rev_month = [], {}
    line_rev = defaultdict(float)
    for r in detail:
        line_rev[(r["month"], r["business_line"])] += r["amount"]
    for (y, m) in MONTHS[:23]:
        mo = f"{y}-{m:02d}"
        rev_total = round(rev_target(y, m), 2)
        rev_month[mo] = rev_total
        margins = {"大模型API": rng.uniform(0.62, 0.76), "Agent平台": rng.uniform(0.56, 0.70),
                   "解决方案": rng.uniform(0.22, 0.33), "其他": rng.uniform(0.26, 0.40)}
        tot_cost = 0.0
        for ln in ["大模型API", "GPU算力", "Agent平台", "解决方案", "其他"]:
            rev = round(line_rev.get((mo, ln), 0.0), 2)
            if ln == "GPU算力":
                cost = round(gpu_cost_m.get(mo, 0.0), 2)
            else:
                cost = round(rev * (1 - margins[ln]), 2)
            profit = round(rev - cost, 2)
            gm = round(profit / rev, 4) if rev else 0.0
            tot_cost += cost
            rev_rows.append({"month": mo, "business_line": ln,
                             "display": f"{ln}·{mo}（REV-{len(rev_rows)+1:04d}）",
                             "revenue": rev, "direct_cost": cost, "gross_profit": profit,
                             "gross_margin": gm})
        tot_rev = round(sum(r["revenue"] for r in rev_rows[-5:]), 2)
        rev_rows.append({"month": mo, "business_line": "合计",
                         "display": f"合计·{mo}（REV-{len(rev_rows)+1:04d}）",
                         "revenue": tot_rev, "direct_cost": round(tot_cost, 2),
                         "gross_profit": round(tot_rev - tot_cost, 2),
                         "gross_margin": round((tot_rev - tot_cost) / tot_rev, 4) if tot_rev else 0.0})

    # cost_record：6 个成本中心
    cost_rows = []
    for (y, m) in MONTHS[:23]:
        mo = f"{y}-{m:02d}"
        rev = rev_month[mo]
        vals = {
            "人力成本": round(sal_m.get(mo, 0.0), 2),
            "GPU机房成本": round(gpu_cost_m.get(mo, 0.0), 2),
            "研发投入": round(rev * (0.10 if y == 2026 else 0.07), 2),
            "市场费用": round(rev * (0.10 if (y == 2026 and m in (7, 8, 9)) else 0.07), 2),
            "行政费用": round(rev * 0.035, 2),
            "交付外包": round(rev * 0.04, 2),
        }
        # 税金/折旧/财务费用/所得税：支撑净利口径（所得税按利润总额 15%）
        vals["折旧摊销"] = round(rev * 0.022, 2)
        vals["税费及附加"] = round(rev * 0.009, 2)
        vals["财务费用"] = round(rev * 0.004, 2)
        _pbt = rev - sum(vals.values())
        vals["所得税费用"] = round(max(0.0, _pbt * 0.15), 2)
        for i, cc in enumerate(COST_CENTERS, 1):
            cost_rows.append({"month": mo, "cost_center": cc, "display": f"{cc}（CC-{i:02d}）",
                              "amount": vals[cc],
                              "note": "人力=Σsalary_record" if cc == "人力成本"
                              else ("=Σgpu_cost_month" if cc == "GPU机房成本" else "")})

    # budget：季度×部门（市场部 2026Q3 超支 115%）
    depts = ["总经办", "产品部", "平台研发部", "算法研究部", "售前方案部", "销售部",
             "市场部", "客户成功部", "人事行政部", "财务部", "交付一部", "交付二部"]
    budget_rows = []
    quarters = [f"{y}Q{q}" for y in (2025, 2026) for q in (1, 2, 3, 4)]
    for q in quarters:
        qy, qq = int(q[:4]), int(q[5:])
        rev_q = sum(rev_month[f"{y}-{m:02d}"] for y in (qy,) for m in range(3 * qq - 2, 3 * qq + 1) if f"{y}-{m:02d}" in rev_month)
        for d in depts:
            actual = sal_dept_q.get((q, d), 0.0)
            if d in ("平台研发部", "算法研究部", "产品部"):
                actual += rev_q * 0.10 * (0.5 if d == "产品部" else 0.25)
            elif d == "市场部":
                actual += rev_q * (0.10 if (qy == 2026 and qq == 3) else 0.07)
            elif d in ("人事行政部", "财务部"):
                actual += rev_q * 0.0175
            elif d == "销售部":
                actual += rev_q * 0.03
            actual = round(actual, 2)
            if qy == 2026 and qq == 3 and d == "市场部":
                budget = round(actual / 1.15, 2)                 # 使用率 115%：预算超支剧情
            else:
                budget = round(actual * rng.uniform(0.95, 1.42), 2)   # 使用率 70%~105%，少数超支
            budget_rows.append({"quarter": q, "department": d, "budget_amount": budget,
                                "actual_amount": actual,
                                "usage_rate": round(actual / budget, 4) if budget else 0,
                                "status": "超支" if actual > budget else "正常"})

    # customer_satisfaction：10 家 × 8 季度
    sat_custs = KA5 + GROWTH[:5]
    fb = ["响应及时，模型效果稳定，续约意愿强", "交付周期略长，但质量达标",
          "限流事件影响了业务峰值，希望扩容", "价格有压力，对比竞品后仍在评估",
          "客户成功团队响应快，问题闭环及时", "定制需求排期长，期望更灵活"]
    sat = []
    for i, c in enumerate(sat_custs, 1):
        base = rng.randint(38, 62)
        for qi, q in enumerate(quarters):
            nps = max(5, min(85, base + qi * 3 + rng.randint(-9, 9)))
            sat.append({"survey_id": f"CS-{len(sat)+1:03d}", "customer_name": c,
                        "display": f"{c}·NPS_{q}（CS-{len(sat)+1:03d}）", "quarter": q,
                        "nps": nps, "feedback": fb[(i + qi) % len(fb)],
                        "status": "有效"})
    return {"revenue_monthly": rev_rows, "revenue_detail": detail, "cost_record": cost_rows,
            "budget": budget_rows, "salary_record": salary, "attendance_monthly": att,
            "customer_satisfaction": sat}


# ---------------------------------------------------------------- 主流程
def normalize_subscriptions(subs: list[dict]) -> None:
    """同一客户多份生效订阅时，旧订阅在续订日起止（避免时间重叠）"""
    by = defaultdict(list)
    for s in subs:
        by[s["customer_name"]].append(s)
    for lst in by.values():
        act = sorted([s for s in lst if s["status"] == "生效"], key=lambda s: s["start_date"])
        for a, b in zip(act, act[1:]):
            if a["end_date"] >= b["start_date"]:
                a["end_date"] = ds(date.fromisoformat(b["start_date"]) - timedelta(days=1))
                a["status"] = "到期"


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    import argparse
    ap = argparse.ArgumentParser(description="新数据生成器（批次 A/B/C）")
    ap.add_argument("--table", help="只重写指定表，逗号分隔（如 project,task）")
    ap.add_argument("--resume", action="store_true", help="跳过已存在的表，只补缺失")
    args = ap.parse_args()
    global _ONLY, _RESUME
    _ONLY = {x.strip() for x in args.table.split(",")} if args.table else None
    _RESUME = args.resume
    counts = {}
    dep_rows, team_rows = gen_org()
    product_rows = gen_products()
    lead_rows, fu_rows = gen_leads_followups()
    sol_plan = plan_solution()
    contracts, orders = gen_contracts_orders(sol_plan)
    comp_rows = gen_competition()
    asset_rows = gen_assets()
    usage, bills = gen_usage_and_billing()
    incidents = gen_incidents()
    perf, health = gen_perf_health()
    gpu = gen_gpu()
    agent_subs, agent_seats, agent_apps, agent_ops, cdt = gen_agent(usage)
    normalize_subscriptions(agent_subs)
    _sub_end = {s["subscription_id"]: s["end_date"][:7] for s in agent_subs}
    agent_seats = [r for r in agent_seats if r["month"] <= _sub_end.get(r["subscription_id"], "9999-12")]
    app_usage, agent_bills, agent_dev = gen_agent_usage(agent_subs, agent_apps, agent_ops, cdt)
    l4 = gen_solution(sol_plan, contracts)
    r0 = gen_r0()
    c0 = gen_company(bills, gpu, agent_bills, sol_plan["recog"])
    invoices, receipts, refunds = gen_finance_docs(orders, c0["revenue_detail"])

    # ---------------- 看板补数①：项目成本分摊（按月把解决方案分线 direct_cost 摊到在建项目）
    _sol_cost = {r["month"]: float(r["direct_cost"]) for r in c0["revenue_monthly"]
                 if r["business_line"] == "解决方案"}
    _active_proj = [p for p in l4["project"] if p["status"] != "已终止"]
    project_costs = []
    for (y, m) in MONTHS[:23]:
        mo = f"{y}-{m:02d}"
        _act = [p for p in _active_proj if p["start"][:7] <= mo <= (p["actual_end"] or p["planned_end"])[:7]]
        if not _act or mo not in _sol_cost:
            continue
        _w = {p["project_id"]: max(1.0, float(p["budget"]))
              * rng_for(f"pcost:{p['project_id']}:{mo}").uniform(0.88, 1.15) for p in _act}
        _tw = sum(_w.values())
        _acc = 0.0
        for i, p in enumerate(_act):
            amt = round(_sol_cost[mo] * _w[p["project_id"]] / _tw, 2)
            if i == len(_act) - 1:
                amt = round(_sol_cost[mo] - _acc, 2)
            _acc += amt
            project_costs.append({"month": mo, "project_id": p["project_id"],
                                  "display": f"{p['customer_name']}·{p['project_id']}（{mo}）",
                                  "cost_type": "交付直接成本", "amount": amt,
                                  "note": "= 解决方案分线 direct_cost × 项目预算权重"})

    # ---------------- 看板补数②：销售佣金（按订单，结算月取该订单最早回款月）
    cmap = {c["contract_id"]: c for c in contracts}
    inv_ord = {r["invoice_id"]: r["order_id"] for r in invoices}
    first_pay = {}
    for r in receipts:
        oid = inv_ord.get(r["invoice_id"])
        if oid and (oid not in first_pay or r["received"] < first_pay[oid]):
            first_pay[oid] = r["received"]
    rate_by = {"大模型API": 0.020, "GPU算力": 0.012, "解决方案": 0.025, "Agent平台": 0.030, "其他": 0.020}
    commissions = []
    for i, o in enumerate(orders, 1):
        base = float(o["amount"])
        pay = first_pay.get(o["order_id"], "")
        commissions.append({"commission_id": f"COM-{i:04d}",
                            "display": f"{o['customer_name']}·销售佣金（COM-{i:04d}）",
                            "order_id": o["order_id"], "customer_name": o["customer_name"],
                            "sales": cmap.get(o["contract_id"], {}).get("owner", ""),
                            "base_amount": base, "rate": rate_by.get(o["product_line"], 0.02),
                            "amount": round(base * rate_by.get(o["product_line"], 0.02), 2),
                            "settled_month": pay[:7], "status": "已结算" if pay else "待结算"})

    # ---------------- 看板补数③：采购申请 / 培训记录
    prng = rng_for("S0:purchase")
    _items = [("GPU 服务器 A800 整机", "固定资产", 980_000), ("推理服务器整机", "固定资产", 260_000),
              ("办公笔记本", "固定资产", 12_000), ("显示器", "低值易耗", 1_800),
              ("机房精密空调", "固定资产", 180_000), ("工位桌椅", "低值易耗", 3_200),
              ("模型评测服务", "服务", 60_000), ("团建费用", "费用", 15_000),
              ("招聘服务费", "服务", 28_000), ("云资源预付费", "服务", 120_000)]
    _staff = [e for e in EMPLOYEES if not e["leave_date"] and e["hire_date"] <= "2026-06-30"]
    _heads = [e["name"] for e in EMPLOYEES if "总监" in e["position"] or e["department"] == "财务部"]
    purchases = []
    for i in range(120):
        e = _staff[prng.randrange(len(_staff))]
        it, cat, base = _items[prng.randrange(len(_items))]
        sub = next_workday(rdate(prng, 2025, 1, 6, 660))
        if sub < date.fromisoformat(e["hire_date"]):        # 申请人须已入职
            sub = next_workday(date.fromisoformat(e["hire_date"]) + timedelta(days=7))
        st = prng.choices(["已通过", "已到货", "审批中", "已驳回"], [0.34, 0.39, 0.20, 0.07])[0]
        purchases.append({"request_id": f"PR-{i+1:04d}", "display": f"{it}（PR-{i+1:04d}）",
                          "applicant": e["name"], "department": e["department"], "item": it, "category": cat,
                          "amount": round(base * prng.uniform(0.85, 1.25), 2), "submit_date": ds(sub),
                          "status": st, "approver": _heads[prng.randrange(len(_heads))],
                          "approved_date": ds(next_workday(sub + timedelta(days=prng.randint(2, 12))))
                          if st in ("已通过", "已到货") else ""})

    trng = rng_for("S0:training")
    _courses = [("AI 基础与提示工程", "技术", 8), ("数据安全与合规", "合规", 4),
                ("大模型微调实战", "技术", 16), ("客户沟通与谈判", "通用", 6),
                ("项目管理实战", "管理", 12), ("GPU 运维与故障排查", "技术", 10),
                ("新员工入职培训", "通用", 6)]
    trainings = []
    for i in range(300):
        e = EMPLOYEES[trng.randrange(len(EMPLOYEES))]
        cname, ccat, hrs = _courses[trng.randrange(len(_courses))]
        lo = date.fromisoformat(e["hire_date"])
        hi = min(date.fromisoformat(e["leave_date"]) if e["leave_date"] else END_DAY, END_DAY)
        span = max(1, (hi - lo).days)
        td = min(lo + timedelta(days=trng.randint(0, span)), hi)
        st = trng.choices(["已完成", "进行中"], [0.9, 0.1])[0]
        trainings.append({"record_id": f"TRN-{i+1:04d}", "display": f"{e['name']}·{cname}（TRN-{i+1:04d}）",
                          "employee_id": e["employee_id"], "employee_name": e["name"],
                          "course": cname, "category": ccat, "hours": hrs,
                          "score": trng.randint(62, 100) if st == "已完成" else "",
                          "date": ds(td), "status": st})

    # ---------------- 看板补数④：报销单（员工垫付费用流）
    erng = rng_for("S0:expense")
    _etypes = [("差旅费", 800, 9000), ("业务招待费", 300, 6000), ("市内交通费", 60, 1200),
               ("办公费", 100, 3000), ("通讯费", 80, 600), ("培训费", 500, 8000)]
    expenses = []
    for i in range(420):
        e = _staff[erng.randrange(len(_staff))]
        tn, lo, hi = _etypes[erng.randrange(len(_etypes))]
        sub = next_workday(rdate(erng, 2025, 1, 8, 640))
        if sub < date.fromisoformat(e["hire_date"]):        # 报销人须已入职
            sub = next_workday(date.fromisoformat(e["hire_date"]) + timedelta(days=7))
        st = erng.choices(["已打款", "已通过", "审批中", "已驳回"], [0.72, 0.10, 0.12, 0.06])[0]
        ap = next_workday(sub + timedelta(days=erng.randint(1, 6))) if st != "审批中" else None
        paid = next_workday(ap + timedelta(days=erng.randint(1, 12))) if (ap and st == "已打款") else None
        expenses.append({"claim_id": f"EXP-{i+1:04d}", "display": f"{e['name']}·{tn}（EXP-{i+1:04d}）",
                         "applicant": e["name"], "department": e["department"], "type": tn,
                         "amount": round(erng.uniform(lo, hi), 2), "invoice_count": erng.randint(1, 4),
                         "submit_date": ds(sub), "approved_date": ds(ap) if ap else "",
                         "paid_date": ds(paid) if paid else "", "status": st,
                         "approver": _heads[erng.randrange(len(_heads))]})

    # ---------------- 看板补数⑤：资金流水（单账户，逐笔含余额）
    cash_tx = []

    def _tx(dt: str, cat: str, cp: str, amt: float, ref: str = "", note: str = ""):
        cash_tx.append({"date": dt, "category": cat, "counterparty": cp,
                        "amount": round(amt, 2), "ref_id": ref, "note": note})

    for (y, m) in MONTHS[:23]:
        mo = f"{y}-{m:02d}"
        mdays = [d for d in ALL_DAYS if d.year == y and d.month == m]
        last = ds(mdays[-1])
        inflow = sum(float(r["amount"]) for r in receipts if r["received"][:7] == mo)
        if inflow > 0:
            _tx(last, "客户回款", "多家客户汇总", inflow, note=f"{mo} 回款合计")
        for cc, cat, cp in [("人力成本", "薪酬发放", "员工薪酬"), ("GPU机房成本", "机房与算力", "机房/电力/带宽"),
                            ("交付外包", "供应商付款", "交付外包供应商"), ("税费及附加", "税费缴纳", "税务局"),
                            ("所得税费用", "税费缴纳", "税务局"), ("行政费用", "房租与办公", "物业/房东"),
                            ("市场费用", "市场投放", "媒体/活动供应商")]:
            amt = next((float(r["amount"]) for r in c0["cost_record"]
                        if r["month"] == mo and r["cost_center"] == cc), 0.0)
            if amt > 0:
                _tx(last, cat, cp, amt, note=f"{mo} {cc}")
        _tx(last, "利息收入", "招商银行", round(15000 + 300 * (y - 2025) * 12, 2), note=f"{mo} 活期利息")
    _d12 = sum(float(r["amount"]) for r in receipts if r["received"][:7] == "2026-12")
    if _d12 > 0:
        _tx(ds(END_DAY), "客户回款", "多家客户汇总", _d12, note="2026-12 回款合计（在途）")
    _tx("2025-03-17", "股东投入", "A 轮投资人", 50_000_000, note="A 轮融资到账")
    _tx("2026-06-16", "股东投入", "B 轮领投方", 80_000_000, note="B 轮融资到账")
    for r in purchases:
        if r["status"] == "已到货":
            _tx(r["approved_date"], "采购付款", r["item"], float(r["amount"]), r["request_id"], "采购到货付款")
    _paid_by_mo = defaultdict(float)
    for r in expenses:
        if r["status"] == "已打款":
            _paid_by_mo[r["paid_date"][:7]] += float(r["amount"])
    for mo, amt in _paid_by_mo.items():
        _tx(f"{mo}-28" if mo != "2026-11" else "2026-11-28", "报销打款", "员工垫付报销", amt, note=f"{mo} 报销打款合计")
    cash_tx.sort(key=lambda x: (x["date"], x["category"]))
    bal = 15_000_000.0
    for i, r in enumerate(cash_tx, 1):
        sign = -1 if r["category"] in ("薪酬发放", "机房与算力", "供应商付款", "税费缴纳",
                                       "房租与办公", "市场投放", "采购付款", "报销打款") else 1
        bal += sign * r["amount"]
        r.update({"txn_id": f"CF-{i:04d}", "display": f"{r['category']}·{r['counterparty']}（CF-{i:04d}）",
                  "direction": "收入" if sign > 0 else "支出", "account": "基本户（招商银行 6225****8891）",
                  "balance": round(bal, 2)})




    # ---------------- 一致性回填（审计修正）
    lost_names = {r["name"] for r in CUSTOMERS if r["cooperation_status"] == "流失"}
    for t in TENANTS:                                # 流失客户的租户状态同步
        if t["customer_name"] in lost_names:
            t["status"] = "已到期"
    # 验收闭环：已验收项目的任务/里程碑不得再滞留未完成
    _acc = {p["project_id"]: p for p in l4["project"] if p["status"] == "已验收"}
    for t in l4["task"]:
        p = _acc.get(t["project_id"])
        if p and t["status"] in ("进行中", "待办"):
            t["status"] = "已完成"
            t["finished"] = max(t["created"], min(p["actual_end"], ds(END_DAY)))
    for m in l4["milestone"]:
        p = _acc.get(m["project_id"])
        if p and m["status"] in ("未开始", "进行中"):
            act = max(p["start"], min(m["plan_date"], p["actual_end"]))
            m["status"], m["plan_date"], m["actual_date"], m["delay_days"] = "已完成", act, act, 0
    # 客户首合同日不得晚于任何一份合同签署日
    _min_sign = {}
    for c in contracts:
        _min_sign[c["customer_name"]] = min(_min_sign.get(c["customer_name"], c["sign_date"]), c["sign_date"])
    for r in CUSTOMERS:
        if r["name"] in _min_sign and r["first_contract_date"] > _min_sign[r["name"]]:
            r["first_contract_date"] = _min_sign[r["name"]]
    # 交付合同有效期需覆盖项目计划完成日（含 30 天验收缓冲），避免"合同到期项目仍在交付"
    _pmap = {p["contract_id"]: p for p in l4["project"]}
    for c in contracts:
        _p = _pmap.get(c["contract_id"])
        if _p and c["type"] == "交付":
            _need = ds(date.fromisoformat(_p["planned_end"]) + timedelta(days=30))
            if c["expiry_date"] < _need:
                c["expiry_date"] = _need
    active_cids = {p["contract_id"] for p in l4["project"]
                   if p["status"] in ("交付中", "验收中", "立项")}
    for c in contracts:                              # 合同到期状态同步（有在建/验收中项目除外）
        if (c["status"] in ("执行中", "生效") and c["expiry_date"] < ds(END_DAY)
                and c["contract_id"] not in active_cids):
            c["status"] = "已到期"

    counts["customer"] = write_csv("S0_主数据", "customer", list(CUSTOMERS[0].keys()), CUSTOMERS)
    counts["lead"] = write_csv("S0_主数据", "lead", ["lead_id", "display", "name", "source", "intent_level", "est_scale",
                                                      "region", "owner", "stage", "converted_customer_id",
                                                      "won_date", "created"], lead_rows)
    counts["customer_service_rel"] = write_csv("S0_主数据", "customer_service_rel", ["customer_name", "service_name", "business_line", "start", "status", "owner"], SERVICE_REL)
    counts["customer_followup"] = write_csv("S0_主数据", "customer_followup", ["followup_id", "target_name", "date", "type", "summary", "next_action", "owner"], fu_rows)
    for c in contracts:                              # 合同扫描件 1:1 附件（与 gen_contract_scans 同名规则）
        c["scan_file"] = (f"合同扫描件/合同扫描件_{c['contract_id']}_{c['customer_name']}_{c['type']}.pdf")
    counts["contract"] = write_csv("S0_主数据", "contract", ["contract_id", "display", "customer_name", "type", "product_line", "total_amount", "sign_date", "start_date", "expiry_date", "status", "owner", "scan_file"], contracts)
    counts["order"] = write_csv("S0_主数据", "order", ["order_id", "display", "contract_id", "customer_name", "amount", "order_date", "status", "product_line"], orders)
    counts["invoice"] = write_csv("S0_主数据", "invoice", ["invoice_id", "display", "order_id", "source", "billing_stage", "customer_name", "amount", "issued", "status"], invoices)
    counts["receipt"] = write_csv("S0_主数据", "receipt", ["receipt_id", "display", "invoice_id", "customer_name", "amount", "received", "installment", "days_late", "status"], receipts)
    counts["refund"] = write_csv("S0_主数据", "refund", ["refund_id", "customer_name", "amount", "reason", "refund_date", "status"], refunds)
    counts["competition_intel"] = write_csv("S0_主数据", "competition_intel", ["intel_id", "competitor", "deal_customer", "our_product", "result", "price_vs_competitor", "deal_date", "notes"], comp_rows)
    counts["asset"] = write_csv("S0_主数据", "asset", ["asset_id", "display", "name", "category", "model",
                                                       "owner_name", "department", "purchase_date",
                                                       "quantity", "unit_price", "status",
                                                       "cluster_id", "usage_type"], asset_rows)
    counts["employee"] = write_csv("S0_主数据", "employee", list(EMPLOYEES[0].keys()), EMPLOYEES)
    counts["department"] = write_csv("S0_主数据", "department", ["department_id", "display", "name", "head", "founded", "headcount"], dep_rows)
    counts["team"] = write_csv("S0_主数据", "team", ["team_id", "display", "name", "department"], team_rows)
    counts["product_line"] = write_csv("S0_主数据", "product_line", ["product_line_id", "display", "name"], [r for r in product_rows if r.get("product_line_id")])
    counts["product"] = write_csv("S0_主数据", "product", ["product_id", "display", "name", "product_line", "business_line"], [r for r in product_rows if r.get("product_id")])

    counts["model_catalog"] = write_csv("L1_大模型API平台", "model_catalog",
                                        ["model_name", "version", "effective_from", "effective_to", "context_window", "price_input_per_1m", "price_output_per_1m", "status"],
                                        [{"model_name": r[0], "version": r[1], "effective_from": r[2], "effective_to": r[3] or "",
                                          "context_window": r[4], "price_input_per_1m": r[5], "price_output_per_1m": r[6],
                                          "status": "已发布"} for r in PRICE_ROWS])
    counts["api_tenant"] = write_csv("L1_大模型API平台", "api_tenant",
                                     ["tenant_id", "display", "customer_name", "tier", "billing_mode", "quota_tps", "access_date", "status"],
                                     [{k: v for k, v in t.items() if k not in ("daily_base", "models")} for t in TENANTS])
    _lost_tn = {t["tenant_id"]: LOST_DATES[t["customer_name"]] for t in TENANTS if t["customer_name"] in LOST_DATES}
    for k in KEYS:                                   # 流失客户密钥随租户一并吊销
        if k["tenant_id"] in _lost_tn and k["status"] == "启用":
            k["status"], k["revoked"] = "已吊销", _lost_tn[k["tenant_id"]]
    counts["api_key"] = write_csv("L1_大模型API平台", "api_key", ["key_id", "tenant_id", "env", "created", "revoked", "status"], KEYS)
    counts["quota_plan"] = write_csv("L1_大模型API平台", "quota_plan", ["plan_id", "tenant_id", "model_name", "billing_mode", "monthly_token_quota", "annual_fee", "overage_unit_price", "discount"], PLANS)
    counts["api_usage_daily"] = write_csv("L1_大模型API平台", "api_usage_daily",
                                          ["date", "tenant_id", "model_name", "requests", "tokens_in", "tokens_out", "cache_hit_rate", "error_count", "p50_latency_ms", "p95_latency_ms", "billing_mode", "billed_amount"], usage)
    counts["api_billing_month"] = write_csv("L1_大模型API平台", "api_billing_month",
                                            ["month", "tenant_id", "display", "model_name", "base_amount", "overage_amount", "discount_amount", "amount", "status"], bills)
    counts["api_incident"] = write_csv("L1_大模型API平台", "api_incident",
                                       ["incident_id", "date", "tenant_id", "display", "model_name", "type", "duration_min", "affected_requests", "compensation", "root_cause", "status"], incidents)
    counts["model_perf_month"] = write_csv("L1_大模型API平台", "model_perf_month",
                                           ["month", "model_name", "avg_p95_latency", "error_rate", "eval_score", "uptime", "status"], perf)
    health[:] = [h for h in health if not (h["tenant_id"] in _lost_tn and h["month"] > _lost_tn[h["tenant_id"]][:7])]
    counts["customer_health"] = write_csv("L1_大模型API平台", "customer_health",
                                          ["month", "tenant_id", "display", "active_days", "tokens_trend", "risk", "risk_reason"], health)

    counts["gpu_cluster"] = write_csv("L2_GPU算力", "gpu_cluster",
                                      ["cluster_id", "display", "region", "gpu_model", "total_cards",
                                       "unit_price_per_card_hour", "online_date", "power_kw_per_card", "status"],
                                      gpu["cluster"])
    counts["gpu_order"] = write_csv("L2_GPU算力", "gpu_order",
                                    ["order_id", "display", "cluster_id", "customer_name", "service_name", "gpu_model",
                                     "cards", "unit_price_per_card_hour", "billing_mode", "start_date", "end_date",
                                     "amount", "status"], gpu["order"])
    counts["gpu_usage_daily"] = write_csv("L2_GPU算力", "gpu_usage_daily",
                                          ["date", "order_id", "cluster_id", "customer_name", "gpu_model", "cards",
                                           "card_hours", "utilized_hours", "idle_hours", "utilization_rate", "amount"],
                                          gpu["usage"])
    counts["gpu_revenue_month"] = write_csv("L2_GPU算力", "gpu_revenue_month",
                                            ["month", "cluster_id", "display", "orders_count", "card_hours",
                                             "utilized_hours", "utilization_rate", "revenue"], gpu["revenue"])
    counts["gpu_cost_month"] = write_csv("L2_GPU算力", "gpu_cost_month",
                                         ["month", "cluster_id", "display", "utilized_hours", "electricity_cost",
                                          "maintenance_cost", "rack_cost", "depreciation_cost", "total_cost",
                                          "revenue", "gross_margin"], gpu["cost"])
    counts["hardware_failure"] = write_csv("L2_GPU算力", "hardware_failure",
                                           ["failure_id", "date", "cluster_id", "display", "gpu_model",
                                            "affected_cards", "downtime_hours", "type", "root_cause", "action",
                                            "affected_orders", "status"], gpu["failure"])
    counts["training_job"] = write_csv("L2_GPU算力", "training_job",
                                       ["job_id", "display", "customer_name", "cluster_id", "gpu_model", "cards",
                                        "started", "finished", "duration_hours", "tokens_trained_b", "cost",
                                        "status", "note"], gpu["job"])

    tpl_rows = [{"template_id": t[0], "display": f"{t[1]}（{t[0]}）", "name": t[1], "category": t[2],
                 "llm_model": t[3], "avg_tokens_per_run": t[4],
                 "publish_date": ds(date(2025, 1, 1) + timedelta(days=i * 21)), "status": "已发布"}
                for i, t in enumerate(AGENT_TEMPLATES)]
    counts["agent_template"] = write_csv("L3_Agent平台", "agent_template",
                                         ["template_id", "display", "name", "category", "llm_model",
                                          "avg_tokens_per_run", "publish_date", "status"], tpl_rows)
    counts["subscription"] = write_csv("L3_Agent平台", "subscription",
                                       ["subscription_id", "display", "customer_name", "plan", "seats",
                                        "seat_unit_price", "annual_fee", "start_date", "end_date",
                                        "included_runs_month", "status"], agent_subs)
    counts["agent_app"] = write_csv("L3_Agent平台", "agent_app",
                                    ["app_id", "display", "customer_name", "template_id", "template_name",
                                     "subscription_id", "model_source", "version", "created", "published",
                                     "offline", "status", "seats_used"], agent_apps)
    counts["seat_usage_month"] = write_csv("L3_Agent平台", "seat_usage_month",
                                           ["month", "subscription_id", "display", "customer_name", "seats_total",
                                            "seats_active", "active_rate", "amount"], agent_seats)
    counts["app_usage_daily"] = write_csv("L3_Agent平台", "app_usage_daily",
                                          ["date", "app_id", "customer_name", "runs", "llm_tokens", "success_runs",
                                           "error_runs", "success_rate", "avg_latency_ms"], app_usage)
    counts["agentops_monitor"] = write_csv("L3_Agent平台", "agentops_monitor",
                                           ["monitor_id", "display", "customer_name", "month", "apps_monitored",
                                            "alerts", "mttr_min", "sla_uptime", "fee_month", "status"], agent_ops)
    counts["agent_billing_month"] = write_csv("L3_Agent平台", "agent_billing_month",
                                              ["month", "customer_name", "display", "subscription_amount",
                                               "seat_amount", "overage_amount", "ops_amount", "amount", "status"],
                                              agent_bills)

    # ---------------- 批次 C：L4 行业解决方案（11 张）
    counts["project"] = write_csv("L4_行业解决方案", "project",
                                  ["project_id", "display", "customer_name", "product_name", "contract_id",
                                   "start", "planned_end", "actual_end", "status", "pm_name",
                                   "budget", "recognized_amount"], l4["project"])
    counts["milestone"] = write_csv("L4_行业解决方案", "milestone",
                                    ["milestone_id", "project_id", "name", "plan_date", "actual_date",
                                     "status", "delay_days"], l4["milestone"])
    counts["sprint"] = write_csv("L4_行业解决方案", "sprint",
                                 ["sprint_id", "project_id", "sprint_name", "start", "end", "status"],
                                 l4["sprint"])
    counts["task"] = write_csv("L4_行业解决方案", "task",
                               ["task_id", "project_id", "sprint_id", "title", "assignee", "status",
                                "hours", "priority", "created", "finished"], l4["task"])
    counts["bug"] = write_csv("L4_行业解决方案", "bug",
                              ["bug_id", "project_id", "title", "severity", "status", "found_stage",
                               "assignee", "found_date", "closed_date"], l4["bug"])
    counts["test_case"] = write_csv("L4_行业解决方案", "test_case",
                                    ["case_id", "project_id", "module", "name", "priority", "created"],
                                    l4["test_case"])
    counts["test_run"] = write_csv("L4_行业解决方案", "test_run",
                                   ["run_id", "case_id", "project_id", "result", "duration_sec",
                                    "run_date", "executor"], l4["test_run"])
    counts["deploy_record"] = write_csv("L4_行业解决方案", "deploy_record",
                                        ["deploy_id", "project_id", "env", "version", "deployed",
                                         "result", "rollback"], l4["deploy_record"])
    # 验收报告附件：按验收日期倒序取 5 个项目生成 docx（与 gen_office_docs 同名规则）
    pmap = {r["project_id"]: r for r in l4["project"]}
    acc_sorted = sorted(l4["acceptance"], key=lambda r: (r["date"], r["acceptance_id"]), reverse=True)[:5]
    acc_rep = {r["acceptance_id"]: f"验收报告_{pmap[r['project_id']]['customer_name']}_{r['project_id']}.docx"
               for r in acc_sorted}
    for r in l4["acceptance"]:
        r["report_file"] = acc_rep.get(r["acceptance_id"], "")
    counts["acceptance"] = write_csv("L4_行业解决方案", "acceptance",
                                     ["acceptance_id", "project_id", "date", "result", "issues", "report_file"],
                                     l4["acceptance"])
    counts["sla_record"] = write_csv("L4_行业解决方案", "sla_record",
                                     ["sla_id", "project_id", "month", "availability", "response_min",
                                      "breach_count", "status"], l4["sla_record"])
    counts["change_order"] = write_csv("L4_行业解决方案", "change_order",
                                       ["change_id", "project_id", "reason", "fee_delta", "status", "date"],
                                       l4["change_order"])

    # ---------------- 批次 C：R0 研发层（3 张）
    counts["model_version"] = write_csv("R0_研发层", "model_version",
                                        ["model_name", "version", "display", "release_date", "context_window",
                                         "eval_score", "train_cost_wan", "status", "note"], r0["model_version"])
    counts["experiment"] = write_csv("R0_研发层", "experiment",
                                     ["exp_id", "model_name", "target_version", "dataset_name", "method",
                                      "metric_name", "baseline", "result", "conclusion", "started",
                                      "finished", "engineer_name"], r0["experiment"])
    counts["dataset"] = write_csv("R0_研发层", "dataset",
                                  ["dataset_id", "display", "dataset_name", "domain", "size_gb", "version",
                                   "created", "license", "status"], r0["dataset"])

    # ---------------- 批次 C：C0 公司层（7 张）
    counts["revenue_monthly"] = write_csv("C0_公司层", "revenue_monthly",
                                          ["month", "business_line", "display", "revenue", "direct_cost",
                                           "gross_profit", "gross_margin"], c0["revenue_monthly"])
    counts["revenue_detail"] = write_csv("C0_公司层", "revenue_detail",
                                         ["month", "customer_name", "business_line", "amount"],
                                         c0["revenue_detail"])
    counts["cost_record"] = write_csv("C0_公司层", "cost_record",
                                      ["month", "cost_center", "display", "amount", "note"],
                                      c0["cost_record"])
    counts["project_cost"] = write_csv("C0_公司层", "project_cost",
                                       ["month", "project_id", "display", "cost_type", "amount", "note"],
                                       project_costs)
    counts["budget"] = write_csv("C0_公司层", "budget",
                                 ["quarter", "department", "budget_amount", "actual_amount",
                                  "usage_rate", "status"], c0["budget"])
    counts["salary_record"] = write_csv("C0_公司层", "salary_record",
                                        ["employee_id", "name", "department", "month", "base_salary",
                                         "performance_bonus", "social_insurance", "total_cost", "sensitive"],
                                        c0["salary_record"])
    counts["attendance_monthly"] = write_csv("C0_公司层", "attendance_monthly",
                                             ["employee_id", "name", "month", "work_days", "late_count",
                                              "leave_days", "overtime_hours", "absent_days"],
                                             c0["attendance_monthly"])
    counts["customer_satisfaction"] = write_csv("C0_公司层", "customer_satisfaction",
                                                ["survey_id", "display", "customer_name", "quarter", "nps",
                                                 "feedback", "status"], c0["customer_satisfaction"])
    counts["sales_commission"] = write_csv("S0_主数据", "sales_commission",
                                           ["commission_id", "display", "order_id", "customer_name", "sales",
                                            "base_amount", "rate", "amount", "settled_month", "status"], commissions)
    counts["purchase_request"] = write_csv("S0_主数据", "purchase_request",
                                           ["request_id", "display", "applicant", "department", "item", "category",
                                            "amount", "submit_date", "status", "approver", "approved_date"], purchases)
    counts["training_record"] = write_csv("S0_主数据", "training_record",
                                          ["record_id", "display", "employee_id", "employee_name", "course",
                                           "category", "hours", "score", "date", "status"], trainings)
    counts["expense_claim"] = write_csv("S0_主数据", "expense_claim",
                                        ["claim_id", "display", "applicant", "department", "type", "amount",
                                         "invoice_count", "submit_date", "approved_date", "paid_date",
                                         "status", "approver"], expenses)
    counts["cash_flow"] = write_csv("C0_公司层", "cash_flow",
                                    ["txn_id", "date", "display", "account", "direction", "category",
                                     "counterparty", "amount", "balance", "ref_id", "note"], cash_tx)

    # 勾稽快照：API 实收 vs 目标
    act = {}
    for b in bills:
        act[b["month"]] = act.get(b["month"], 0) + b["amount"]
    dev_rows = []
    for (y, m) in MONTHS[:23]:
        mo = f"{y}-{m:02d}"
        tgt = api_target(y, m)
        a = act.get(mo, 0.0)
        dev_rows.append({"month": mo, "target": round(tgt, 2), "actual": round(a, 2),
                         "dev_pct": round((a - tgt) / tgt * 100, 2) if tgt else 0})

    # 解决方案线 / C0 总营收 对齐快照
    sol_act = defaultdict(float)
    for r in sol_plan["recog"]:
        sol_act[r["month"]] += r["amount"]
    sol_dev = []
    for t in sol_plan["targets"]:
        a = round(sol_act.get(t["month"], 0.0), 2)
        sol_dev.append({"month": t["month"], "target": t["target"], "actual": a,
                        "dev_pct": round((a - t["target"]) / t["target"] * 100, 2) if t["target"] else 0})
    c0_month = defaultdict(float)
    for r in c0["revenue_monthly"]:
        if r["business_line"] == "合计":
            c0_month[r["month"]] = r["revenue"]
    c0_dev = [{"month": mo, "target": round(t, 2), "actual": c0_month.get(mo, 0.0),
               "dev_pct": round((c0_month.get(mo, 0.0) - t) / t * 100, 2) if t else 0}
              for (y, m) in MONTHS[:23] for mo, t in [(f"{y}-{m:02d}", rev_target(y, m))]]
    TABLE_DEPS = {
        "contract": ["customer", "employee"], "order": ["contract"], "invoice": ["order"],
        "receipt": ["invoice"], "customer_service_rel": ["customer"], "customer_followup": ["lead"],
        "competition_intel": ["customer"], "asset": ["employee", "gpu_cluster"],
        "api_tenant": ["customer"], "api_key": ["api_tenant"], "quota_plan": ["api_tenant"],
        "api_usage_daily": ["quota_plan", "model_catalog"], "api_billing_month": ["api_usage_daily"],
        "api_incident": ["api_tenant"], "customer_health": ["api_usage_daily"],
        "gpu_order": ["gpu_cluster", "customer"], "gpu_usage_daily": ["gpu_order"],
        "gpu_revenue_month": ["gpu_usage_daily"], "gpu_cost_month": ["gpu_cluster"],
        "hardware_failure": ["gpu_cluster"], "training_job": ["gpu_order"],
        "subscription": ["customer"], "agent_app": ["subscription", "agent_template"],
        "seat_usage_month": ["subscription"], "app_usage_daily": ["agent_app"],
        "agentops_monitor": ["agent_app"], "agent_billing_month": ["app_usage_daily"],
        "project": ["customer", "contract"], "milestone": ["project"], "sprint": ["project"],
        "task": ["sprint"], "bug": ["project"], "test_case": ["project"],
        "test_run": ["test_case"], "deploy_record": ["project"], "acceptance": ["project"],
        "sla_record": ["project"], "change_order": ["project"],
        "model_version": ["model_catalog"], "experiment": ["model_version", "dataset"],
        "dataset": [], "revenue_detail": ["api_billing_month", "gpu_usage_daily",
                                          "agent_billing_month", "project"],
        "revenue_monthly": ["revenue_detail"], "cost_record": ["salary_record", "gpu_cost_month"],
        "budget": ["salary_record", "cost_record"], "salary_record": ["employee"],
        "attendance_monthly": ["employee"], "customer_satisfaction": ["customer"],
    }
    manifest = {
        "project": "智云科技·新数据（数据质量专项）",
        "version": "批次 C", "master_seed": MASTER_SEED,
        "generated_at": str(date.today()),
        "scope": ("S0 主数据 + L1 大模型 API + L2 GPU + L3 Agent + L4 解决方案 + R0 研发层 + "
                  "C0 公司层（不建图、不改旧库）"),
        "date_range": [ds(START), ds(END_DAY)],
        "revenue_reconciliation": {"api_target_vs_actual": dev_rows,
                                   "gpu_target_vs_actual": gpu["dev"],
                                   "agent_target_vs_actual": agent_dev,
                                   "solution_target_vs_actual": sol_dev,
                                   "total_target_vs_actual": c0_dev},
        "generation_params": {
            "revenue": {"base_monthly": 4_800_000, "mom_growth": 0.068, "q4_uplift": 1.06, "noise_pct": 0.03},
            "line_share": LINE_SHARE,
            "gpu": {"clusters": len(GPU_CLUSTERS), "total_cards": GPU_TOTAL_CARDS,
                    "util_range": [0.50, 0.97], "elec_price": ELEC_PRICE, "pue": PUE},
            "agent": {"overage_price": OVERAGE_PRICE, "byok_ratio": [0.10, 0.16], "byok_cap": 0.30,
                      "seat_price": 2_000, "plans": {k: {"fee": v["fee"], "seats": v["seats"],
                                                         "included": v["included"]} for k, v in AGENT_PLANS.items()}},
            "l1": {"pareto_top5_share": 0.55, "weekend_factor": 0.4, "month_start_peak": 0.20},
            "dirty": {"void_rate": 0.02, "refund_count": 4, "alias_count": 2},
            "linkage": ["line_share 改动 → C0 分线营收 + L1/L2/L3/L4 明细目标全部重算",
                        "gpu.total_cards 改动 → gpu_cost_month 折旧/电费 + gpu_revenue_month 容量口径",
                        "agent.byok_cap 改动 → app_usage_daily 的 BYOK tokens 上限与跨线校验阈值",
                        "revenue.mom_growth 改动 → 三条业务线月目标曲线与账单缩放系数"],
        },
        "permission_matrix": {
            "boss": {"visible": "全表（含 salary/commission sensitive 行）", "deny": []},
            "sales": {"visible": "本人名下 customer_followup / contract / order / receipt / 客户基础信息",
                      "deny": ["salary_record", "cost_record", "budget"]},
            "pm": {"visible": "本人负责 project 的 task / bug / test_run / milestone / deploy_record",
                   "deny": ["salary_record", "revenue_detail", "competition_intel"]},
            "rd": {"visible": "model_catalog / model_perf_month / training_job / R0 研发层",
                   "deny": ["contract.total_amount", "receipt", "salary_record"]},
            "admin": {"visible": "employee / department / salary / attendance / cost_record / budget",
                      "deny": ["api_usage_daily", "gpu_usage_daily", "hardware_failure"]},
        },
        "tables": {k: {"rows": v, "file": _FILE.get(k, f"{cn_name(k)}.csv"),
                       "status": "ok" if v or (_ONLY and k not in _ONLY) else "empty",
                       "deps": TABLE_DEPS.get(k, []), "sha256": _HASH.get(k, "")}
                   for k, v in counts.items()},
        "ingest": [
            {"format": "csv", "path": "S0_主数据 / L1 / L2 / L3 / L4 / R0 / C0（61 份）",
             "parser": "csv（UTF-8 BOM）按表头映射字段，主外键即时校验",
             "targets": {"nodes": "customer/contract/order/invoice/receipt/employee/asset/api_tenant/gpu_cluster/project/task 等 60 类",
                         "edges": "见 lineage（主外键 + 跨线口径）"},
             "chunking": "不切块；可按行生成实体摘要后入向量库", "samples": "92,541 行"},
            {"format": "xlsx", "path": "客户营收明细_2026-11.xlsx / 发票台账_2026.xlsx / 预算执行_2026Q3.xlsx / reports/*.xlsx（共 7 份）",
             "parser": "openpyxl 读取 sheet → 定位表头行 → 列映射（金额按元/万元口径换算）",
             "targets": {"nodes": "revenue_detail / invoice / budget（对齐到表行）",
                         "edges": "customer→revenue、invoice→order、budget→department"},
             "chunking": "整表作为一个表格块，不切块", "samples": "7 份"},
            {"format": "jsonl", "path": "L1/L2/L3/L4 exports/*.jsonl（6 份）",
             "parser": "逐行 JSON → 事件 / 用量 / 账单节点",
             "targets": {"nodes": "api_billing_month / gpu_usage_daily / agent_billing_month / project",
                         "edges": "tenant→customer、order→cluster、project→customer"},
             "chunking": "不切块", "samples": "6 份"},
            {"format": "log", "path": "网关限流日志 / GPU诊断日志 / API慢请求日志 / 应用错误日志（4 份）",
             "parser": "正则模板解析（时间戳/租户/路径/状态码/时延/Xid/app_id）→ 结构化事件",
             "targets": {"nodes": "api_incident / hardware_failure（按时间与主体对齐）",
                         "edges": "事件→租户 / 集群 / 应用"},
             "chunking": "不切块；事件摘要可入向量", "samples": "4 份"},
            {"format": "md", "path": "N0_叙事层/**/*.md（71 篇）+ L4 文档（3 篇）",
             "parser": "Markdown 解析 → 按 H2/H3 切块 → 实体识别（人名/客户/项目号）",
             "targets": {"nodes": "document / section（知识节点）",
                         "edges": "document→customer/employee/project（叙事索引 sections 已标注到小节）"},
             "chunking": "按小节切块（300~800 字），块头带 doc_id + section + entities", "samples": "74 篇 / 97,766 字"},
            {"format": "docx", "path": "L4/验收报告_*.docx（5 份）+ N0 reviews/sop/reports（6 份）",
             "parser": "python-docx 读取段落与表格 → 块序列",
             "targets": {"nodes": "document / acceptance",
                         "edges": "acceptance→project、document→employee"},
             "chunking": "按标题切块，表格转文本后随块入向量", "samples": "11 份"},
            {"format": "pdf", "path": "S0_主数据/合同扫描件/*.pdf（147 份）+ L4/N0 报告 PDF（5 份）",
             "parser": "合同扫描件按页 OCR/文本层抽取 → 合同要素（甲乙方/金额/期限）；报告类直接抽文本",
             "targets": {"nodes": "contract（逐份 1:1，contract.scan_file）",
                         "edges": "contract→customer、contract→order"},
             "chunking": "按页切块 + 要素结构化回填", "samples": "152 份 / 294 页"},
        ],
        "lineage": [
            "api_tenant.customer_name -> customer.name",
            "api_key.tenant_id -> api_tenant.tenant_id",
            "quota_plan.tenant_id -> api_tenant.tenant_id",
            "api_usage_daily.tenant_id -> api_tenant.tenant_id",
            "api_billing_month.tenant_id -> api_tenant.tenant_id",
            "api_incident.tenant_id -> api_tenant.tenant_id",
            "contract.customer_name -> customer.name",
            "contract.scan_file -> S0_主数据/合同扫描件/*.pdf（147 份 1:1 附件）",
            "acceptance.report_file -> L4_行业解决方案/验收报告_*.docx（5 份样例，其余为空）",
            "sales_commission.order_id -> order.order_id；sales -> contract.owner（提成归属）",
            "sales_commission.customer_name -> customer.name",
            "purchase_request.applicant -> employee.name；department -> department.name",
            "training_record.employee_id -> employee.employee_id",
            "expense_claim.applicant -> employee.name；department -> department.name（员工垫付报销）",
            "cash_flow.ref_id -> purchase_request.request_id（采购付款）/ 空（汇总类流水）",
            "project_cost.project_id -> project.project_id（解决方案直接成本按月分摊）",
            "lead.converted_customer_id -> customer.customer_id（赢单线索，老客增购）",
            "order.contract_id -> contract.contract_id",
            "invoice.order_id -> order.order_id",
            "invoice(orders-billed).amount -> order.amount（月账单开票行 order_id 为空、source=月账单）",
            "receipt.invoice_id -> invoice.invoice_id",
            "asset.cluster_id -> gpu_cluster.cluster_id（GPU 卡组行；非集群资产为空）",
            "customer_service_rel.customer_name -> customer.name | lead.name",
            "customer_followup.target_name -> customer.name | lead.name",
            "gpu_order.cluster_id -> gpu_cluster.cluster_id",
            "gpu_order.customer_name -> customer.name",
            "gpu_usage_daily.order_id -> gpu_order.order_id",
            "gpu_revenue_month.cluster_id -> gpu_cluster.cluster_id",
            "gpu_cost_month.cluster_id -> gpu_cluster.cluster_id",
            "hardware_failure.cluster_id -> gpu_cluster.cluster_id",
            "training_job.cluster_id -> gpu_cluster.cluster_id",
            "training_job.customer_name -> customer.name",
            "subscription.customer_name -> customer.name",
            "agent_app.subscription_id -> subscription.subscription_id",
            "agent_app.template_id -> agent_template.template_id",
            "seat_usage_month.subscription_id -> subscription.subscription_id",
            "app_usage_daily.app_id -> agent_app.app_id",
            "agentops_monitor.customer_name -> customer.name",
            "agent_billing_month.customer_name -> customer.name",
            "app_usage_daily(customer,month).llm_tokens -> api_usage_daily(customer,month).tokens（BYOK 应用，≤30%）",
            "project.customer_name -> customer.name",
            "project.contract_id -> contract.contract_id",
            "milestone.project_id -> project.project_id",
            "sprint.project_id -> project.project_id",
            "task.sprint_id -> sprint.sprint_id",
            "task.assignee -> employee.name",
            "bug.project_id -> project.project_id",
            "test_case.project_id -> project.project_id",
            "test_run.case_id -> test_case.case_id",
            "deploy_record.project_id -> project.project_id",
            "acceptance.project_id -> project.project_id",
            "sla_record.project_id -> project.project_id",
            "change_order.project_id -> project.project_id",
            "experiment.dataset_name -> dataset.dataset_name",
            "model_version(MV) -> model_catalog(model×version)",
            "revenue_detail.customer_name -> customer.name",
            "revenue_detail(business_line=解决方案).amount -> project.recognized_amount 按月确认",
            "cost_record(cost_center=人力成本).amount -> Σ salary_record.total_cost",
            "cost_record(cost_center=GPU机房成本).amount -> Σ gpu_cost_month.total_cost",
            "salary_record.employee_id -> employee.employee_id",
            "attendance_monthly.employee_id -> employee.employee_id",
            "customer_satisfaction.customer_name -> customer.name",
        ],
        "type_mapping_pre_annotation": {
            "customer": "customer", "contract": "contract", "order": "order",
            "invoice": "invoice", "receipt": "receipt", "refund": "refund",
            "competition_intel": "competition_intel", "asset": "新增候选", "lead": "lead",
            "customer_followup": "customer_followup", "employee": "employee",
            "department": "department", "team": "team", "product_line": "product_line",
            "product": "product", "api_tenant": "新增候选", "api_key": "新增候选",
            "quota_plan": "新增候选", "api_usage_daily": "新增候选",
            "api_billing_month": "新增候选", "api_incident": "新增候选",
            "model_perf_month": "model_perf", "customer_health": "新增候选",
            "gpu_cluster": "新增候选", "gpu_order": "新增候选", "gpu_usage_daily": "gpu_usage",
            "gpu_revenue_month": "新增候选", "gpu_cost_month": "新增候选",
            "hardware_failure": "新增候选", "training_job": "新增候选",
            "agent_template": "新增候选", "subscription": "新增候选", "agent_app": "新增候选",
            "seat_usage_month": "新增候选", "app_usage_daily": "新增候选",
            "agentops_monitor": "新增候选", "agent_billing_month": "新增候选",
            "project": "project", "milestone": "milestone", "sprint": "新增候选",
            "task": "task", "bug": "bug", "test_case": "test_case", "test_run": "test_run",
            "deploy_record": "新增候选", "acceptance": "acceptance", "sla_record": "新增候选",
            "change_order": "新增候选", "model_version": "model_version",
            "experiment": "experiment", "dataset": "新增候选",
            "revenue_monthly": "revenue_monthly", "revenue_detail": "新增候选",
            "cost_record": "新增候选", "budget": "budget", "salary_record": "salary_record",
            "attendance_monthly": "attendance_monthly", "customer_satisfaction": "新增候选",
        },
        "gpu_model": {"clusters": len(gpu["cluster"]), "total_cards": GPU_TOTAL_CARDS,
                      "revenue_rule": "utilized_hours×单价；月收入=Σ日用量（勾稽③）；目标=月营收×32%",
                      "cost_rule": "折旧+电费(利用率×功耗×PUE×0.45)+运维+机柜，毛利率 25%~65%"},
        "agent_model": {"plans": {k: {"annual_fee": v["fee"], "seats": v["seats"],
                                      "included_runs_month": v["included"]} for k, v in AGENT_PLANS.items()},
                        "overage_price": OVERAGE_PRICE,
                        "revenue_rule": "订阅摊销+席位摊销+调用超额+AgentOps；目标=月营收×10%",
                        "cross_line": "BYOK 应用 llm_tokens = 客户当月 L1 tokens×r(≤0.30)"},
        "solution_model": {"projects": len(l4["project"]),
                           "flagship": len(FLAGSHIP_SPEC),
                           "share": SOLUTION_SHARE,
                           "revenue_rule": "月度确认收入：旗舰定额 + 常规按权重分配余额 → 项目预算=确认总额",
                           "revenue_target": "解决方案月目标 = 月营收 × 38%（容差 ±0.5%）",
                           "margin_rule": "解决方案毛利率 22%~33%（C0 分线断言）"},
        "company_model": {"lines": ["大模型API", "GPU算力", "Agent平台", "解决方案", "其他"],
                          "cost_centers": COST_CENTERS,
                          "salary_base_by_level": LEVEL_BASE,
                          "gross_margin_rule": "API≥60% · Agent≥55% · GPU 15%~55% · 解决方案 20%~35%",
                          "reconcile": "营收=Σrevenue_detail；人力=Σsalary_record；GPU成本=Σgpu_cost_month"},
        "hooks": ["同名员工：傅琳×2 / 邵霖×2 / 汤涛×2（旧库名册天然同名，用于实体消歧）",
                  "拒答空白：2024 年及更早无数据", "坏账：永辉超市 2025-08 起开票未回款",
                  "开票口径：订单票按预付款/进度款/验收款分期（各期合计=订单额，119 张订单分期、6 张部分开票）+ 月账单票（GPU/Agent/其他月收入，order_id 为空），已开票额≈营收（97.0%）",
                  "回款形态：63 张发票分 2 期到账（首期 60% + 尾款 40%），18 张部分回款，累计回款 ≤ 累计开票",
                  "资产勾稽：GPU 卡组在用 1,570 卡 = gpu_cluster 总卡数，非集群资产 136 件（1,706 合计）",
                  "安全事件：2026-09-18 拾光视频密钥泄漏，KEY 吊销 ×2",
                  "硬件故障：2026-06-15 张北 A800 掉卡 47 卡，连带 6 个训练任务失败（TJ 前 6 条）",
                  "流失预警：好望角物流 2026-10-31 到期不续，GPU 订单已取消（GORD 末条）",
                  "项目延期：已验收项目终期里程碑延期 15/60 ≈ 25%（项目级 13/30），延期天数 4~26 天连续",
                  "预算超支：市场部 2026Q3 使用率 115%（经营周会 2026-10 讨论）",
                  "模型发布：DeepMind Pro v2.0 2026-05-01 上线，eval 82.3→89.2（发布评审会 + 评测报告）",
                  "立项样本：临江新区政务 2026-12 立项（POC 阶段，尚无收入）"],
    }
    import yaml  # venv 内已有 PyYAML
    with open(OUT / "数据字典.yaml", "w", encoding="utf-8") as f:
        yaml.safe_dump(manifest, f, allow_unicode=True, sort_keys=False, width=100)

    tot = sum(counts.values())
    print(f"批次 C 生成完成：{sum(1 for _ in counts)} 张表，共 {tot:,} 行")
    for k, v in counts.items():
        print(f"  {k:24s} {v:>8,}")
    for label, rows in [("API", dev_rows), ("GPU", gpu["dev"]), ("Agent", agent_dev),
                        ("解决方案", sol_dev), ("总营收", c0_dev)]:
        last = rows[-1]
        worst = max(abs(r["dev_pct"]) for r in rows)
        print(f"{label:6s} 月收对齐（2026-11）：目标 {last['target']:,.0f} 实收 {last['actual']:,.0f} "
              f"偏差 {last['dev_pct']}% | 全期最大偏差 {worst:.2f}%")


if __name__ == "__main__":
    main()

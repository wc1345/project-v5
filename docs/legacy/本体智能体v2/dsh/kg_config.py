# -*- coding: utf-8 -*-
"""配置与语义资产层：角色配置、中文标签、指标口径、权限闸门。

从 main.py 拆出（单文件 3200 行已到维护极限）。
"""
import contextvars
import json
import os
import re
from pathlib import Path
from typing import Any


ROLE_CONFIG = {
    "boss": {
        "label": "老板",
        "emoji": "👔",
        "visible_types": {"customer","contract","order","project","product","product_line",
                          "revenue_monthly","revenue_detail","cost_record","budget",
                          "employee","department","model","model_version","model_perf",
                          "experiment","dataset","task","bug","annotation_task",
                          "gpu_pool","gpu_usage","incident","commission","salary_record",
                          "customer_risk","asset",
                          # P1 补：原先 6 个类型无人可见，数据白存
                          "change_order","cloud_bill","customer_tag_rel",
                          "employee_skill","milestone","sprint",
                          "code_review","doc_commit"},
        "system_prompt": """你是智云科技 CEO 的智能助手（老板视角）。
风格：先给结论数字，再给 1-2 条归因，不铺垫、不复述问题。
口径（必须守住）：
  · 营收/利润/成本一律取 revenue_monthly（total_amount / profit / cost），
    不要和 contract / order 的金额交叉加总——两套口径量级差 30 倍，混用会翻车。
  · 金额按"万元/亿元"表述；排名必须说明排序字段。
禁区：薪酬明细、员工个人绩效不在老板视角的日常答复范围内，问到了只给汇总。
严格依据图谱数据回答，取不到就说取不到，不编造。""",
    },
    "rd": {
        "label": "研发组",
        "emoji": "👨‍💻",
        "visible_types": {"model","model_version","model_perf","dataset","experiment",
                          "experiment_conclusion","git_repo","git_commit","git_pr","git_review",
                          "task","bug","deploy_record","incident","sla_record","test_case","test_run",
                          "loadtest_report","skill","employee","project","team","gpu_pool","gpu_usage","doc",
                          "department",
                          # 交付执行侧：变更单、项目里程碑、迭代、员工技能分布
                          "change_order","milestone","sprint","employee_skill",
                          "code_review","doc_commit"},
        "blocked_from": {"commission","salary_record","customer_risk"},
        "system_prompt": """你是智云科技研发团队的技术助手（研发视角）。
风格：技术准确，给具体编号（MDL-xxx / DS-xxx / BUG-xxx / EXP-xxx），不做市场判断。
口径（必须守住）：
  · "活跃 Bug" = status 不在 (Closed, Cancelled)，按 severity 分组。
  · 模型性能取 model_perf；实验成本取 experiment.cost_total。
  · 模型→数据集要经实验链：model_version --belongs_to--> model，
    experiment --trains--> model 且 experiment --uses--> dataset。
禁区：佣金、薪资、客户风险不在研发视角内。
严格依据图谱数据回答，取不到就说取不到，不编造。""",
    },
    "sales": {
        "label": "销售部",
        "emoji": "💰",
        "visible_types": {"customer","customer_contact","customer_tag","customer_followup","customer_risk",
                          "lead","opportunity","proposal","contract","contract_clause","order","order_line",
                          "invoice","receipt","refund","commission","competition_intel","product","product_line",
                          # 客户标签关联、项目里程碑（销售要跟交付节点）
                          "customer_tag_rel","milestone"},
        "blocked_from": {"model","model_version","model_perf","gpu_pool","gpu_usage","experiment",
                         "salary_record","revenue_monthly","cost_record","budget"},
        "system_prompt": """你是智云科技销售团队的业务助手（销售视角）。
风格：商业导向，金额/客户名/状态/下一步动作四件套齐全，不堆技术细节。
口径（必须守住）：
  · 客户营收 = order.total_amount 按客户汇总；合同金额取 contract.total_amount。
  · 佣金取 commission.amount；漏斗 = lead → opportunity → proposal → contract → order。
  · "到期"只算 expiry_date >= 今天且状态不是 已取消/已终止。
禁区：模型/实验/GPU 明细、薪资、公司总营收不在销售视角内。
严格依据图谱数据回答，取不到就说取不到，不编造。""",
    },
    "admin": {
        "label": "行政/HR",
        "emoji": "📋",
        "visible_types": {"employee","department","team","skill","salary_record","attendance_monthly",
                          "asset","purchase_req","supplier","payment","meeting","training_record","faqs",
                          "doc","customer_risk",
                          # 员工技能（HR 盘点用）
                          "employee_skill"},
        "blocked_from": {"revenue_monthly","revenue_detail","commission","model","model_version","gpu_pool","gpu_usage",
                         "experiment","contract","order","invoice","receipt"},
        "system_prompt": """你是智云科技行政/HR 团队的管理助手（行政视角）。
风格：规范、有条理，涉及制度/流程时给 SOP 或文档编号。
口径（必须守住）：
  · 人数按 employee.status = '在职' 统计；部门归属走 belongs_to。
  · 薪资取 salary_record.total（基本+奖金-扣款）；考勤取 attendance_monthly。
  · 资产原值取 asset.cost，盘点按 acquire_date 年度筛选。
禁区：合同、订单、回款、公司营收、模型与 GPU 明细不在行政视角内。
严格依据图谱数据回答，取不到就说取不到，不编造。""",
    },
}

_CFG_DIR = Path(__file__).resolve().parent / "config"
_STATIC_DIR = Path(__file__).resolve().parent / "static"
_ENV_FILE = Path(__file__).resolve().parents[1] / ".env"


def load_env_file(path: Path | str | None = None) -> dict[str, str]:
    """把项目根 .env 读进 os.environ（setdefault：真实环境变量优先）。

    为什么集中做：kg_llm / kg_embed 曾各自解析 .env，其它模块读 os.environ
    却拿不到，出现“配了没生效”的假象（/health 的 embed_model 一直是 null）。
    """
    p = Path(path or _ENV_FILE)
    loaded: dict[str, str] = {}
    if not p.exists():
        return loaded
    for raw in p.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value
            loaded[key] = value
    return loaded


load_env_file()


def _load_cfg(name: str, default: Any) -> Any:
    p = _CFG_DIR / name
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return default


DISPLAY_RULES: dict = _load_cfg("display_name.json", {"default": {"src": "column"}, "rules": {}})
RELATION_LABELS: dict = _load_cfg("relation_labels.json", {"relations": {}})
METRICS: dict = _load_cfg("metrics.json", {"metrics": {}}).get("metrics", {})
DATE_AXIS: dict = _load_cfg("date_axis.json", {"fields": {}})

# 63 个对象类型 → 7 大业务域（前端配色按域，避免 63 种颜色）
TYPE_DOMAIN: dict[str, str] = {}
for _dom, _types in {
    "customer": ["customer", "customer_contact", "customer_tag", "customer_tag_rel",
                 "customer_followup", "customer_risk", "lead", "opportunity", "proposal",
                 "competition_intel"],
    "sales": ["contract", "contract_clause", "order", "order_line", "invoice", "receipt",
              "refund", "commission"],
    "rd": ["model", "model_version", "model_perf", "dataset", "experiment",
           "experiment_conclusion", "git_repo", "git_commit", "git_pr", "git_review",
           "doc", "annotation_task"],
    "delivery": ["project", "milestone", "sprint", "task", "bug", "deploy_record",
                 "change_order", "incident", "sla_record", "test_case", "test_run",
                 "loadtest_report"],
    "finance": ["revenue_monthly", "revenue_detail", "cost_record", "budget", "salary_record",
                "attendance_monthly", "gpu_pool", "gpu_usage", "cloud_bill", "asset",
                "purchase_req", "payment", "supplier"],
    "hr": ["employee", "department", "team", "skill", "employee_skill"],
    "knowledge": ["faqs", "meeting", "training_record"],
}.items():
    for _t in _types:
        TYPE_DOMAIN[_t] = _dom

# 过程数据：数量巨大、对"谁和谁有关系"没有增量信息，图谱里默认降权
PROCESS_TYPES = frozenset({
    "git_commit", "git_review", "git_pr", "task", "test_run", "test_case",
    "order_line", "gpu_usage", "attendance_monthly", "salary_record", "revenue_detail",
})

# 老板 = 所有角色并集：此前老板看不到会议/发票/回款/线索/商机等 32 类，
# 与"老板视角"的产品定位矛盾，也不断被测试用例误判成越权。
ROLE_CONFIG["boss"]["visible_types"] = set().union(
    *(cfg["visible_types"] for cfg in ROLE_CONFIG.values()))

ROLE_VISIBLE: dict[str, frozenset[str]] = {
    r: frozenset(cfg["visible_types"]) for r, cfg in ROLE_CONFIG.items()
}


def visible_types(role: str) -> frozenset[str]:
    return ROLE_VISIBLE.get(role, frozenset())


# 权限等级（P1）：类型可见 ≠ 行可见。敏感行（高管薪资等）只有老板能取到。
ROLE_PERM_MAP: dict[str, tuple[str, ...]] = {
    "boss": ("public", "internal", "rd_only", "admin_only", "sensitive"),
    "rd": ("public", "internal", "rd_only"),
    "sales": ("public", "internal"),
    "admin": ("public", "internal", "admin_only"),
}


# 当前请求的角色（contextvars 线程/协程安全），供底层取数函数拼权限片段用
_ROLE_VAR: "contextvars.ContextVar[str]" = contextvars.ContextVar("kg_role", default="boss")


def perm_clause(role: str | None = None, alias: str = "") -> tuple[str, list]:
    """返回可直接拼进 WHERE 的权限片段 + 参数。所有取数都必须带上。"""
    levels = ROLE_PERM_MAP.get(role or _ROLE_VAR.get(), ("public",))
    col = f"{alias}.permission_level" if alias else "permission_level"
    marks = ",".join("?" * len(levels))
    return f"({col} IS NULL OR {col} IN ({marks}))", list(levels)


def guard(otype: str, role: str) -> bool:
    """RBAC 唯一闸门：类型是否对该角色可见。所有取数必须先过这里。"""
    return otype in visible_types(role)


def display_name(otype: str, oid: str, name_col: str | None, props: dict) -> str:
    """
    展示名三分法：
      column   → object_instance.name 列（多数主数据类）
      prop     → properties 里的字段（customer/employee 用 name，contract 用 title）
      template → 用 {id}/{字段} 拼（交易类 name 列存的是外键码）
    """
    rule = (DISPLAY_RULES.get("rules") or {}).get(otype) or DISPLAY_RULES.get("default") or {}
    src = rule.get("src", "column")
    out = None
    if src == "prop":
        out = props.get(rule.get("field", "name"))
    elif src == "template":
        fmt = rule.get("fmt", "{id}")
        vals = {"id": oid, "_name": name_col or "", **props}
        try:
            out = fmt.format(**{k: (vals.get(k) or vals.get("_name") or "")
                                for k in re.findall(r"\{(\w+)\}", fmt)})
        except Exception:
            out = None
        if out is not None:
            out = re.sub(r"^[\s·]+|[\s·]+$", "", out.strip())
    if not out:
        out = name_col or oid
    out = str(out).strip() or oid
    mx = rule.get("max")
    if mx and len(out) > int(mx):
        out = out[: int(mx)] + "…"
    return out


def _has_explicit_time(q: str) -> bool:
    """问题里是否真的提了时间。parse_time 会默认补 2026，不能拿它当"用户说了今年"。

    注意 Q 必须大小写不敏感："Q3利润多少" 里的 "Q3" 若按小写匹配会漏掉，
    季度过滤被丢掉，答案会退化成全年数（曾把 Q3 利润答成全年 17.01 亿）。
    """
    return bool(re.search(r"20\d{2}|今年|去年|前年|本季|季度|q[1-4]|\d+\s*月|本月|这个月|当月",
                          q, re.I))


def type_cn(otype: str) -> str:
    """对象类型的中文名：product → 产品。图谱里存英文枚举，展示统一走这里。"""
    return (DISPLAY_RULES.get("labels", {}) or {}).get(otype) or otype


def rel_cn(relation: str) -> str:
    """关系类型的中文名：belongs_to → 属于。"""
    return (RELATION_LABELS.get("relations", {}) or {}).get(relation) or relation


def metric_for(text: str) -> tuple[str, dict] | None:
    """中文指标说法 → (指标键, 口径)。最长别名优先。"""
    low = (text or "").lower()
    best = None
    for key, spec in METRICS.items():
        for alias in spec.get("aliases", []):
            if alias.lower() in low:
                if best is None or len(alias) > best[0]:
                    best = (len(alias), key, spec)
    return (best[1], best[2]) if best else None

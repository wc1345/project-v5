# -*- coding: utf-8 -*-
"""kg_spec.py — QuerySpec 语义层与编译器（验证阶段）

思路：问题 → 受约束的 QuerySpec → 统一编译成 SQL。
      字段/维度/度量/关系路径都必须在语义层声明过，否则编译期直接拒绝。

用法：
  python dsh/kg_spec.py              # spec 与现有引擎逐条对比
  python dsh/kg_spec.py --rules      # 只看不合规 spec 是否被拒
"""
import os
import re
import sys
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dsh.kg_config import metric_for, perm_clause, visible_types  # noqa: E402
from dsh.kg_store import get_db  # noqa: E402
from dsh.kg_semantic_ext import SEMANTIC_EXTRA  # noqa: E402

# ============================================================
# 语义层：类型 → 维度 / 度量 / 数值过滤 / 时间轴 / 关系路径
# ============================================================
SEMANTIC = {
    "commission": {
        "label": "佣金",
        "dimensions": {"status": "状态", "emp_code": "员工", "period": "期间"},
        "measures": {"amount": {"agg": "SUM", "unit": "元"}},
        "numeric": {"amount"},
        "time_field": "effective_from",
        "relations": {},
    },
    "revenue_monthly": {
        "label": "月度营收",
        "dimensions": {"product_line": "产品线", "year": "年份", "month": "月份"},
        "measures": {"total_amount": {"agg": "SUM", "unit": "元"},
                     "profit": {"agg": "SUM", "unit": "元"},
                     "cost": {"agg": "SUM", "unit": "元"}},
        "numeric": {"total_amount", "profit", "cost"},
        "time_field": "effective_from",
        # 营收表按 properties.year / month 分区，effective_from 为空；
        # 用 LIKE '2026%' 会过滤成 0 行，SUM 返回 NULL
        "time_mode": "year_month",
        "relations": {},
    },
    "contract": {
        "label": "合同",
        "dimensions": {"status": "状态", "cont_type": "合同类型",
                       "template": "合同模板", "currency": "币种"},
        "measures": {"total_amount": {"agg": "SUM", "unit": "元"}},
        "numeric": {"total_amount"},
        "time_field": "effective_from",
        "relations": {
            "customer": {"hops": [("signed_with", "contract", "customer")],
                         "name_field": "name", "label": "客户"},
        },
    },
    "customer": {
        "label": "客户",
        "dimensions": {"industry": "行业", "scale": "规模",
                       "revenue_level": "营收级别", "region": "区域", "source": "来源"},
        "measures": {},
        "numeric": set(),
        "time_field": "effective_from",
        "relations": {
            "contract": {"hops": [("signed_with", "contract", "customer")], "reverse": True,
                         "name_field": "title", "label": "合同"},
            "order": {"hops": [("for", "order", "customer")], "reverse": True,
                      "name_field": "total_amount", "label": "订单"},
            # 客户 → 订单 → 订单行 → 产品：首跳反向，其余正向
            "product": {"hops": [("for", "order", "customer", "rev"),
                                 ("includes", "order", "order_line", "fwd"),
                                 ("includes", "order_line", "product", "fwd")],
                        "name_field": "name", "name_source": "column", "label": "产品"},
        },
    },
    "product": {
        "label": "产品",
        "dimensions": {"status": "状态", "price_model": "定价模式",
                       "target_customers": "目标客户", "line_code": "产品线"},
        # 产品级营收只有这张表有（revenue_monthly 只到产品线级）。
        # ⚠️ 两者口径不可互核：product 是年度快照（合计 2.87 亿），
        # revenue_monthly 是月度确认营收（合计 37.3 亿），差 10 倍以上。
        "measures": {"revenue_2026": {"agg": "SUM", "unit": "元"},
                     "revenue_2025": {"agg": "SUM", "unit": "元"}},
        "numeric": {"revenue_2026", "revenue_2025"},
        "time_field": "effective_from",
        "value_maps": {"line_code": ("product_line", "name")},
        "relations": {},
    },
    "gpu_usage": {
        "label": "GPU 使用记录",
        "dimensions": {"gpu_code": "GPU 资源池", "experiment_code": "实验",
                       "gpu_model": "GPU型号"},
        # gpu_usage 只有 gpu_code，型号在关联的 gpu_pool.model 上（15000/15000 全覆盖）。
        # 虚拟维度：SQL 按 via 字段分组，run() 再把编码映射成型号并合并同名行，
        # 这样"按 GPU 型号分成本"才成立（直接按 gpu_code 分没业务含义）。
        "virtual_dims": {
            "gpu_model": {"via": "gpu_code",
                          "map": ("gpu_pool", "json_extract(properties,'$.model')")},
        },
        "measures": {"cost_amount": {"agg": "SUM", "unit": "元"},
                     "gpu_hours": {"agg": "SUM", "unit": "小时"}},
        "numeric": {"cost_amount", "gpu_hours"},
        "time_field": "effective_from",
        "relations": {},
    },
    "order": {
        "label": "订单",
        "dimensions": {"status": "状态", "ord_type": "订单类型", "currency": "币种"},
        "measures": {"total_amount": {"agg": "SUM", "unit": "元"},
                     "quantity": {"agg": "SUM", "unit": "件"}},
        "numeric": {"total_amount", "quantity"},
        "time_field": "effective_from",
        "relations": {
            "customer": {"hops": [("for", "order", "customer")],
                         "name_field": "name", "label": "客户"},
            "contract": {"hops": [("based_on", "order", "contract")],
                         "name_field": "title", "label": "合同"},
            "product": {"hops": [("includes", "order", "order_line"),
                                 ("includes", "order_line", "product")],
                        "name_field": "name", "label": "产品"},
        },
    },
    "employee": {
        "label": "员工",
        "dimensions": {"dept_code": "部门", "team_code": "团队", "position": "职位",
                       "status": "在职状态", "salary_grade": "职级"},
        "measures": {},
        "numeric": set(),
        "time_field": "effective_from",
        # 默认口径：问"有多少人"默认只算在职（离职员工不该计入人数）
        "default_filters": [{"field": "status", "op": "eq", "value": "在职"}],
        # 编码 → 中文名：分组结果不能给用户看 DEP-004
        "value_maps": {"dept_code": ("department", "name"),
                       "team_code": ("team", "name")},
        "relations": {
            "department": {"hops": [("belongs_to", "employee", "department")],
                           "name_field": "name", "name_source": "column",
                           "label": "部门"},
        },
    },
    "department": {
        "label": "部门",
        "dimensions": {"status": "状态", "parent_code": "上级部门"},
        "measures": {},
        "numeric": set(),
        "time_field": "effective_from",
        "relations": {
            "employee": {"hops": [("belongs_to", "employee", "department")],
                         "reverse": True, "name_field": "name",
                         "label": "员工"},
            "team": {"hops": [("belongs_to", "team", "department")],
                     "reverse": True, "name_field": "name", "name_source": "column",
                     "label": "团队"},
            "asset": {"hops": [("belongs_to", "asset", "department")],
                      "reverse": True, "name_field": "name", "name_source": "column",
                      "label": "资产"},
        },
    },
    "model": {
        "label": "模型",
        "dimensions": {"category": "类别", "status": "状态", "origin_type": "来源类型",
                       "base_model": "基座", "license": "许可"},
        "measures": {"params_billion": {"agg": "MAX", "unit": "十亿参数"},
                     "context_len": {"agg": "MAX", "unit": "token"}},
        "numeric": {"params_billion", "context_len"},
        "time_field": "effective_from",
        "relations": {
            "model_version": {"hops": [("belongs_to", "model_version", "model")],
                              "reverse": True, "name_field": "version", "label": "版本"},
        },
    },
    "experiment": {
        "label": "训练实验",
        "dimensions": {"model_code": "模型", "base_model": "基座", "method": "方法",
                       "gpu_type": "GPU", "status": "状态"},
        "measures": {"cost_total": {"agg": "SUM", "unit": "元"},
                     "duration_h": {"agg": "SUM", "unit": "小时"},
                     "accuracy": {"agg": "AVG", "unit": "%"},
                     "loss_final": {"agg": "AVG", "unit": ""}},
        "numeric": {"cost_total", "duration_h", "accuracy", "loss_final"},
        "time_field": "effective_from",
        "value_maps": {"model_code": ("model", "name")},
        "relations": {
            "model": {"hops": [("trains", "experiment", "model")],
                      "name_field": "name", "name_source": "column", "label": "模型"},
            "dataset": {"hops": [("uses", "experiment", "dataset")],
                        "name_field": "name", "name_source": "column", "label": "数据集"},
        },
    },
    "bug": {
        "label": "缺陷",
        "dimensions": {"proj_code": "项目", "bug_type": "类型", "severity": "严重度",
                       "status": "状态", "target_release": "目标版本"},
        "measures": {},
        "numeric": set(),
        "time_field": "effective_from",
        "value_maps": {"proj_code": ("project", "name")},
        "relations": {
            "project": {"hops": [("belongs_to", "bug", "project")],
                        "name_field": "name", "name_source": "column", "label": "项目"},
        },
    },
    "asset": {
        "label": "资产",
        "dimensions": {"asset_type": "类型", "status": "状态", "location": "位置",
                       "owner_dept": "部门", "specification": "型号"},
        "measures": {"cost": {"agg": "SUM", "unit": "元"}},
        "numeric": {"cost"},
        "time_field": "effective_from",
        "value_maps": {"owner_dept": ("department", "name")},
        "relations": {
            "department": {"hops": [("belongs_to", "asset", "department")],
                           "name_field": "name", "name_source": "column", "label": "部门"},
            "employee": {"hops": [("belongs_to", "asset", "employee")],
                         "name_field": "name", "label": "员工"},
        },
    },
    "project": {
        "label": "项目",
        "dimensions": {"status": "状态", "proj_type": "项目类型",
                       "owner_dept": "负责部门", "manager_emp": "项目经理"},
        "measures": {"budget": {"agg": "SUM", "unit": "元"},
                     "spent": {"agg": "SUM", "unit": "元"}},
        "numeric": {"budget", "spent"},
        "time_field": "effective_from",
        "value_maps": {"owner_dept": ("department", "name")},
        "relations": {
            "customer": {"hops": [("for", "project", "customer")],
                         "name_field": "name", "label": "客户"},
        },
    },
    "incident": {
        "label": "运维事件",
        "dimensions": {"proj_code": "项目", "inc_type": "类型", "severity": "严重度",
                       "affected_service": "服务", "is_postmortem": "复盘"},
        "measures": {"downtime_min": {"agg": "SUM", "unit": "分钟"}},
        "numeric": {"downtime_min"},
        "time_field": "effective_from",
        "value_maps": {"proj_code": ("project", "name")},
        "relations": {
            "project": {"hops": [("about", "incident", "project")],
                        "name_field": "name", "name_source": "column", "label": "项目"},
        },
    },
}

OPS = {"eq": "=", "ne": "!=", "gt": ">", "gte": ">=", "lt": "<", "lte": "<="}
QUARTER_MONTHS = {"Q1": (1, 2, 3), "Q2": (4, 5, 6), "Q3": (7, 8, 9), "Q4": (10, 11, 12)}

# 度量字段 → 用户可能说的词（语义层声明，替代各处的硬编码关键词表）。
# 只在当前类型的 measures/numeric 里查，所以同名不同义不会冲突：
# "营收" 在 product 上落到 revenue_2026，在 revenue_monthly 上落到 total_amount。
# P3：语义层扩展（新增声明见 kg_semantic_ext.py；已存在类型保持原声明，不覆盖）
for _k, _v in SEMANTIC_EXTRA.items():
    SEMANTIC.setdefault(_k, _v)

MEASURE_WORDS = {
    "amount": ("金额", "佣金", "提成"),
    "total_amount": ("金额", "总额", "营收", "收入", "销售额", "订单额"),
    "profit": ("利润", "盈利", "毛利"),
    "cost": ("成本", "费用", "原值", "花费"),
    "cost_total": ("成本", "花费", "费用"),
    "cost_amount": ("成本", "花费", "费用"),
    "quantity": ("数量", "件数", "台数"),
    "gpu_hours": ("时长", "机时"),
    "duration_h": ("时长", "耗时"),
    "accuracy": ("准确率", "精度"),
    "loss_final": ("损失",),
    "downtime_min": ("停机", "停机时长"),
    "budget": ("预算",),
    "spent": ("花费", "已花"),
    "params_billion": ("参数量",),
    "size_k": ("数据量", "大小"),
    "context_len": ("上下文",),
    "revenue_2026": ("营收", "收入", "2026 年营收", "2026年营收"),
    "revenue_2025": ("2025 年营收", "2025年营收"),
}


def measure_by_word(sem: dict, question: str) -> str | None:
    """按语义层声明的度量别名选字段，最长匹配优先。

    这是"阈值字段/度量字段该落到哪一列"的唯一口径来源，
    不再依赖散落在 spec_from_question 里的关键词元组。
    """
    cand = set(sem.get("measures") or {}) | set(sem.get("numeric") or set())
    best: tuple[str, int] | None = None
    for field in cand:
        for w in MEASURE_WORDS.get(field, ()):
            if w and w in question and (best is None or len(w) > best[1]):
                best = (field, len(w))
    return best[0] if best else None


class SpecError(ValueError):
    """spec 不合规 —— 编译期拒绝，而不是生成一条可能错的 SQL"""


def validate(spec: dict, role: str) -> dict:
    t = spec.get("object_type")
    if t not in SEMANTIC:
        raise SpecError(f"类型 {t} 未在语义层声明")
    if t not in visible_types(role):
        raise SpecError(f"角色 {role} 无权访问 {t}")
    sem = SEMANTIC[t]

    mode = (spec.get("mode") or "aggregate").lower()
    if mode not in ("aggregate", "objects", "compare"):
        raise SpecError(f"mode={mode} 非法（可选：aggregate / objects / compare）")
    limit = spec.get("limit", 20)
    if not isinstance(limit, int) or isinstance(limit, bool) or not (1 <= limit <= 200):
        raise SpecError(f"limit={limit!r} 必须是 1–200 的整数")

    # compare 模式：同一对象上的两条关系各自聚合后比较
    # 例：每个客户的合同总额 vs 订单总额（关联对象聚合比较）
    # 关系可以是多跳（客户 ← 订单 → 订单行 → 产品），末端类型决定可用度量。
    if mode == "compare":
        if spec.get("group_by"):
            raise SpecError("compare 模式不支持 group_by")
        op = (spec.get("op") or "gt").lower()
        if op not in ("gt", "gte", "lt", "lte", "eq", "ne"):
            raise SpecError(f"compare.op={op} 非法")
        for side in ("left", "right"):
            d = spec.get(side)
            if not isinstance(d, dict) or set(d) - {"relation", "measure"}:
                raise SpecError(f"compare.{side} 只能含 relation/measure")
            rel_key, measure = d.get("relation"), d.get("measure")
            rel = (sem.get("relations") or {}).get(rel_key)
            if not rel:
                raise SpecError(f"compare.{side}.relation={rel_key} 未声明"
                                f"（可选：{list(sem.get('relations') or {})}）")
            hops = rel.get("hops") or []
            if not hops:
                raise SpecError(f"{rel_key} 没有声明关系路径")
            last = hops[-1]
            last_rev = (last[3] == "rev") if len(last) > 3 else bool(rel.get("reverse"))
            target = last[1] if last_rev else last[2]
            tsem = SEMANTIC.get(target) or {}
            if measure not in (tsem.get("measures") or {}):
                raise SpecError(f"{target} 未声明度量 {measure}")
        for f in spec.get("filters", []):
            _validate_filter(f, sem)
        return {"mode": mode, "agg": "count", "measure": None, "group_by": None,
                "sem": sem, "sort": {}, "limit": limit, "op": op}

    # objects 模式：返回对象列表（可按自身数值字段排序），用于"预算最高的三个项目"
    if mode == "objects":
        if spec.get("group_by"):
            raise SpecError("objects 模式不支持 group_by")
        sort = spec.get("sort") or {}
        if sort:
            sf = sort.get("field")
            sd = (sort.get("direction") or "desc").lower()
            if sd not in ("asc", "desc"):
                raise SpecError(f"sort.direction={sd} 非法（可选：asc / desc）")
            if not sf:
                raise SpecError("sort 需要 field")
            if sf not in sem["numeric"] and sf != (sem.get("time_field") or "") \
                    and sf != "object_id":
                raise SpecError(f"sort.field={sf} 未声明（可选：{sorted(sem['numeric'])} + time/object_id）")
        for f in spec.get("filters", []):
            _validate_filter(f, sem)
        return {"mode": mode, "agg": "count", "measure": None,
                "group_by": None, "sem": sem, "sort": sort, "limit": limit}

    grp = spec.get("group_by")
    if grp is not None and not isinstance(grp, str):
        raise SpecError("group_by 必须是字符串")
    if grp and grp not in sem["dimensions"]:
        raise SpecError(f"group_by={grp} 不是 {t} 的声明维度（可选：{list(sem['dimensions'])}）")

    agg = (spec.get("agg") or "count").lower()
    if agg not in ("count", "sum", "avg", "max", "min"):
        raise SpecError(f"不支持的聚合 {agg}")
    measure = spec.get("measure")
    if agg != "count":
        if not measure:
            raise SpecError(f"聚合 {agg} 需要 measure")
        if measure not in sem["measures"]:
            raise SpecError(f"measure={measure} 未声明（可选：{list(sem['measures'])}）")

    for f in spec.get("filters", []):
        _validate_filter(f, sem)
    return {"mode": mode, "agg": agg, "measure": measure, "group_by": grp,
            "sem": sem, "sort": {}, "limit": limit}


def _validate_filter(f: dict, sem: dict) -> None:
    """过滤字段/算子校验（聚合与 objects 模式共用）。"""
    field, op = f.get("field"), f.get("op")
    if field in sem["numeric"]:
        if op not in OPS and op != "between":
            raise SpecError(f"数值字段 {field} 不支持 {op}")
    elif field in sem["dimensions"]:
        if op not in ("eq", "ne", "in", "not_in", "like"):
            raise SpecError(f"维度字段 {field} 不支持 {op}")
    elif isinstance(field, str) and field.endswith("_name"):
        rel = field[: -len("_name")]
        if rel not in sem["relations"]:
            raise SpecError(f"{field} 没有对应关系路径（已声明：{list(sem['relations'])}）")
    else:
        raise SpecError(f"过滤字段 {field} 未声明")


def _relation_chain(hops: list, root_alias: str, rel: dict,
                    prefix: str, seen_alias: set | None = None) -> tuple[str, str]:
    """沿 hops 拼出 JOIN 链，返回 (JOIN 片段, 末端别名)。

    聚合查询与 compare 子查询共用同一套路径逻辑，保证"客户→订单→订单行→产品"
    这类多跳在两种模式下的行为完全一致。
    """
    joins: list[str] = []
    alias = None
    for i, hop in enumerate(hops):
        rel_type, ft, tt = hop[0], hop[1], hop[2]
        rev = (hop[3] == "rev") if len(hop) > 3 else bool(rel.get("reverse"))
        prev = root_alias if alias is None else alias
        alias = f"{prefix}{i}"
        if seen_alias is not None:
            if alias in seen_alias:
                alias = f"{alias}_"
            seen_alias.add(alias)
        if rev:
            joins.append(
                f"JOIN relation_instance r_{alias} ON r_{alias}.from_type='{ft}' "
                f"AND r_{alias}.to_type='{tt}' AND r_{alias}.to_id={prev}.object_id "
                f"AND r_{alias}.relation_type='{rel_type}' "
                f"JOIN object_instance {alias} ON {alias}.object_type='{ft}' "
                f"AND {alias}.object_id=r_{alias}.from_id")
        else:
            joins.append(
                f"JOIN relation_instance r_{alias} ON r_{alias}.from_type='{ft}' "
                f"AND r_{alias}.from_id={prev}.object_id AND r_{alias}.relation_type='{rel_type}' "
                f"JOIN object_instance {alias} ON {alias}.object_type='{tt}' "
                f"AND {alias}.object_id=r_{alias}.to_id")
    return " ".join(joins), alias


def compile_sql(spec: dict, role: str) -> tuple[str, list]:
    v = validate(spec, role)
    sem = v["sem"]
    where, params = ["t.object_type = ?"], [spec["object_type"]]
    clause, cparams = perm_clause(role, alias="t")
    where.append(clause)
    params += cparams

    joins: list[str] = []
    seen_alias: set[str] = set()

    def add_relation(rel_key: str) -> str:
        """把关系路径拼成 JOIN 链，返回末端别名。

        hop 支持 4 元组 (relation_type, from_type, to_type, "rev"|"fwd")：
        多跳路径里可以"先反向再正向"（客户 ← 订单 → 订单行 → 产品）。
        """
        rel = sem["relations"][rel_key]
        chain, alias = _relation_chain(rel["hops"], "t", rel, rel_key, seen_alias)
        joins.append(chain)
        return alias

    # 先应用类型级默认口径（如 employee 默认只在职）
    # 只在这条查询"本来就有过滤/分组"时才加：问"有多少个员工"要的是在册总数，
    # 问"研发中心有多少人""各部门分布"才该按在职算
    for df in ((sem.get("default_filters") or [])
               if (spec.get("filters") or spec.get("group_by")) else []):
        if df["op"] == "eq":
            where.append(f"json_extract(t.properties,'$.{df['field']}') = ?")
            params.append(str(df["value"]))

    for f in spec.get("filters", []):
        field, op, val = f["field"], f["op"], f.get("value")
        if field.endswith("_name"):
            rel_key = field[: -len("_name")]
            alias = add_relation(rel_key)
            rel_meta = sem["relations"][rel_key]
            name_field = rel_meta.get("name_field", "name")
            if rel_meta.get("name_source") == "column":
                # 部门这类实体的中文名在 name 列，不在 properties 里
                where.append(f"{alias}.name LIKE ?")
            else:
                where.append(f"json_extract({alias}.properties,'$.{name_field}') LIKE ?")
            params.append(f"%{val}%")
        elif field in sem["numeric"]:
            expr = f"CAST(json_extract(t.properties,'$.{field}') AS REAL)"
            if op == "between":
                where.append(f"{expr} BETWEEN ? AND ?"); params += [val[0], val[1]]
            else:
                where.append(f"{expr} {OPS[op]} ?"); params.append(val)
        else:
            expr = f"json_extract(t.properties,'$.{field}')"
            if op in ("in", "not_in"):
                neg = "NOT " if op == "not_in" else ""
                where.append(f"{expr} {neg}IN ({','.join('?' * len(val))})"); params += list(val)
            elif op == "like":
                where.append(f"{expr} LIKE ?"); params.append(f"%{val}%")
            else:
                where.append(f"{expr} {OPS[op]} ?"); params.append(val)

    tf = spec.get("time") or {}
    # 营收按月分区：任何入口（规则或模型翻译）缺省都必须取当年，
    # 否则会把 2025+2026 直接相加（模型翻译路径曾答出 87.30 亿）。
    if spec["object_type"] == "revenue_monthly" and not tf.get("year"):
        tf = {**tf, "year": date.today().year}
    ym = sem.get("time_mode") == "year_month"
    if tf.get("year"):
        if ym:
            where.append("CAST(json_extract(t.properties,'$.year') AS INTEGER) = ?")
            params.append(int(tf["year"]))
        else:
            where.append("t.effective_from LIKE ?"); params.append(f"{tf['year']}%")
    if tf.get("quarter") in QUARTER_MONTHS:
        if ym:
            where.append("CAST(json_extract(t.properties,'$.month') AS INTEGER) IN (?,?,?)")
            params += list(QUARTER_MONTHS[tf["quarter"]])
        else:
            where.append("SUBSTR(t.effective_from,6,2) IN (?,?,?)")
            params += [f"{m:02d}" for m in QUARTER_MONTHS[tf["quarter"]]]
    elif tf.get("month"):
        # 单月（"2026年3月新增客户"）
        if ym:
            where.append("CAST(json_extract(t.properties,'$.month') AS INTEGER) = ?")
            params.append(int(tf["month"]))
        else:
            where.append("SUBSTR(t.effective_from,6,2) = ?")
            params.append(f"{int(tf['month']):02d}")

    # compare 模式：两侧关系各自聚合，比较后返回对象列表
    # 子查询以 src（= 当前对象）为起点，沿声明的 hop 链走到末端取度量，
    # 因此单跳与多跳（客户 ← 订单 → 订单行 → 产品）共用同一套路径逻辑。
    if v["mode"] == "compare":
        def _side(side: str) -> str:
            d = spec[side]
            rel = sem["relations"][d["relation"]]
            chain, end = _relation_chain(rel["hops"], "src", rel, f"c{side}_")
            # 末端对象去重：多跳时同一产品会被多份订单反复命中，
            # 直接 SUM 会把它的营收重复计入（单跳不受影响）
            return (f"(SELECT SUM(x.v) FROM ("
                    f"SELECT DISTINCT {end}.object_id AS oid, "
                    f"CAST(json_extract({end}.properties,'$.{d['measure']}') AS REAL) AS v "
                    f"FROM object_instance src {chain} "
                    f"WHERE src.object_id = t.object_id) x)")

        op_sql = OPS[v["op"]]
        inner = (f"SELECT t.object_id, t.name, t.properties, {_side('left')} AS v_left, "
                 f"{_side('right')} AS v_right FROM object_instance t "
                 f"WHERE {' AND '.join(where)}")
        sql = (f"SELECT * FROM ({inner}) WHERE v_left IS NOT NULL AND v_right IS NOT NULL "
               f"AND v_left {op_sql} v_right "
               f"ORDER BY ABS(v_left - v_right) DESC LIMIT 500")
        return sql, params

    # objects 模式：返回对象列表（可按自身数值字段/时间排序）
    if v["mode"] == "objects":
        sort = v.get("sort") or {}
        sf = sort.get("field")
        direction = "DESC" if (sort.get("direction") or "desc").lower() == "desc" else "ASC"
        if sf == "object_id":
            order = f"t.object_id {direction}"
        elif sf and sf == (sem.get("time_field") or ""):
            order = f"COALESCE(t.effective_from,'') {direction}"
        elif sf:
            order = f"CAST(json_extract(t.properties,'$.{sf}') AS REAL) {direction}"
        else:
            order = "COALESCE(t.effective_from,'') DESC"
        sql = (f"SELECT DISTINCT t.object_type, t.object_id, t.name, t.properties, t.effective_from "
               f"FROM object_instance t {' '.join(joins)} "
               f"WHERE {' AND '.join(where)} ORDER BY {order}, t.object_id ASC LIMIT ?")
        params.append(v["limit"])
        return sql, params

    if v["agg"] == "count":
        select = "COUNT(*) AS value"
        expr = None
    else:
        expr = f"CAST(json_extract(t.properties,'$.{v['measure']}') AS REAL)"
        select = f"{v['agg'].upper()}({expr}) AS value"

    group_clause = ""
    if v["group_by"]:
        # 虚拟维度（gpu_model）：SQL 只能按底层编码（gpu_code）分组，
        # 型号映射与合并放在 run() 里做，否则同一个型号会被拆成多行。
        vd = (sem.get("virtual_dims") or {}).get(v["group_by"])
        gfield = (vd or {}).get("via") or v["group_by"]
        gexpr = f"json_extract(t.properties,'$.{gfield}')"
        select += f", {gexpr} AS grp"
        if vd and v["agg"] == "avg":
            # 多个编码合并成一个型号后，平均必须按记录数加权；
            # 先取 SUM/COUNT，run() 合并完再相除，避免"各池均值的均值"这种错算
            select += f", SUM({expr}) AS v_sum, COUNT({expr}) AS v_cnt"
        direction = "DESC" if spec.get("order", "desc") == "desc" else "ASC"
        group_clause = f" GROUP BY grp ORDER BY value {direction}"

    sql = (f"SELECT {select} FROM object_instance t {' '.join(joins)} "
           f"WHERE {' AND '.join(where)}{group_clause} LIMIT ?")
    # 虚拟维度要先取够编码再合并，否则"按 GPU 型号"会被 24 个资源池挤掉尾部的型号
    n = int(spec.get("limit", 20))
    params.append(n * 10 if v.get("group_by") and
                  (sem.get("virtual_dims") or {}).get(v["group_by"]) else n)
    return sql, params


def follow_relation(role: str, src_type: str, src_id: str, target_type: str,
                    limit: int = 20) -> dict | None:
    """沿语义层声明的单跳关系，从 src 走到 target，返回目标对象列表。

    这是「字节跳动的合同」这类问题的正确解法：返回**关联对象**，
    而不是把客户自己当成答案。多跳（3 跳）暂不支持，交给规划器。
    """
    sem = SEMANTIC.get(src_type)
    rel = ((sem or {}).get("relations") or {}).get(target_type)
    if not rel:
        return None
    if src_type not in visible_types(role) or target_type not in visible_types(role):
        return None
    hops = rel.get("hops") or []
    if len(hops) != 1:
        return None
    rel_type, ft, tt = hops[0]

    clause, params = perm_clause(role, alias="o")
    if rel.get("reverse"):
        join = (f"JOIN relation_instance r ON r.from_type='{ft}' AND r.to_type='{tt}' "
                f"AND r.to_id=s.object_id AND r.relation_type=? "
                f"JOIN object_instance o ON o.object_type='{ft}' AND o.object_id=r.from_id")
    else:
        join = (f"JOIN relation_instance r ON r.from_type='{ft}' AND r.from_id=s.object_id "
                f"AND r.relation_type=? "
                f"JOIN object_instance o ON o.object_type='{tt}' AND o.object_id=r.to_id")
    sql = (f"SELECT o.object_type, o.object_id, o.name, o.properties, o.effective_from "
           f"FROM object_instance s {join} "
           f"WHERE s.object_type=? AND s.object_id=? AND {clause} LIMIT ?")
    count_sql = (f"SELECT COUNT(*) FROM object_instance s {join} "
                 f"WHERE s.object_type=? AND s.object_id=? AND {clause}")

    con = get_db()
    try:
        rows = [dict(r) for r in con.execute(
            sql, (rel_type, src_type, src_id, *params, limit)).fetchall()]
        # 总数单独算：列表有 LIMIT，不能拿它当总数（曾出现"共 20 条"其实有 41 条）
        total = con.execute(
            count_sql[:-len(" LIMIT ?")] if "LIMIT" in count_sql else count_sql,
            (rel_type, src_type, src_id, *params)).fetchone()[0]
    finally:
        con.close()
    return {"relation": rel_type, "label": rel.get("label", target_type),
            "count": total, "rows": rows} if rows else None


GROUP_HINTS = ("按", "各", "分", "每个", "不同", "分别")
SUM_HINTS = ("总额", "总金额", "合计", "加起来", "总计", "总和")


def dimension_value_filter(otype: str, question: str,
                           sem: dict | None = None) -> dict | None:
    """“试用合同 / 框架合同”：问题里点名了维度取值时给出等值过滤。

    只认“取值里带类型中文名”的写法（合同类的 试用合同 / 框架合同），
    避免把行业、渠道这类普通取值也当成过滤条件，改变既有口径。
    """
    sem = sem or SEMANTIC.get(otype) or {}
    label = sem.get("label") or ""
    dims = sem.get("dimensions") or {}
    best: tuple[str, str] | None = None
    con = get_db()
    try:
        for field in dims:
            if field == "status" or not re.fullmatch(r"[a-z_]+", field):
                continue
            vals = [r[0] for r in con.execute(
                f"SELECT DISTINCT json_extract(properties, '$.{field}') "
                f"FROM object_instance WHERE object_type=? "
                f"AND json_extract(properties, '$.{field}') IS NOT NULL",
                (otype,))]
            for v in vals:
                s = str(v)
                if len(s) < 2 or s not in question:
                    continue
                if label and label not in s:
                    continue
                if best is None or len(s) > len(best[1]):
                    best = (field, s)
    finally:
        con.close()
    if best:
        return {"field": best[0], "op": "eq", "value": best[1]}
    return None


def spec_from_question(question: str, parsed: dict, role: str) -> dict | None:
    """把自然语言压成 QuerySpec（受约束的那一层）。

    只做现有语义层能覆盖的事：选类型、选分组维度、选过滤、选时间、选聚合。
    匹配不到就返回 None，交给原有策略 —— 不猜、不兜底。
    """
    vis = visible_types(role)
    # 只在「问数量/分组/合计/对象级极值」时接管：否则会抢走"合同到期提醒"
    # "风险最高"这类有专门口径的问题（实测不收紧时校准从 98 掉到 73）。
    # 对象级极值（"营收最高的产品是哪个"）靠"度量词 + 最高级"识别，
    # 而"风险最高"的"风险"不在度量词表里，所以不会被误接管。
    _all_measure_words = {w for ws in MEASURE_WORDS.values() for w in ws}
    if not any(k in question for k in ("多少", "几个", "共", "合计", "总计",
                                       "分布", "占比", "按", "各", "最多", "平均",
                                       "还有哪些", "都有哪些")) \
            and not any(h in question for h in SUM_HINTS) \
            and not (re.search(r"最高|最大|最强|最好", question)
                     and any(w in question for w in _all_measure_words)):
        return None
    intent = str(parsed.get("intent") or "")
    if intent and not (intent.startswith("aggregate") or intent in ("list", "ranking")):
        return None
    cand = [parsed.get("type_hint")] + [e["type"] for e in (parsed.get("type_words") or [])]
    # 指标别名可能指向另一张表："各产品线营收" 的 type_hint 是 product（"产品"先命中），
    # 但营收挂在 revenue_monthly 上，"产品线" 正是它的维度 → 把指标指向的类型补进候选。
    _m = metric_for(question)
    _metric_type = _m[1].get("object_type") if _m else None
    if _metric_type and _metric_type in SEMANTIC:
        cand.append(_metric_type)
    # 优先选"能命中问题里提到的分组维度"的类型：
    # "各部门员工分布" 的 type_hint 是 department（因为"部门"是部门的关键词），
    # 但 department 没有"部门"这个维度，employee 才有 → 必须让 employee 优先
    def _dim_hit(t: str) -> bool:
        for _k, _cn in ((SEMANTIC.get(t) or {}).get("dimensions") or {}).items():
            if _cn and _cn in question:
                return True
        return False
    # 维度命中 > 问题点名的类型 > 指标表兜底
    _type_words = {e["type"] for e in (parsed.get("type_words") or [])}
    cand = sorted([t for t in cand if t],
                  key=lambda t: (not _dim_hit(t), t not in _type_words,
                                 t != _metric_type))
    otype = next((t for t in cand if t in vis and t in SEMANTIC), None)
    if not otype:
        return None
    sem = SEMANTIC[otype]
    q = question

    spec: dict = {"object_type": otype, "agg": "count"}

    # 分组维度：问题里出现某个维度的中文名（"各状态""按行业""类别分布"）
    # "还有哪些部门 / 都有哪些行业"是省略式分组问法：列维度取值 = group_by 该维度，
    # 不能答成全局合计（曾把"资产原值还有哪些部门"答成"资产合计 0.13 亿元"）。
    wants_group = (any(h in q for h in GROUP_HINTS) or "分布" in q
                   or (bool(re.search(r"哪些|哪几个|哪几种", q)) and _dim_hit(otype)))
    top_one = ("最多" in q or "哪个部门" in q or "哪个行业" in q or "谁最多" in q
               or "哪个产品" in q or "哪款产品" in q)

    # 对象级极值："营收最高的产品是哪个"——没有分组维度，但有度量，
    # 按该度量倒序取第一名（product.revenue_2026 这类单对象指标）
    if (not wants_group and re.search(r"最高|最大|最强|最好", q)
            and not any(cn and cn in q for cn in sem["dimensions"].values())):
        _mw = measure_by_word(sem, q)
        if _mw and _mw in sem["measures"]:
            _s = {"mode": "objects", "object_type": otype,
                  "sort": {"field": _mw, "direction": "desc"}, "limit": 1}
            from dsh.kg_config import _has_explicit_time
            _tf = parsed.get("time_filter") or {}
            if _tf.get("year") and _has_explicit_time(question):
                _s["time"] = {"year": _tf["year"], "quarter": _tf.get("quarter"),
                              "month": _tf.get("month")}
            return _s

    if wants_group or top_one:
        for key, cn in sem["dimensions"].items():
            if cn and cn in q:
                spec["group_by"] = key
                break
        if "group_by" not in spec:
            # "营收最高的产品是哪个"：没有分组维度，但有度量且问的是对象级极值
            # → objects 模式按该度量倒序取第一名（product.revenue_2026 这类）
            _mw = measure_by_word(sem, q)
            if _mw and _mw in sem["measures"]:
                return {"mode": "objects", "object_type": otype,
                        "sort": {"field": _mw, "direction": "desc"}, "limit": 1}
            # 没点名维度 → 不猜，交给旧策略（它们有各自的历史口径）
            return None
        if top_one:
            spec["limit"] = 1
            spec["top"] = True

    # 状态过滤：'已发放的佣金有多少' 必须真的按 status 筛，
    # 否则会答成"佣金共 739 条"（全部状态），看起来像对、其实没筛
    if "status" in (sem.get("dimensions") or {}):
        _con = get_db()
        try:
            _vals = [r[0] for r in _con.execute(
                "SELECT DISTINCT json_extract(properties,'$.status') FROM object_instance "
                "WHERE object_type=? AND json_extract(properties,'$.status') IS NOT NULL",
                (otype,))]
        finally:
            _con.close()
        _hit = next((v for v in _vals if v and v in question), None)
        if _hit:
            spec.setdefault("filters", []).append(
                {"field": "status", "op": "eq", "value": _hit})

    # 维度取值过滤："试用合同有几个" 必须按 cont_type 筛，
    # 否则会答成"合同共 400 条"（全部类型），看起来像对、其实没筛
    _dim_filter = dimension_value_filter(otype, question, sem)
    if _dim_filter and not any(f.get("field") == _dim_filter["field"]
                               for f in spec.get("filters") or []):
        spec.setdefault("filters", []).append(_dim_filter)

    # 缺陷「活跃/未关闭」口径：status NOT IN (Closed, Cancelled)。
    # 只在问题显式说"活跃/未关闭"时加，否则"Bug 状态分布"会丢掉 Closed 这一组。
    if (otype == "bug" and any(w in question for w in ("活跃", "未关闭", "没关闭",
                                                       "未修复", "没修复"))
            and not any(f.get("field") == "status" for f in spec.get("filters") or [])):
        spec.setdefault("filters", []).append(
            {"field": "status", "op": "not_in", "value": ["Closed", "Cancelled"]})

    # 数值过滤：超过/大于/不到/不足/至少 N（万/亿/小时/分钟/天）
    import re as _re
    m = _re.search(r"(不超过|不低于|不少于|不到|不足|超过|大于|高于|低于|小于|多于|少于|至少)"
                   r"\s*([\d.]+)\s*(万|亿|小时|分钟|天)?", q)
    _threshold_asked = False
    if m and sem["numeric"]:
        num = float(m.group(2))
        if m.group(3) == "万":
            num *= 1e4
        elif m.group(3) == "亿":
            num *= 1e8
        # "不到/以下"在业务口径里按含边界（<=）处理，与生成评测的真值一致
        op = {"超过": "gt", "大于": "gt", "高于": "gt", "多于": "gt",
              "低于": "lt", "小于": "lt", "少于": "lt", "不足": "lt",
              "不到": "lte", "不超过": "lte",
              "不低于": "gte", "不少于": "gte", "至少": "gte"}[m.group(1)]
        # 阈值字段按语义层声明的度量别名选，不取 set 的第一个：
        # "合同金额超过 100 万" 曾经随机落到别的数值字段上。
        _num_field = measure_by_word(sem, q)
        if not _num_field:
            _num_field = next((f for f in ("total_amount", "amount", "cost",
                                           "cost_total", "cost_amount", "budget",
                                           "spent", "quantity", "downtime_min",
                                           "duration_h", "gpu_hours", "accuracy",
                                           "size_k", "params_billion", "loss_final")
                               if f in sem["numeric"]), None)
        if _num_field:
            # 时间单位换算："停机超过2小时" → downtime_min > 120（分钟）
            _u = m.group(3)
            if _num_field == "downtime_min":
                num = num * {"小时": 60, "天": 1440}.get(_u, 1)
            elif _num_field in ("duration_h", "gpu_hours") and _u == "分钟":
                num /= 60
            spec["filters"] = [{"field": _num_field, "op": op, "value": num}]
            # "超过 X 的有多少/哪些"问的是条数，不是金额合计
            _threshold_asked = bool(re.search(r"多少|几个|哪些|几条", q))

    # "签了多少合同" 问的是份数，不是签约额 —— 数量词优先于指标别名。
    # 早先直接采纳 metric_for，会把"今年签了多少合同"答成 41.46 亿元。
    # 同理"月度营收有多少条记录"问的是行数，不能被"营收"抢成求和。
    _countish = bool(re.search(r"多少|几个|几份|几条|几家|几名|数量|总数", q))
    _moneyish = bool(re.search(r"金额|总额|营收|收入|利润|盈利|赚|成本|花费|预算|费用|投入|多少钱|万元|亿元|占比", q))
    _explicit_rows = bool(re.search(r"多少\s*(条|个|份|笔|家|名|起|组)", q)) or "总数" in q
    # 分组问"数量"（"按产品线统计月度营收数量"）问的是行数，不是数值字段求和
    _ask_count = (_explicit_rows or _threshold_asked
                  or (wants_group and "数量" in q)
                  or (_countish and not _moneyish))

    # 度量优先走指标口径表："三季度赚了多少" 的 "赚了多少" 已经是 profit 别名，
    # 靠零散关键词（利润/盈利）判断会漏掉，退化成"数条数"。
    _m2 = metric_for(question)
    if not _ask_count and _m2 and _m2[1].get("object_type") == otype:
        _f = _m2[1].get("field")
        if _f in sem["measures"]:
            spec["agg"] = "sum"
            spec["measure"] = _f

    # 度量兜底：语义层 MEASURE_WORDS 声明的别名优先，口径表/硬编码只做补充。
    # 这样"营收最高的产品"能落到 product.revenue_2026，而不是 revenue_monthly。
    _measure_hint = None
    if not _ask_count and "measure" not in spec:
        _measure_hint = measure_by_word(sem, q)
        if not _measure_hint:
            if any(w in q for w in ("成本", "花费", "费用")):
                _measure_hint = next((f for f in ("cost", "cost_total", "cost_amount", "spent")
                                      if f in sem["measures"]), None)
            elif "时长" in q:
                _measure_hint = next((f for f in ("duration_h", "gpu_hours")
                                      if f in sem["measures"]), None)
            elif "金额" in q and "total_amount" in sem["measures"]:
                _measure_hint = "total_amount"
            elif "损失" in q and "loss_final" in sem["measures"]:
                _measure_hint = "loss_final"
            elif "数量" in q and "quantity" in sem["measures"]:
                _measure_hint = "quantity"
            elif "预算" in q and "budget" in sem["measures"]:
                _measure_hint = "budget"
            elif "花费" in q and "spent" in sem["measures"]:
                _measure_hint = "spent"
        if _measure_hint and _measure_hint in sem["measures"]:
            spec["agg"] = "sum"
            spec["measure"] = _measure_hint

    # 聚合：总额/合计 → SUM
    if any(h in q for h in SUM_HINTS) and sem["measures"] and "measure" not in spec:
        spec["agg"] = "sum"
        spec["measure"] = next(iter(sem["measures"]))

    # "平均"是聚合方式，不是另一个指标：有度量就改成 AVG
    if "平均" in q and spec.get("measure"):
        spec["agg"] = "avg"

    tf = parsed.get("time_filter") or {}
    # 只有问题里真的说了时间才加时间过滤：parse_question 会顺带给默认年份，
    # 盲目使用会把"有多少份合同"算成"2026 年有多少份合同"
    from dsh.kg_config import _has_explicit_time
    if tf.get("year") and _has_explicit_time(question):
        spec["time"] = {"year": tf["year"], "quarter": tf.get("quarter"),
                        "month": tf.get("month")}
    # 营收按月分区：不指定年份会把 2025+2026 直接相加，没有业务含义，
    # 所以缺省取当年（与"今年营收多少"的口径保持一致）
    if spec["object_type"] == "revenue_monthly" and "time" not in spec:
        spec["time"] = {"year": tf.get("year") or date.today().year}

    if "limit" not in spec:
        spec["limit"] = 30 if spec.get("group_by") else 10
    try:
        validate(spec, role)
    except SpecError:
        return None
    return spec


def _merge_virtual(rows: list[dict], vd: dict, agg: str) -> list[dict]:
    """把按编码分组的行按映射值合并（gpu_code → gpu_pool.model）。

    合并规则必须与聚合口径一致：count/sum 相加、max/min 取极值、
    avg 用 SUM/COUNT 加权（直接对均值再取均值是错的）。
    """
    table, expr = vd["map"]
    con = get_db()
    try:
        mapping = {r[0]: r[1] for r in con.execute(
            f"SELECT object_id, {expr} FROM object_instance WHERE object_type=?",
            (table,))}
    finally:
        con.close()

    out: dict[str, dict] = {}
    for r in rows:
        key = mapping.get(r.get("grp"), r.get("grp"))
        if not key:
            continue
        cur = out.get(key)
        if cur is None:
            cur = dict(r)
            cur["grp"] = key
            if "v_sum" in cur:
                cur["_sum"] = cur.get("v_sum") or 0
                cur["_cnt"] = cur.get("v_cnt") or 0
            out[key] = cur
            continue
        if "v_sum" in r:
            cur["_sum"] += r.get("v_sum") or 0
            cur["_cnt"] += r.get("v_cnt") or 0
        elif agg in ("count", "sum"):
            cur["value"] = (cur.get("value") or 0) + (r.get("value") or 0)
        elif agg == "max":
            cur["value"] = max(cur.get("value") or 0, r.get("value") or 0)
        elif agg == "min":
            cur["value"] = min(cur.get("value") if cur.get("value") is not None else float("inf"),
                               r.get("value") if r.get("value") is not None else float("inf"))

    merged = []
    for r in out.values():
        if "_sum" in r:
            cnt = r.pop("_cnt", 0)
            sm = r.pop("_sum", 0)
            r["value"] = (sm / cnt) if cnt else None
        r.pop("v_sum", None)
        r.pop("v_cnt", None)
        merged.append(r)
    merged.sort(key=lambda x: (x.get("value") is None, -(x.get("value") or 0)))
    return merged


def run(spec: dict, role: str) -> list[dict]:
    sql, params = compile_sql(spec, role)
    con = get_db()
    try:
        rows = [dict(r) for r in con.execute(sql, params).fetchall()]
        # 维度值映射：把 DEP-004 这类编码翻成中文名，用户不该看到编码
        grp = spec.get("group_by")
        sem = SEMANTIC.get(spec.get("object_type"), {})
        vd = (sem.get("virtual_dims") or {}).get(grp)
        if vd and rows and "grp" in rows[0]:
            return _merge_virtual(rows, vd, (spec.get("agg") or "count").lower())
        vmap = (sem.get("value_maps") or {}).get(grp)
        if vmap and rows and "grp" in rows[0]:
            table, field = vmap
            mapping = {r[0]: r[1] for r in con.execute(
                f"SELECT object_id, {field} FROM object_instance WHERE object_type=?", (table,))}
            for r in rows:
                if r.get("grp"):
                    r["grp"] = mapping.get(r["grp"], r["grp"])
        return rows
    finally:
        con.close()


# ============================================================
# 对比用例：spec 与现有引擎跑同一批问题
# ============================================================
CASES = [
    ("今年签了多少合同", "boss",
     {"object_type": "contract", "agg": "count", "time": {"year": 2026}}),
    ("合同金额超过1000万的有哪些", "sales",
     {"object_type": "contract", "agg": "count",
      "filters": [{"field": "total_amount", "op": "gt", "value": 10000000}]}),
    ("合同状态分布", "sales",
     {"object_type": "contract", "agg": "count", "group_by": "status"}),
    ("字节跳动的合同", "sales",
     {"object_type": "contract", "agg": "count",
      "filters": [{"field": "customer_name", "op": "like", "value": "字节跳动"}]}),
    ("有多少个客户", "boss",
     {"object_type": "customer", "agg": "count"}),
    ("各行业的客户分布", "sales",
     {"object_type": "customer", "agg": "count", "group_by": "industry"}),
    ("有多少订单", "boss", {"object_type": "order", "agg": "count"}),
    ("订单总额", "sales",
     {"object_type": "order", "agg": "sum", "measure": "total_amount"}),
    ("字节跳动的订单", "sales",
     {"object_type": "order", "agg": "count",
      "filters": [{"field": "customer_name", "op": "like", "value": "字节跳动"}]}),
    ("有多少员工", "admin", {"object_type": "employee", "agg": "count"}),
    ("各部门员工分布", "admin",
     {"object_type": "employee", "agg": "count", "group_by": "dept_code"}),
    ("研发中心有多少人", "admin",
     {"object_type": "employee", "agg": "count",
      "filters": [{"field": "department_name", "op": "like", "value": "研发中心"}]}),
    ("有多少个模型", "rd", {"object_type": "model", "agg": "count"}),
    ("各模型类别分布", "rd",
     {"object_type": "model", "agg": "count", "group_by": "category"}),
]


def _fmt(rows: list[dict]) -> str:
    if not rows:
        return "0 行"
    if len(rows) == 1 and "grp" not in rows[0]:
        v = rows[0]["value"]
        return f"{v:,.0f}" if isinstance(v, (int, float)) else str(v)
    return " / ".join(f"{r.get('grp')}:{r['value']}" for r in rows[:4])


def _compare(spec_fmt: str, rows: list[dict], eng_text: str) -> bool:
    """比 spec 与引擎答案：
    · spec 是标量 → 引擎文本里必须出现这个数（容忍千分位）
    · spec 是分组 → 引擎文本里必须出现至少两个组名
    """
    if not rows:
        return "0" in eng_text or "0 条" in eng_text
    if len(rows) == 1 and "grp" not in rows[0]:
        v = rows[0]["value"]
        if not isinstance(v, (int, float)):
            return str(v) in eng_text
        target = f"{v:,.0f}"
        return target in eng_text or str(int(v)) in eng_text.replace(",", "")
    groups = [str(r.get("grp")) for r in rows if r.get("grp")]
    return sum(1 for g in groups if g in eng_text) >= 2


def main():
    if "--rules" in sys.argv:
        bad = [
            ("字段没声明", {"object_type": "contract", "agg": "count",
                           "filters": [{"field": "sign_date", "op": "gt", "value": 1}]}),
            ("维度没声明", {"object_type": "contract", "agg": "count", "group_by": "module"}),
            ("度量没声明", {"object_type": "contract", "agg": "sum", "measure": "profit"}),
            ("关系没声明", {"object_type": "contract", "agg": "count",
                           "filters": [{"field": "employee_name", "op": "like", "value": "x"}]}),
            ("越权", {"object_type": "salary_record", "agg": "count"}),
        ]
        for name, spec in bad:
            try:
                run(spec, "sales")
                print(f"  ❌ {name}: 竟然放行")
            except SpecError as e:
                print(f"  ✅ {name}: {e}")
        return 0

    from dsh import main as M

    print(f"{'问题':<24}{'spec':<22}{'现有引擎':<26}{'一致'}")
    print("-" * 84)
    agree = 0
    for q, role, spec in CASES:
        try:
            rows = run(spec, role)
            s = _fmt(rows)
        except SpecError as e:
            rows, s = [], f"拒绝:{e}"[:20]
        r = M.graph_qa(q, role)
        lines = (r["answer"] or "").splitlines()
        eng = next((ln.strip() for ln in lines if any(ch.isdigit() for ch in ln)), lines[0][:24])
        same = _compare(s, rows, r["answer"] or "")
        agree += bool(same)
        print(f"{q:<24}{s[:20]:<22}{eng[:24]:<26}{'✅' if same else '❌'}")
    print("-" * 84)
    print(f"一致 {agree}/{len(CASES)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

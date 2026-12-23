# -*- coding: utf-8 -*-
"""V5 指标/业务语义驱动的图表推荐辅助。

不修改任何数值，只根据项目指标字典（新数据/指标字典.yaml）、问题/标题/SQL 语义和
数据形态，给出更贴合业务含义的推荐图表类型与说明，供 blocks.py 组装 ChartSpec。
"""
from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
METRIC_DICT = ROOT / "新数据" / "指标字典.yaml"

_VALID_TYPES = {
    "bar", "horizontalBar", "line", "area", "donut", "pie",
    "stackedBar", "groupedBar", "scatter", "radar", "heatmap", "funnel", "gauge",
}

SHARE_WORDS = ("占比", "构成", "份额", "比例", "分布", "百分比", "结构", "贡献")
RANK_WORDS = ("排名", "top", "前", "排序", "最多", "最少", "排行")
FUNNEL_WORDS = ("漏斗", "转化", "转化率", "阶段转化")
SCATTER_WORDS = ("散点", "相关性", "关系")
HEATMAP_WORDS = ("热力", "矩阵", "交叉")
RADAR_WORDS = ("雷达", "多维", "能力对比")
TARGET_WORDS = (
    "预算", "目标", "计划", "编制", "达成", "执行率", "完成率", "偏差", "差距", "差异",
    "budget", "target", "plan", "quota", "actual", "variance", "headcount",
)
COMPARE_WORDS = ("对比", "比较", "同比", "环比", " vs ", "较", "差异", "偏差", "差距")
RATE_WORDS = ("率", "占比", "比例", "百分比", "margin", "rate", "ratio", "pct", "percent", "cover")

# 项目指标别名：把常见自然语言问法映射到 指标字典.yaml 的 code
_METRIC_ALIASES: list[tuple[tuple[str, ...], str]] = [
    (("在职人数", "在职员工", "员工人数", "在职", "headcount"), "AD_HEAD"),
    (("预算执行", "执行率", "预算"), "BIZ_BUDGET"),
    (("部门预算",), "AD_BUDGET"),
    (("薪酬", "人均薪酬", "工资", "payroll"), "AD_PAYROLL"),
    (("收入目标", "目标达成", "达成率"), "BIZ_TARGET"),
    (("毛利率", "毛利", "gross margin"), "BIZ_GM"),
    (("净利", "净利率", "net profit"), "BIZ_NET"),
    (("营收", "营业收入", "收入", "月营收", "revenue"), "BIZ_REV_M"),
    (("回款", "回款率"), "BIZ_CASH"),
    (("开票", "开票额", "覆盖率"), "BIZ_BILL_COVER"),
    (("逾期", "逾期率"), "BIZ_OVERDUE"),
    (("top5", "top 5", "top5客户", "客户集中度"), "BIZ_TOP5"),
    (("人效", "人均营收"), "BIZ_HEAD_EFF"),
    (("项目交付", "延期", "项目状态"), "BIZ_PROJ"),
]

_SQL_HINTS: list[tuple[tuple[str, ...], str]] = [
    (("employee", "员工"), "AD_HEAD"),
    (("budget", "预算"), "BIZ_BUDGET"),
    (("salary", "薪酬"), "AD_PAYROLL"),
    (("revenue", "营收"), "BIZ_REV_M"),
    (("cash", "回款"), "BIZ_CASH"),
    (("contract", "合同"), "BIZ_PROJ"),
]


@lru_cache(maxsize=1)
def _catalog() -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    items: list[dict[str, Any]] = []
    if not METRIC_DICT.exists():
        return items, {}
    try:
        import yaml  # type: ignore

        data = yaml.safe_load(METRIC_DICT.read_text(encoding="utf-8")) or {}
    except Exception:  # noqa: BLE001
        return items, {}
    for raw in data.get("metrics") or []:
        if not isinstance(raw, dict):
            continue
        dims = raw.get("dims")
        if isinstance(dims, str):
            dims = [dims]
        tables = raw.get("tables")
        if isinstance(tables, str):
            tables = [tables]
        item = {
            "code": str(raw.get("code") or ""),
            "name": str(raw.get("name") or "").strip(),
            "panel": str(raw.get("panel") or ""),
            "grain": str(raw.get("grain") or ""),
            "dims": [str(d) for d in (dims or [])],
            "tables": [str(t) for t in (tables or [])],
            "caveat": str(raw.get("caveat") or ""),
        }
        if item["name"] or item["code"]:
            items.append(item)
    by_code = {item["code"]: item for item in items if item["code"]}
    return items, by_code


def match_metric(*texts: str) -> dict[str, Any] | None:
    """从问题/标题/SQL 中匹配项目指标字典条目；匹配不到返回 None。"""
    items, by_code = _catalog()
    joined = "\n".join(t for t in texts if t).lower()
    if not joined:
        return None
    for words, code in _METRIC_ALIASES:
        if any(word.lower() in joined for word in words):
            hit = by_code.get(code)
            if hit:
                return dict(hit)
    best: tuple[int, dict[str, Any]] | None = None
    for item in items:
        name = item["name"].lower()
        if not name:
            continue
        if name in joined:
            return dict(item)
        segments = [s for s in re.split(r"[与和及、/（）()\s]+", name) if len(s) >= 2]
        score = sum(len(seg) for seg in segments if seg.lower() in joined)
        if score and (best is None or score > best[0]):
            best = (score, item)
    if best:
        return dict(best[1])
    for words, code in _SQL_HINTS:
        if any(word.lower() in joined for word in words):
            hit = by_code.get(code)
            if hit:
                return dict(hit)
    return None


def infer_flags(text: str) -> dict[str, bool]:
    raw = text or ""
    low = raw.lower()
    return {
        "share": any(word in low for word in SHARE_WORDS),
        "rank": any(word in low for word in RANK_WORDS),
        "funnel": any(word in low for word in FUNNEL_WORDS),
        "scatter": any(word in low for word in SCATTER_WORDS),
        "heatmap": any(word in low for word in HEATMAP_WORDS),
        "radar": any(word in low for word in RADAR_WORDS),
        "target": any(word in low for word in TARGET_WORDS),
        "compare": any(word in low for word in COMPARE_WORDS),
        "rate": any(word in low for word in RATE_WORDS),
    }


def _valid(types: list[str], shape: dict[str, Any], single_row: bool) -> list[str]:
    out: list[str] = []
    for item in types:
        if item not in _VALID_TYPES or item in out:
            continue
        if single_row and item in {"donut", "pie", "funnel", "radar", "scatter", "heatmap"}:
            continue
        if item in {"donut", "pie"} and not shape.get("donut_ok", False):
            continue
        if item == "funnel" and not shape.get("funnel_ok", False):
            continue
        if item == "radar" and not shape.get("radar_ok", False):
            continue
        if item == "scatter" and not shape.get("scatter_ok", False):
            continue
        if item == "heatmap" and not shape.get("heatmap_ok", False):
            continue
        out.append(item)
    return out


def _reason(kind: str, metric: dict[str, Any] | None) -> str:
    metric_part = f"指标「{metric['name']}」" if metric and metric.get("name") else ""
    texts = {
        "target": "有目标/预算/编制对比，优先展示完成度",
        "rate": "率值/占比类指标，适合仪表盘或条形对比",
        "metric": "单值指标，优先条形对比与指标卡",
        "trend": "时间序列，优先折线/面积展示趋势",
        "share": "占比/构成场景，环形图、饼图或堆叠条形更直观",
        "rank": "排名/Top N，横向条形更易比较",
        "comparison": "预算/目标/多系列对比，分组柱或堆叠柱更清晰",
        "correlation": "两数值字段关系，散点图更合适",
        "matrix": "二维交叉结果，热力图或分组柱更合适",
        "funnel": "转化/阶段漏斗，漏斗图或环形图更合适",
        "radar": "多维能力对比，雷达图或分组柱更合适",
        "distribution": "按类别对比，柱状/条形或分组柱更清晰",
    }
    base = texts.get(kind, "按数据形态推荐")
    return f"{metric_part}{'：' if metric_part else ''}{base}"


def recommend(
    shape: dict[str, Any],
    flags: dict[str, bool],
    metric: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """结合数据形态与语义，返回 {kind, default, options, reason}。"""
    single_row = bool(shape.get("single_row"))
    if single_row:
        if flags.get("target") or shape.get("has_target"):
            kind = "target"
            default, options = "gauge", ["gauge", "bar", "horizontalBar"]
        elif flags.get("rate") or shape.get("rate_value"):
            kind = "rate"
            default, options = "gauge", ["gauge", "bar", "horizontalBar"]
        else:
            kind = "metric"
            default, options = "bar", ["bar", "horizontalBar", "gauge"]
        valid = _valid(options, shape, single_row)
        default = default if default in valid else (valid[0] if valid else default)
        return {
            "kind": kind,
            "default": default,
            "options": valid or options,
            "reason": _reason(kind, metric),
        }

    if shape.get("heatmap_ok") and flags.get("heatmap"):
        kind, default, options = "matrix", "heatmap", ["heatmap", "groupedBar", "stackedBar", "bar"]
    elif shape.get("scatter_ok") and flags.get("scatter"):
        kind, default, options = "correlation", "scatter", ["scatter", "bar", "groupedBar"]
    elif shape.get("funnel_ok") and flags.get("funnel"):
        kind, default, options = "funnel", "funnel", ["funnel", "donut", "pie", "bar"]
    elif shape.get("radar_ok") and flags.get("radar"):
        kind, default, options = "radar", "radar", ["radar", "groupedBar", "bar"]
    elif flags.get("target") or flags.get("compare"):
        kind = "comparison"
        if shape.get("multi_series"):
            default = "groupedBar"
            options = ["groupedBar", "stackedBar", "bar", "line", "horizontalBar"]
        else:
            default = "horizontalBar"
            options = ["horizontalBar", "bar", "line", "area"]
    elif shape.get("is_time"):
        kind = "trend"
        if shape.get("multi_series"):
            default, options = "line", ["line", "area", "stackedBar", "groupedBar", "bar"]
        else:
            default, options = "line", ["line", "area", "bar"]
    elif shape.get("share"):
        kind = "share"
        if shape.get("multi_series"):
            default, options = "stackedBar", ["stackedBar", "groupedBar", "bar", "horizontalBar"]
        else:
            default, options = "donut", ["donut", "pie", "bar", "horizontalBar"]
    elif shape.get("rank"):
        kind, default, options = "rank", "horizontalBar", ["horizontalBar", "bar"]
    elif shape.get("multi_series"):
        kind = "distribution"
        default, options = "groupedBar", ["groupedBar", "stackedBar", "line", "area", "bar"]
    else:
        kind = "distribution"
        default = "horizontalBar" if shape.get("long_labels") else "bar"
        options = ["horizontalBar", "bar"] + (["donut", "pie"] if shape.get("donut_ok") else [])

    valid = _valid(options, shape, single_row)
    default = default if default in valid else (valid[0] if valid else default)
    return {
        "kind": kind,
        "default": default,
        "options": valid or [default],
        "reason": _reason(kind, metric),
    }

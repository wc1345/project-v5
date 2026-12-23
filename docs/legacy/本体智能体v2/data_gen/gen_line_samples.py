# -*- coding: utf-8 -*-
"""gen_line_samples.py — 各业务线"真实形态"样例（批次 C 补）

方案 §6.7 要求：结构化表统一 CSV，叙事与日志按真实形态产出
（.md 文档 / .jsonl 数据导出 / .log 网关与诊断流 / .xlsx 报告）。
本脚本补齐各业务线目录内的多格式样例（N0 已承载会议/复盘/SOP/报告，不重复生成）：
  L1 → exports/api_billing_2026-11.jsonl、exports/api_usage_2026-11-11.jsonl
  L2 → exports/gpu_usage_2026-11-11.jsonl、exports/hardware_failure_2026.jsonl
  L3 → exports/agent_billing_2026-11.jsonl、客户成功案例集.md
  L4 → exports/project_status_2026-11.jsonl、验收报告_国家电网巡检一期.md、项目周报_2026-11.md
"""
from __future__ import annotations

import csv
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "新数据"
from names_cn import cn as cn_name


def load(sub: str, name: str) -> list[dict]:
    with open(BASE / sub / f"{cn_name(name)}.csv", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def write_jsonl(rel: str, rows: list[dict]) -> int:
    p = BASE / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    return len(rows)


def write_md(rel: str, text: str) -> int:
    p = BASE / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return len(text)


def wan(x: float) -> str:
    return f"{x / 1e4:,.1f}"


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    counts = {}

    # ---------------- L1 API 平台
    bills = load("L1_大模型API平台", "api_billing_month")
    usage = load("L1_大模型API平台", "api_usage_daily")
    b11 = [r for r in bills if r["month"] == "2026-11"]
    counts["L1.billing.jsonl"] = write_jsonl("L1_大模型API平台/exports/API账单_2026-11.jsonl", b11)
    use11 = [r for r in usage if r["date"] == "2026-11-11"][:220]
    counts["L1.usage.jsonl"] = write_jsonl("L1_大模型API平台/exports/API用量_2026-11-11.jsonl", use11)

    # ---------------- L2 GPU
    gu = load("L2_GPU算力", "gpu_usage_daily")
    hf = load("L2_GPU算力", "hardware_failure")
    counts["L2.gpu.jsonl"] = write_jsonl("L2_GPU算力/exports/GPU卡时_2026-11-11.jsonl",
                                         [r for r in gu if r["date"] == "2026-11-11"])
    counts["L2.fail.jsonl"] = write_jsonl("L2_GPU算力/exports/硬件故障_2026.jsonl",
                                         [r for r in hf if r["date"].startswith("2026")])

    # ---------------- L3 Agent
    ab = load("L3_Agent平台", "agent_billing_month")
    counts["L3.billing.jsonl"] = write_jsonl("L3_Agent平台/exports/Agent账单_2026-11.jsonl",
                                             [r for r in ab if r["month"] == "2026-11"])
    subs = load("L3_Agent平台", "subscription")
    apps = load("L3_Agent平台", "agent_app")
    aus = load("L3_Agent平台", "app_usage_daily")
    sat = load("C0_公司层", "customer_satisfaction")

    def cust_stat(c: str):
        ss = [r for r in subs if r["customer_name"] == c]
        aa = [r for r in apps if r["customer_name"] == c]
        runs = sum(int(r["runs"]) for r in aus if r["customer_name"] == c and r["date"] >= "2026-10-01")
        nps = [r["nps"] for r in sat if r["customer_name"] == c]
        fee = sum(float(r["annual_fee"]) for r in ss)
        seats = sum(int(r["seats"]) for r in ss)
        return ss, aa, runs, (nps[-1] if nps else "—"), fee, seats

    bz = cust_stat("字节跳动")
    mt = cust_stat("美团")
    sg = cust_stat("拾光视频")
    l3 = f"""# AgentBuilder 客户成功案例集（2026-11）

> 数据来源：subscription / agent_app / app_usage_daily / agent_billing_month / customer_satisfaction。
> 案例只引用已发布应用与真实账单，不包含未上线的 POC。

## 案例一：字节跳动——从「工具试用」到「法务场景标配」

- 订阅：旗舰版，{bz[5]} 席，年费 {wan(bz[4])} 万元（含席位摊销）
- 应用：{len(bz[1])} 个已发布应用，覆盖合同摘要、条款比对、纪要生成
- 使用：近 60 天调用 {bz[2]:,} 次，平均成功率 96% 以上
- 结果：2026 年续约旗舰版并增购席位；客户法务侧把「审查前先跑 Agent」写进内部流程
- 可复用点：先做单场景（合同摘要）拿到信任，再扩到多场景；席位按部门分批开通

## 案例二：美团——多模态审核 + Agent 编排

- 订阅：{mt[0][0]['plan'] if mt[0] else '专业版'}，{mt[5]} 席
- 应用：{len(mt[1])} 个应用，图像内容审核与工单分类各一条链路
- 使用：近 60 天调用 {mt[2]:,} 次，峰值出现在晚间审核高峰
- 结果：审核人效提升约 30%，2026 年 NPS {mt[3]}
- 可复用点：把视觉模型能力封装成「审核节点」，业务方只配置规则不动代码

## 案例三：拾光视频——增速放缓后的降档续约

- 背景：2025 年 9—10 月用量增速由 +13% 快速降至 +3%，叠加竞品比价，健康度升至预警
- 处置：不跟价，套餐降档 35% + 赠送多模态审核模板 + 改季度续约
- 结果：12 月续约成功，tokens 环比回升 5%，NPS 从 34 回升至 {sg[3]}
- 可复用点：增速放缓先分清「业务增速下降」还是「被竞品分流」，再决定降价还是能力置换

## 运营建议（客户成功团队）

1. 席位活跃率低于 55% 的客户，30 天内安排一次场景工作坊；
2. 应用数 ≥ 2 且月调用 > 5 万的客户，纳入续约重点名单；
3. 季度 NPS 低于 40 的客户，必须由客户成功负责人上门一次。
"""
    counts["L3.case.md"] = write_md("L3_Agent平台/客户成功案例集.md", l3)

    # ---------------- L4 解决方案
    projs = load("L4_行业解决方案", "project")
    ms = load("L4_行业解决方案", "milestone")
    acc = load("L4_行业解决方案", "acceptance")
    sla = load("L4_行业解决方案", "sla_record")
    st = Counter(r["status"] for r in projs)
    active = [r for r in projs if r["status"] in ("交付中", "验收中")]
    rows = []
    for p in projs:
        rows.append({"project_id": p["project_id"], "customer_name": p["customer_name"],
                     "product_name": p["product_name"], "status": p["status"],
                     "pm_name": p["pm_name"], "budget": float(p["budget"]),
                     "recognized_amount": float(p["recognized_amount"]),
                     "planned_end": p["planned_end"], "actual_end": p["actual_end"]})
    counts["L4.status.jsonl"] = write_jsonl("L4_行业解决方案/exports/项目状态_2026-11.jsonl", rows)

    # 国网巡检一期验收报告
    p = next((r for r in projs if r["customer_name"] == "国家电网" and r["status"] == "验收中"), None)
    if p:
        pms = [r for r in ms if r["project_id"] == p["project_id"]]
        psl = [r for r in sla if r["project_id"] == p["project_id"]]
        md_lines = "\n".join(f"| {r['name']} | {r['plan_date']} | {r['actual_date'] or '—'} | {r['status']} |"
                             for r in pms)
        sla_lines = "\n".join(f"| {r['month']} | {r['availability']} | {r['response_min']} | {r['breach_count']} |"
                              for r in psl)
        report = f"""# 国家电网·WarehouseVision 电网巡检一期 验收报告

- 项目编号：{p['project_id']}
- 客户：国家电网（能源·央企）
- 产品：{p['product_name']}
- 合同金额：{wan(float(p['budget']))} 万元
- 项目经理：{p['pm_name']}
- 计划完工：{p['planned_end']}
- 当前状态：{p['status']}

## 一、里程碑完成情况

| 里程碑 | 计划日期 | 实际日期 | 状态 |
|---|---|---|---|
{md_lines}

## 二、SLA 达标情况

| 月份 | 可用性(%) | 平均响应(分钟) | 违约次数 |
|---|---|---|---|
{sla_lines}

## 三、验收结论（待客户签署）

1. 功能范围：输电线路缺陷识别、巡检工单联动、缺陷复核看板均已上线；
2. 质量指标：核心流程用例通过率 100%，P0 缺陷清零；
3. 遗留问题：2 项非阻塞问题（夜间红外图像误报率偏高、报表导出格式需按客户模板调整），承诺验收后 30 天内闭环；
4. 建议：验收通过（有保留），质保期 12 个月，季度巡检报告随服务提供。

## 四、确认收入口径

截至 2026-11，本项目累计确认收入 {wan(float(p['recognized_amount']))} 万元（按完工百分比逐月确认），
与 C0 公司层「解决方案」分线一致；终验通过后进入质保期，不再新增确认。

> 本报告由交付一部生成，数据取自 project / milestone / sla_record / acceptance。
"""
        counts["L4.accept.md"] = write_md("L4_行业解决方案/验收报告_国家电网巡检一期.md", report)

    # 项目周报
    end_soon = sorted(active, key=lambda r: r["planned_end"])[:6]
    ms_final = [r for r in ms if r["name"] in ("上线试运行", "终验")
                and r["project_id"] in {p["project_id"] for p in projs if p["status"] == "已验收"}]
    delay_rate = sum(1 for r in ms_final if float(r["delay_days"]) > 0) / max(len(ms_final), 1) * 100
    soon_lines = "\n".join(f"| {r['project_id']} | {r['customer_name']} | {r['product_name']} | "
                           f"{r['planned_end']} | {r['status']} | {r['pm_name']} |" for r in end_soon)
    weekly = f"""# 交付中心项目周报（2026-11 第 2 周）

## 一、总体情况

- 在建项目 {len(active)} 个（交付中 {st.get('交付中', 0)}、验收中 {st.get('验收中', 0)}）；
- 累计项目 {len(projs)} 个：已验收 {st.get('已验收', 0)}、已终止 {st.get('已终止', 0)}、立项 {st.get('立项', 0)}；
- 本周新增验收单 {sum(1 for r in acc if r['date'] >= '2026-11-01')} 份；
- 里程碑延期率 {delay_rate:.0f}%（口径：上线试运行 / 终验节点），与上月持平。

## 二、近期到期项目

| 项目 | 客户 | 产品 | 计划完工 | 状态 | PM |
|---|---|---|---|---|---|
{soon_lines}

## 三、风险与协调

1. 11 月大促期间部分项目环境资源紧张，已协调平台组预留测试配额；
2. 国家电网巡检一期进入终验准备，遗留 2 项非阻塞问题需在 11 月底前闭环；
3. 交付二部 6 人已全部投入在建项目，12 月不再承接新重交付项目。

## 四、下周计划

- 完成 2 个项目终验材料评审；
- 输出 Q4 交付复盘模板（含里程碑延期、变更、回款联动）；
- 与客户成功同步 4 家验收中客户的续约意向。

> 数据来源：project / milestone / acceptance / sla_record（截至 2026-11-30 快照）。
"""
    counts["L4.weekly.md"] = write_md("L4_行业解决方案/项目周报_2026-11.md", weekly)

    for k, v in counts.items():
        print(f"  {k:16s} {v}")
    print(f"业务线多格式样例生成完成：{len(counts)} 个文件")


if __name__ == "__main__":
    main()

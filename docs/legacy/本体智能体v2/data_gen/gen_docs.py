# -*- coding: utf-8 -*-
"""gen_docs.py — P4 文档语料生成（6 域 × 50 = 300 篇）。

说明：这是**模拟企业文档**，事实（名称/编号/金额/日期）来自 canonical 库，
叙事部分（原因/例外/责任人/时间线/教训）是表外信息，用于验证文档检索与引用。
每篇 frontmatter 标 `synthetic: true`，不冒充真实企业文件。

产物：
  data/raw/docs/{domain}/DOC-*.md
  data/raw/docs/manifest.yaml
"""
from __future__ import annotations

import json
import random
import sqlite3
from datetime import date, timedelta
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data" / "db" / "ai_company_v2.db"
OUT = ROOT / "data" / "raw" / "docs"

random.seed(42)

DOMAINS = {
    "sales": ["客户拜访纪要", "丢单复盘", "合同条款解读", "回款异常处理", "竞品分析"],
    "rd": ["技术方案", "实验报告", "Bug 复盘", "发版说明", "压测报告"],
    "delivery": ["项目章程", "里程碑纪要", "验收单", "Postmortem", "投诉复盘"],
    "finance": ["成本结构分析", "预算说明", "资产台账说明", "采购制度", "供应商评估"],
    "hr": ["岗位说明", "绩效说明", "考勤规则", "培训大纲", "薪酬制度"],
    "governance": ["制度", "SOP", "FAQ", "口径说明", "评审记录"],
}

REASONS = {
    "sales": ["客户预算审批延期三周，导致合同签署窗口后移",
              "竞品以更低报价切入，客户要求重新比价",
              "客户内部组织调整，采购负责人更换",
              "数据出境条款未通过客户法务复核"],
    "rd": ["长上下文压测未覆盖，上线后出现超时",
           "训练数据版本回滚，实验结果不可复现",
           "推理服务显存估算偏低，峰值触发 OOM",
           "评测集口径变更，指标与历史不可比"],
    "delivery": ["关键接口联调延期，里程碑顺延",
                 "客户侧验收标准变更，范围扩大",
                 "第三方供应商交付批次质量不达标",
                 "上线窗口与客户业务高峰冲突"],
    "finance": ["预算科目拆分过粗，成本无法归集",
                "云账单计费口径变化，实际支出超出计划",
                "资产折旧年限与税务口径不一致",
                "供应商付款条件变更，现金流承压"],
    "hr": ["部门编制冻结，招聘计划顺延",
           "关键岗位离职，交接周期不足",
           "考勤规则调整，历史数据需重算",
           "培训预算缩减，课程改为线上"],
    "governance": ["制度条款与现行流程冲突",
                   "口径说明未同步到报表",
                   "评审记录缺少责任人签字",
                   "FAQ 过期未下线，误导一线"],
}
EXCEPTIONS = {
    "sales": ["该客户允许先上线后付款，属年度框架协议特批",
              "法务同意以补充协议方式替代原条款",
              "客户接受延期两周交付，但要求增加培训场次"],
    "rd": ["运维允许在凌晨窗口执行回滚，不影响白天业务",
           "研究线同意先用小流量灰度，再全量",
           "数据团队同意临时开放只读视图"],
    "delivery": ["客户同意分阶段验收，先验收核心模块",
                 "项目经理获授权调整非关键路径排期",
                 "供应商同意免费补发不合格批次"],
    "finance": ["财务同意分两期确认收入，需备注说明",
                "预算委员会同意科目间调剂",
                "税务顾问确认按新口径追溯调整"],
    "hr": ["HR 同意关键岗位先内部转岗再外部招聘",
           "考勤异常允许在季度末统一申诉"],
    "governance": ["评审组同意先试用再正式发布",
                   "知识负责人同意保留旧版 30 天过渡"],
}
LESSONS = {
    "sales": ["合同评审要把数据出境条款前置到报价阶段",
              "回款异常要在发票开出后 7 天内触发提醒",
              "丢单复盘必须记录竞品报价与客户决策链"],
    "rd": ["压测必须覆盖长上下文与并发峰值，不能只测平均时延",
           "实验必须记录数据版本与随机种子",
           "模型卡要同步更新评测口径与基线"],
    "delivery": ["跨部门项目要指定唯一责任人，避免接口人频繁更换",
                 "里程碑评审要同步客户验收标准",
                 "回滚预案必须在上线前演练"],
    "finance": ["供应商评估不能只看价格，要加入交付质量权重",
                "预算科目要与成本中心一一对应",
                "云账单要按项目打标签，避免成本黑箱"],
    "hr": ["关键岗位要有继任计划，不能单点依赖",
           "考勤规则变更要提前一个周期公告",
           "培训要区分必修与选修，避免占用交付时间"],
    "governance": ["制度发布前要做流程冲突检查",
                   "口径说明变更要同步报表与问答",
                   "FAQ 要设置有效期与下线机制"],
}
OWNERS = ["张伟", "李娜", "王强", "陈静", "刘洋", "赵敏", "周涛", "许华"]
TIMELINE_STEPS = ["立项", "首版评审", "客户确认", "上线", "复盘"]


def fmt_money(v) -> str:
    try:
        n = float(v)
    except (TypeError, ValueError):
        return str(v)
    if abs(n) >= 1e8:
        return f"{n / 1e8:.2f} 亿元"
    if abs(n) >= 1e4:
        return f"{n / 1e4:.2f} 万元"
    return f"{n:,.0f} 元"


def q(con, sql, *args):
    con.row_factory = sqlite3.Row
    return [dict(r) for r in con.execute(sql, args).fetchall()]


def load_facts(con):
    facts = {}
    facts["customers"] = q(con, """
        SELECT object_id id,
               COALESCE(json_extract(properties,'$.name'), name) AS name,
               json_extract(properties,'$.industry') industry,
               json_extract(properties,'$.region') region
        FROM object_instance WHERE object_type='customer'""")
    facts["contracts"] = q(con, """
        SELECT c.object_id id, c.name,
               COALESCE(json_extract(c.properties,'$.title'), c.name) AS title,
               json_extract(c.properties,'$.total_amount') amount,
               json_extract(c.properties,'$.status') status,
               json_extract(c.properties,'$.expiry_date') expiry,
               r.to_id cust_id,
               COALESCE(json_extract(cust.properties,'$.name'), cust.name) cust_name
        FROM object_instance c
        LEFT JOIN relation_instance r ON r.from_type='contract' AND r.from_id=c.object_id
             AND r.relation_type='signed_with'
        LEFT JOIN object_instance cust ON cust.object_type='customer' AND cust.object_id=r.to_id
        WHERE c.object_type='contract'""")
    facts["orders"] = q(con, """
        SELECT object_id id, name,
               json_extract(properties,'$.total_amount') amount,
               json_extract(properties,'$.status') status
        FROM object_instance WHERE object_type='order'""")
    facts["projects"] = q(con, """
        SELECT object_id id, name,
               json_extract(properties,'$.budget') budget,
               json_extract(properties,'$.manager_emp') manager
        FROM object_instance WHERE object_type='project'""")
    facts["models"] = q(con, """
        SELECT object_id id, name,
               json_extract(properties,'$.category') category
        FROM object_instance WHERE object_type='model'""")
    facts["experiments"] = q(con, """
        SELECT object_id id, name,
               json_extract(properties,'$.cost_total') cost,
               json_extract(properties,'$.model_code') model
        FROM object_instance WHERE object_type='experiment'""")
    facts["incidents"] = q(con, """
        SELECT object_id id, name,
               json_extract(properties,'$.severity') severity,
               json_extract(properties,'$.proj_code') proj
        FROM object_instance WHERE object_type='incident'""")
    facts["employees"] = q(con, """
        SELECT e.object_id id,
               COALESCE(json_extract(e.properties,'$.name'), e.name) AS name,
               json_extract(e.properties,'$.position') position,
               d.name dept
        FROM object_instance e
        LEFT JOIN relation_instance r ON r.from_type='employee' AND r.from_id=e.object_id
             AND r.relation_type='belongs_to'
        LEFT JOIN object_instance d ON d.object_type='department' AND d.object_id=r.to_id
        WHERE e.object_type='employee' LIMIT 300""")
    facts["assets"] = q(con, """
        SELECT object_id id, name,
               json_extract(properties,'$.cost') cost,
               json_extract(properties,'$.asset_type') asset_type
        FROM object_instance WHERE object_type='asset'""")
    facts["suppliers"] = q(con, """
        SELECT object_id id, name,
               json_extract(properties,'$.category') category
        FROM object_instance WHERE object_type='supplier'""")
    facts["budgets"] = q(con, """
        SELECT object_id id,
               json_extract(properties,'$.planned_amount') planned,
               json_extract(properties,'$.actual_amount') actual,
               json_extract(properties,'$.fiscal_year') year
        FROM object_instance WHERE object_type='budget'""")
    facts["docs"] = q(con, """
        SELECT object_id id, name,
               json_extract(properties,'$.doc_type') doc_type
        FROM object_instance WHERE object_type='doc' LIMIT 100""")
    return facts


def pick(lst, i):
    return lst[i % len(lst)] if lst else {}


def build_doc(domain, doc_type, i, f):
    cust = pick(f["customers"], i * 3 + 1)
    contract = pick(f["contracts"], i * 5 + 2)
    project = pick(f["projects"], i * 2 + 1)
    model = pick(f["models"], i + 1)
    exp = pick(f["experiments"], i * 4 + 3)
    inc = pick(f["incidents"], i * 3 + 2)
    emp = pick(f["employees"], i * 7 + 5)
    asset = pick(f["assets"], i * 2 + 1)
    sup = pick(f["suppliers"], i + 2)
    bud = pick(f["budgets"], i + 1)
    reason = REASONS[domain][i % len(REASONS[domain])]
    exception = EXCEPTIONS[domain][i % len(EXCEPTIONS[domain])]
    lesson = LESSONS[domain][i % len(LESSONS[domain])]
    owner = OWNERS[i % len(OWNERS)]
    start = date(2026, 1, 5) + timedelta(days=(i * 11) % 300)
    dates = [(start + timedelta(days=k * 17)).isoformat() for k in range(5)]

    refs, title, fact_line = [], "", ""
    if domain == "sales":
        if contract.get("cust_id"):
            cust = next((c for c in f["customers"] if c["id"] == contract["cust_id"]), cust)
        title = f"{cust.get('name','某客户')}·{doc_type}"
        fact_line = (f"客户 {cust.get('name','')}（{cust.get('id','')}，"
                     f"{cust.get('industry','')}/{cust.get('region','')}）；"
                     f"合同《{contract.get('title') or contract.get('name','')}》"
                     f"（{contract.get('id','')}）金额 {fmt_money(contract.get('amount'))}，"
                     f"状态 {contract.get('status','')}，到期 {contract.get('expiry','')}。")
        refs = [x for x in (cust.get("id"), contract.get("id")) if x]
    elif domain == "rd":
        title = f"{model.get('name','模型')}·{doc_type}"
        fact_line = (f"模型 {model.get('name','')}（{model.get('id','')}，"
                     f"{model.get('category','')}）；实验 {exp.get('id','')} "
                     f"训练成本 {fmt_money(exp.get('cost'))}；"
                     f"事件 {inc.get('id','')} 严重度 {inc.get('severity','')}。")
        refs = [x for x in (model.get("id"), exp.get("id"), inc.get("id")) if x]
    elif domain == "delivery":
        title = f"{project.get('name','项目')}·{doc_type}"
        fact_line = (f"项目 {project.get('name','')}（{project.get('id','')}）"
                     f"预算 {fmt_money(project.get('budget'))}，"
                     f"项目经理 {project.get('manager','')}；"
                     f"关联事件 {inc.get('id','')}（{inc.get('severity','')}）。")
        refs = [x for x in (project.get("id"), inc.get("id")) if x]
    elif domain == "finance":
        title = f"{bud.get('year','2026')} 年·{doc_type}"
        fact_line = (f"预算 {bud.get('id','')}：计划 {fmt_money(bud.get('planned'))}，"
                     f"实际 {fmt_money(bud.get('actual'))}；"
                     f"资产 {asset.get('name','')}（{asset.get('id','')}）"
                     f"原值 {fmt_money(asset.get('cost'))}；供应商 {sup.get('name','')}。")
        refs = [x for x in (bud.get("id"), asset.get("id"), sup.get("id")) if x]
    elif domain == "hr":
        title = f"{emp.get('dept','部门')}·{doc_type}"
        fact_line = (f"员工 {emp.get('name','')}（{emp.get('id','')}），"
                     f"部门 {emp.get('dept','')}，岗位 {emp.get('position','')}。")
        refs = [x for x in (emp.get("id"),) if x]
    else:
        d = pick(f["docs"], i + 1)
        title = f"{d.get('name','制度')}·{doc_type}"
        fact_line = (f"文档 {d.get('name','')}（{d.get('id','')}，"
                     f"{d.get('doc_type','')}）；归口部门 {emp.get('dept','')}；"
                     f"责任人 {owner}。")
        refs = [x for x in (d.get("id"), emp.get("id")) if x]

    subject = title.split("·")[0]
    body = "\n".join([
        "## 背景",
        f"本文件用于记录 {title} 的背景与处理过程。{fact_line}",
        "## 事实",
        f"截至 {dates[0]}，相关对象状态如下：{fact_line}",
        "## 原因",
        f"{reason}。本次涉及 {subject}，已在 {doc_type} 中记录。"
        f"该原因不在结构化字段中，属于需要文档记录的表外信息。",
        "## 例外",
        f"{exception}；{subject} 的 {owner} 已与相关部门确认，并记录在会议纪要中。",
        "## 责任人",
        f"责任人：{owner}；协同方：{emp.get('dept','相关部门')}、财务、法务。",
        "## 时间线",
        "\n".join(f"- {d}：{s}" for d, s in zip(dates[:4], TIMELINE_STEPS)),
        "## 教训",
        f"{lesson}。{subject} 复盘时将该条列为必检项，后续同类事项需在立项评审时检查。",
        "## 结论",
        f"建议 {subject} 按上述例外执行，并在 {dates[4]} 前完成复盘；"
        f"如条件变化，由 {owner} 发起重新评估。",
    ])
    return title, body, refs


def main() -> int:
    con = sqlite3.connect(DB)
    facts = load_facts(con)
    con.close()

    OUT.mkdir(parents=True, exist_ok=True)
    manifest = []
    n = 0
    for domain, types in DOMAINS.items():
        ddir = OUT / domain
        ddir.mkdir(parents=True, exist_ok=True)
        for i in range(50):
            doc_type = types[i % len(types)]
            title, body, refs = build_doc(domain, doc_type, i, facts)
            doc_id = f"DOC-{domain.upper()}-{i + 1:04d}"
            permission = "internal"
            if domain == "hr" and doc_type in ("薪酬制度", "绩效说明"):
                permission = "sensitive"
            elif domain == "finance" and doc_type in ("预算说明", "成本结构分析"):
                permission = "admin_only"
            effective = f"2026-{(i % 12) + 1:02d}-{(i % 27) + 1:02d}"
            fm = {
                "doc_id": doc_id,
                "domain": domain,
                "doc_type": doc_type,
                "title": title,
                "version": "1.0",
                "effective_date": effective,
                "permission_level": permission,
                "object_refs": refs,
                "synthetic": True,
            }
            text = ("---\n" + yaml.safe_dump(fm, allow_unicode=True, sort_keys=False)
                    + "---\n\n# " + title + "\n\n" + body + "\n")
            path = ddir / f"{doc_id}.md"
            path.write_text(text, encoding="utf-8")
            manifest.append({
                "doc_id": doc_id,
                "domain": domain,
                "doc_type": doc_type,
                "title": title,
                "path": str(path.relative_to(OUT.parent)).replace("\\", "/"),
                "permission_level": permission,
                "effective_date": effective,
                "object_refs": refs,
            })
            n += 1

    (OUT / "manifest.yaml").write_text(
        yaml.safe_dump({"version": "0.1.0", "count": n, "docs": manifest},
                       allow_unicode=True, sort_keys=False, width=1000),
        encoding="utf-8")
    print(f"docs={n} -> {OUT}")
    print(f"manifest -> {OUT / 'manifest.yaml'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

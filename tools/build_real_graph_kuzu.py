# -*- coding: utf-8 -*-
"""真实企业数据独立入图（独立 Kuzu 文件 + 独立真实本体），不与模拟图谱混合。

存储位置：
  - 图：`v5_export/kuzu_real/real.kuzu`（gitignore，独立于模拟图 v5_export/kuzu/v5.kuzu）
  - 本体：`ontology/real_ontology.json`（real-only：8 节点类型 / 11 关系类型；版本 real-v1.0）
  - 实体注册表：独立 PG 库 `v5_real` 的 real_entity_registry / real_alias_evidence
  - 组织与制度来源：v5_real.real_documents / real_chunks（已脱敏）+ `真实数据/组织架构/人员名单.docx`

节点：Department、Position、Employee、GovernanceRole、PolicyDocument、PolicyClause、
      ApprovalScenario、PolicyRule
关系：belongs_to_department、concurrently_at_department、reports_to、holds_position、
      headed_by、held_by、contains_clause、governed_by、cites_clause、uses_rule、derived_from_clause

用法：
    .venv\\Scripts\\python.exe tools\\build_real_graph_kuzu.py
    .venv\\Scripts\\python.exe tools\\build_real_graph_kuzu.py --verify
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from datetime import date
from pathlib import Path

import kuzu
import psycopg2

from common import ROOT, graph_path
from real_anonymize import load_real_people

REAL_DB = os.environ.get("V5_REAL_PG_DB", "v5_real")
REAL_GRAPH_REL = "v5_export/kuzu_real/real.kuzu"
PG_REAL = dict(dbname=REAL_DB, user="postgres", host="127.0.0.1")


NODE_DDL = [
    """CREATE NODE TABLE IF NOT EXISTS Department (
        _key STRING PRIMARY KEY, dept_id STRING, name STRING, manager_uid STRING,
        headcount INT64, source_doc STRING)""",
    """CREATE NODE TABLE IF NOT EXISTS Position (
        _key STRING PRIMARY KEY, position_id STRING, name STRING, level_band STRING,
        is_management BOOLEAN)""",
    """CREATE NODE TABLE IF NOT EXISTS Employee (
        _key STRING PRIMARY KEY, uid STRING, display_name STRING, position STRING,
        level_band STRING, primary_dept STRING, secondary_depts STRING, management BOOLEAN,
        is_head BOOLEAN, is_supervisor BOOLEAN, governance_roles STRING, source_doc STRING)""",
    """CREATE NODE TABLE IF NOT EXISTS GovernanceRole (
        _key STRING PRIMARY KEY, role STRING, holder_uid STRING, holder_display STRING,
        source_doc STRING)""",
    """CREATE NODE TABLE IF NOT EXISTS PolicyDocument (
        _key STRING PRIMARY KEY, doc_id STRING, title STRING, category STRING,
        source_file STRING, sha256 STRING, chunk_count INT64)""",
    """CREATE NODE TABLE IF NOT EXISTS PolicyClause (
        _key STRING PRIMARY KEY, chunk_id STRING, doc_key STRING, heading STRING,
        seq INT64, text STRING, chars INT64)""",
    """CREATE NODE TABLE IF NOT EXISTS ApprovalScenario (
        _key STRING PRIMARY KEY, kind STRING, name STRING, category STRING,
        description STRING, basis_confidence STRING, required_documents STRING)""",
    """CREATE NODE TABLE IF NOT EXISTS PolicyRule (
        _key STRING PRIMARY KEY, rule_key STRING, name STRING, value DOUBLE,
        unit STRING, description STRING)""",
]

REL_DDL = [
    ("belongs_to_department", "Employee", "Department"),
    ("concurrently_at_department", "Employee", "Department"),
    ("reports_to", "Employee", "Employee"),
    ("holds_position", "Employee", "Position"),
    ("headed_by", "Department", "Employee"),
    ("held_by", "GovernanceRole", "Employee"),
    ("contains_clause", "PolicyDocument", "PolicyClause"),
    ("governed_by", "ApprovalScenario", "PolicyDocument"),
    ("cites_clause", "ApprovalScenario", "PolicyClause"),
    ("uses_rule", "ApprovalScenario", "PolicyRule"),
    ("derived_from_clause", "PolicyRule", "PolicyClause"),
]

NODE_META = {
    "Department": ("真实企业部门", ["dept_id", "name", "manager_uid", "headcount", "source_doc"]),
    "Position": ("真实企业岗位", ["position_id", "name", "level_band", "is_management"]),
    "Employee": ("真实企业员工（脱敏）", ["uid", "display_name", "position", "level_band", "primary_dept",
                                       "secondary_depts", "management", "is_head", "is_supervisor",
                                       "governance_roles", "source_doc"]),
    "GovernanceRole": ("真实企业治理角色", ["role", "holder_uid", "holder_display", "source_doc"]),
    "PolicyDocument": ("真实企业制度文档", ["doc_id", "title", "category", "source_file", "sha256", "chunk_count"]),
    "PolicyClause": ("真实企业制度条款块", ["chunk_id", "doc_key", "heading", "seq", "text", "chars"]),
    "ApprovalScenario": ("真实企业审批场景", ["kind", "name", "category", "description", "basis_confidence",
                                             "required_documents"]),
    "PolicyRule": ("真实企业制度规则", ["rule_key", "name", "value", "unit", "description"]),
}

REL_CN = {
    "belongs_to_department": "所属部门",
    "concurrently_at_department": "兼任部门",
    "reports_to": "直属上级",
    "holds_position": "岗位",
    "headed_by": "部门负责人",
    "held_by": "担任治理角色",
    "contains_clause": "包含条款",
    "governed_by": "依据制度",
    "cites_clause": "引用条款",
    "uses_rule": "适用规则",
    "derived_from_clause": "规则依据",
}

SCENARIOS = [
    {"kind": "travel_application", "name": "出差申请", "category": "差旅",
     "description": "员工因公出差前提交出差申请，列明人员、时间、地点、事由；审批通过后方可出差，并作为差旅报销前置。",
     "confidence": "explicit", "docs": ["05.差旅费用管理办法"], "rules": ["self_review_avoid"],
     "required": ["出差申请单"],
     "cites": [("05.差旅费用管理办法", "一般员工出差应经部门负责人审批同意，总经理进行审批。"),
               ("05.差旅费用管理办法", "员工出差应当提前通过公司线上审批系统提交出差申请，经审批同意后方可出差。")]},
    {"kind": "travel_reimbursement", "name": "差旅费用报销", "category": "差旅",
     "description": "报销城市间交通费、住宿费、伙食补助与市内交通费；必须关联已批准出差申请，住宿超标自理。",
     "confidence": "explicit", "docs": ["05.差旅费用管理办法", "03.费用报销管理办法", "04.资金支付管理办法"],
     "rules": ["approval_amount", "meal_out", "meal_in", "local_out", "local_in", "self_review_avoid"],
     "required": ["差旅费用报销单", "发票/行程单"],
     "cites": [("05.差旅费用管理办法", "业务审批依照5.1.2执行。资金审批由财务管理部门负责人审批。"),
               ("05.差旅费用管理办法", "住宿费以住宿标准为上限凭票据实报销。"),
               ("05.差旅费用管理办法", "出差人员的伙食补助费、市内交通费，按出差自然（日历）天数计算，实行定额包干使用，不再凭票报销相关费用。")]},
    {"kind": "travel_prepayment", "name": "差旅请款", "category": "差旅",
     "description": "出差前办理备用金/差旅费请款，个人单次不得超过3000元，须关联已批准出差申请。",
     "confidence": "explicit", "docs": ["05.差旅费用管理办法", "03.费用报销管理办法"],
     "rules": ["travel_prepayment_cap", "approval_amount", "self_review_avoid"],
     "required": ["请款单", "出差申请单"],
     "cites": [("03.费用报销管理办法", "差旅费个人单次请款不得超过3,000元"),
               ("03.费用报销管理办法", "资金审批：单笔请款金额1000元以下的，由财务管理部门负责人审批")]},
    {"kind": "expense_claim", "name": "日常费用报销/请款", "category": "费用",
     "description": "差旅以外日常费用报销或请款；先业务审批、后财务审批，1000元为分档阈值。",
     "confidence": "explicit", "docs": ["03.费用报销管理办法", "04.资金支付管理办法"],
     "rules": ["approval_amount", "self_review_avoid"], "required": ["报销单", "发票"],
     "cites": [("03.费用报销管理办法", "日常费用报销的审批应遵循先业务审批、后财务审批的原则。"),
               ("04.资金支付管理办法", "单笔金额1000元以下，经部门负责人审批；单笔金额≥1000元，经部门负责人、总经理逐级审批。")]},
    {"kind": "payment_request", "name": "采购/非采购付款", "category": "资金",
     "description": "采购类与非采购类资金支付；业务审批与资金审批分离；预付款须合同，超比例需总经理特批。",
     "confidence": "explicit", "docs": ["04.资金支付管理办法"],
     "rules": ["approval_amount", "prepayment_ratio", "self_review_avoid"],
     "required": ["付款申请单", "合同/发票"],
     "cites": [("04.资金支付管理办法", "无购货合同（协议）不得支付预付款。"),
               ("04.资金支付管理办法", "超出上述比例的预付款和特殊情况需支付预付款的，由业务部门提出申请，经总经理审核批准后执行。")]},
    {"kind": "fund_transfer", "name": "资金调拨", "category": "资金",
     "description": "公司不同账户间资金划转；10万元分档；仅财务部可发起；自审回避时可升级总经理。",
     "confidence": "explicit", "docs": ["04.资金支付管理办法", "01.公司组织架构"],
     "rules": ["fund_transfer", "self_review_avoid"], "required": ["调拨申请单"],
     "cites": [("04.资金支付管理办法", "10万元以下资金调拨由财务管理部门负责人审批；10 万元以上（含 10 万元）由财务管理部门负责人、总经理逐级审批。")]},
    {"kind": "meeting_application", "name": "会议申请", "category": "行政",
     "description": "公司承办会议需会前提交会议申请表（提前3个工作日交人事部门），会议费每人每天200元以内。",
     "confidence": "explicit", "docs": ["03.费用报销管理办法"],
     "rules": ["meeting_per_person_day", "meeting_lead_workdays"], "required": ["会议申请表"],
     "cites": [("03.费用报销管理办法", "会议费标准为每人每天200元以内"),
               ("03.费用报销管理办法", "本表用于会议室及会议资源的申请与审批，请于会议召开前 3 个工作日提交人事部门。")]},
    {"kind": "seal_use", "name": "财务印鉴使用", "category": "财务",
     "description": "财务专用章/人名章使用登记；带离财务办公场所须总经理书面同意；公章/合同章属制度缺口转人工。",
     "confidence": "explicit_with_custodian_assumption", "docs": ["06.财务票据及印章管理办法"],
     "rules": ["self_review_avoid"], "required": ["用印申请单"],
     "cites": [("06.财务票据及印章管理办法", "印鉴章原则上不得带离财务管理部门办公场所使用。因特殊情况需带离使用的，应征得总经理书面同意。")]},
    {"kind": "document_lost", "name": "票据丢失/无据支出", "category": "财务",
     "description": "交通票据丢失按85%计发，住宿费/会务费发票丢失按90%计发；须无据支出审批单与情况说明。",
     "confidence": "explicit", "docs": ["03.费用报销管理办法"],
     "rules": ["lost_transport_ratio", "lost_hotel_ratio", "approval_amount"], "required": ["无据支出审批单", "情况说明"],
     "cites": [("03.费用报销管理办法", "按应报销金额的85%计发。"),
               ("03.费用报销管理办法", "按应报销金额的90%计发。")]},
    {"kind": "training_application", "name": "培训申请", "category": "人事",
     "description": "职工教育经费归口人事部；须凭部门负责人签批的培训通知；费用≥1000元增加总经理审批。",
     "confidence": "explicit_with_inferred_gm_threshold", "docs": ["05.差旅费用管理办法", "03.费用报销管理办法"],
     "rules": ["approval_amount"], "required": ["培训通知"],
     "cites": [("05.差旅费用管理办法", "所有培训学习费用及差旅费用报销，在职工教育经费列支，均须凭部门负责人签批的培训通知办理报销。"),
               ("03.费用报销管理办法", "职工教育经费即培训费，由人事部归口管理。")]},
    {"kind": "onboarding_contract", "name": "入职与合同签署", "category": "人事",
     "description": "劳动合同、实习协议、顾问服务协议、保密协议、竞业限制协议签署；审批链按组织架构推定。",
     "confidence": "inferred", "docs": ["20261110-劳动合同【定稿模版】", "09 实习协议",
                                       "20261108-顾问服务协议【定稿模版】", "20261112-保密协议【定稿模版】",
                                       "20261110-竞业限制协议【定稿模版】", "01.公司组织架构"],
     "rules": ["self_review_avoid"], "required": ["合同/协议文本", "入职审批单"],
     "cites": [("01.公司组织架构", "现有制度按照，总经理-人事部负责人-财务部负责人-运营部负责人-技术部负责人设置。")]},
    {"kind": "offboarding_handover", "name": "离职交接与权限回收", "category": "人事",
     "description": "离职需完成资料/成果交付、保密确认、账号权限回收与竞业限制决定；审批链按制度条款与组织架构推定。",
     "confidence": "inferred", "docs": ["20261112-保密协议【定稿模版】", "20261110-劳动合同【定稿模版】",
                                       "20261110-竞业限制协议【定稿模版】", "09 实习协议",
                                       "20261108-顾问服务协议【定稿模版】", "01.公司组织架构"],
     "rules": ["self_review_avoid"], "required": ["离职交接单", "保密确认书", "权限回收清单"],
     "cites": [("20261112-保密协议【定稿模版】", "乙方在离职、岗位调整或劳动关系终止时，应按照甲方要求完成保密信息资料交接、权限回收和账号注销手续，并签署离职保密确认书")]},
]

RULES = [
    {"key": "approval_amount", "name": "业务/资金审批分档阈值", "value": 1000, "unit": "元",
     "desc": "单笔金额1000元以下：部门负责人/财务负责人；1000元及以上：逐级加总经理；同人双角色签两次。",
     "clause": ("04.资金支付管理办法", "单笔金额1000元以下，经部门负责人审批；单笔金额≥1000元，经部门负责人、总经理逐级审批。")},
    {"key": "travel_prepayment_cap", "name": "差旅费个人单次请款上限", "value": 3000, "unit": "元",
     "desc": "差旅费个人单次请款不得超过3000元。",
     "clause": ("03.费用报销管理办法", "差旅费个人单次请款不得超过3,000元")},
    {"key": "fund_transfer", "name": "资金调拨分档阈值", "value": 100000, "unit": "元",
     "desc": "10万元以下财务负责人审批；10万元及以上财务负责人、总经理逐级审批。",
     "clause": ("04.资金支付管理办法", "10万元以下资金调拨由财务管理部门负责人审批；10 万元以上（含 10 万元）由财务管理部门负责人、总经理逐级审批。")},
    {"key": "meeting_per_person_day", "name": "会议费人均每天上限", "value": 200, "unit": "元/人/天",
     "desc": "会议费标准为每人每天200元以内（不含住宿费和城市间交通费）。",
     "clause": ("03.费用报销管理办法", "会议费标准为每人每天200元以内")},
    {"key": "meeting_lead_workdays", "name": "会议申请提前工作日", "value": 3, "unit": "工作日",
     "desc": "会议申请表需于会议召开前3个工作日提交人事部门。",
     "clause": ("03.费用报销管理办法", "请于会议召开前 3 个工作日提交人事部门。")},
    {"key": "lost_transport_ratio", "name": "交通票据丢失计发比例", "value": 0.85, "unit": "比例",
     "desc": "汽车、轮船等票据丢失按应报销金额的85%计发。",
     "clause": ("03.费用报销管理办法", "按应报销金额的85%计发。")},
    {"key": "lost_hotel_ratio", "name": "住宿/会务发票丢失计发比例", "value": 0.90, "unit": "比例",
     "desc": "住宿费、会务费等发票丢失按应报销金额的90%计发。",
     "clause": ("03.费用报销管理办法", "按应报销金额的90%计发。")},
    {"key": "prepayment_ratio", "name": "预付款默认比例上限", "value": 0.30, "unit": "比例",
     "desc": "预付款原则上按合同约定；超比例或特殊情况需总经理审批。",
     "clause": ("04.资金支付管理办法", "除第 4.3.2、4.3.3、4.3.4 条之外的其他业务均不支付预付款项。")},
    {"key": "meal_out", "name": "伙食补助（省外）", "value": 50, "unit": "元/天",
     "desc": "省外伙食补助费每人每天50元，按自然天数包干。",
     "clause": ("05.差旅费用管理办法", "出差人员的伙食补助费、市内交通费，按出差自然（日历）天数计算，实行定额包干使用，不再凭票报销相关费用。")},
    {"key": "meal_in", "name": "伙食补助（省内）", "value": 30, "unit": "元/天",
     "desc": "省内伙食补助费每人每天30元，按自然天数包干。",
     "clause": ("05.差旅费用管理办法", "出差人员的伙食补助费、市内交通费，按出差自然（日历）天数计算，实行定额包干使用，不再凭票报销相关费用。")},
    {"key": "local_out", "name": "市内交通费（省外）", "value": 30, "unit": "元/天",
     "desc": "省外市内交通费每人每天30元，按自然天数包干。",
     "clause": ("05.差旅费用管理办法", "出差人员的伙食补助费、市内交通费，按出差自然（日历）天数计算，实行定额包干使用，不再凭票报销相关费用。")},
    {"key": "local_in", "name": "市内交通费（省内）", "value": 20, "unit": "元/天",
     "desc": "省内市内交通费每人每天20元，按自然天数包干。",
     "clause": ("05.差旅费用管理办法", "出差人员的伙食补助费、市内交通费，按出差自然（日历）天数计算，实行定额包干使用，不再凭票报销相关费用。")},
    {"key": "self_review_avoid", "name": "自审回避与升级", "value": None, "unit": "",
     "desc": "申请人与审批人相同则跳过该节点；必要时升级总经理；总经理本人为申请人且无更高审批人时需补充规则。",
     "clause": ("01.公司组织架构", "现有制度按照，总经理-人事部负责人-财务部负责人-运营部负责人-技术部负责人设置。")},
]


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", s or "")


def _graph_path() -> Path:
    custom = os.environ.get("V5_REAL_GRAPH_PATH")
    if custom:
        return Path(custom)
    return ROOT / REAL_GRAPH_REL


def _ins(conn, label: str, props: dict):
    sets = ", ".join(f"{k}: ${k}" for k in props)
    conn.execute(f"CREATE (n:`{label}` {{{sets}}})", props)


def _rel(conn, rel: str, from_label: str, from_key: str, to_label: str, to_key: str):
    conn.execute(
        f"MATCH (a:`{from_label}` {{_key: $a}}), (b:`{to_label}` {{_key: $b}}) "
        f"CREATE (a)-[:`{rel}`]->(b)",
        {"a": from_key, "b": to_key},
    )


def build_graph():
    conn_pg = psycopg2.connect(**PG_REAL)
    cur = conn_pg.cursor()
    cur.execute("SELECT chunk_id, doc_id, title, category, source_file, heading, seq, text "
                "FROM real_chunks ORDER BY doc_id, seq")
    chunk_rows = cur.fetchall()
    cur.execute("SELECT doc_id, title, category, source_file, sha256, chunk_count "
                "FROM real_documents ORDER BY source_file")
    doc_rows = cur.fetchall()
    conn_pg.close()
    if not chunk_rows or not doc_rows:
        raise SystemExit("v5_real.real_chunks 为空，请先运行 tools/build_real_pg.py")

    # 文档 / 条款
    doc_key = {}
    doc_by_title = {}
    docs = []
    for i, (doc_id, title, category, source_file, sha256, chunk_count) in enumerate(doc_rows, 1):
        key = f"RPOL-{i:02d}"
        doc_key[doc_id] = key
        m = {"key": key, "doc_id": doc_id, "title": title, "category": category,
             "source_file": source_file, "sha256": sha256, "chunk_count": chunk_count}
        docs.append(m)
        doc_by_title[title] = m
    clauses = []
    for chunk_id, doc_id, title, category, source_file, heading, seq, text in chunk_rows:
        clauses.append({
            "key": chunk_id, "chunk_id": chunk_id, "doc_key": doc_key.get(doc_id, ""),
            "heading": heading or title, "seq": int(seq or 0), "text": text or "",
            "chars": len(text or ""), "doc_title": title, "source_file": source_file,
        })

    # 组织（脱敏）
    org = load_real_people()
    people = org["people"]
    depts: dict[str, dict] = {}
    for p in people:
        for d in p["depts"]:
            depts.setdefault(d, {"name": d, "members": [], "head": None})
            if p["uid"] not in depts[d]["members"]:
                depts[d]["members"].append(p["uid"])
    for d, head_uid in org["dept_heads"].items():
        depts.setdefault(d, {"name": d, "members": [], "head": None})["head"] = head_uid
    dept_key = {d: f"RDEP-{i:02d}" for i, d in enumerate(sorted(depts), 1)}

    positions: dict[str, set] = {}
    for p in people:
        positions.setdefault(p["position"], set()).add(p["level_band"])
    pos_key = {n: f"RPOS-{i:02d}" for i, n in enumerate(sorted(positions), 1)}

    gov_roles = ["法人", "执行董事", "监事", "总经理"]
    gov_holder = {}
    for role in gov_roles:
        if role == "总经理":
            uid = org["gm_uid"]
        else:
            raw = org["governance"].get(role)
            uid = next((p["uid"] for p in people if p["raw_name"] == raw), None) if raw else None
        if uid:
            gov_holder[role] = uid

    # 独立真实图文件：重建（只含真实域）
    os.chdir(ROOT)
    rel_arg = os.environ.get("V5_REAL_GRAPH_PATH") or REAL_GRAPH_REL
    gp = Path(rel_arg)
    if not gp.is_absolute():
        gp = ROOT / gp
    gp.parent.mkdir(parents=True, exist_ok=True)
    if gp.exists():
        gp.unlink()
    # Kuzu 0.11.3 在 Windows 上不能打开含中文的绝对路径：默认用相对 ASCII 路径
    db_ref = str(rel_arg) if not Path(rel_arg).is_absolute() else str(gp)
    db = kuzu.Database(db_ref)
    g = kuzu.Connection(db)
    for ddl in NODE_DDL:
        g.execute(ddl)
    for rel, frm, to in REL_DDL:
        g.execute(f"CREATE REL TABLE {rel} (FROM {frm} TO {to})")

    for dname, info in depts.items():
        _ins(g, "Department", {
            "_key": dept_key[dname], "dept_id": dept_key[dname], "name": dname,
            "manager_uid": info["head"], "headcount": len(info["members"]),
            "source_doc": org["source_doc"],
        })
    for name, bands in positions.items():
        _ins(g, "Position", {
            "_key": pos_key[name], "position_id": pos_key[name], "name": name,
            "level_band": "manager" if "manager" in bands else "employee",
            "is_management": "manager" in bands,
        })
    for p in people:
        _ins(g, "Employee", {
            "_key": p["uid"], "uid": p["uid"], "display_name": p["display_name"],
            "position": p["position"], "level_band": p["level_band"],
            "primary_dept": p["depts"][0], "secondary_depts": ",".join(p["depts"][1:]),
            "management": p["level_band"] == "manager", "is_head": bool(p["is_head"]),
            "is_supervisor": bool(p["is_supervisor"]), "governance_roles": ",".join(p["governance_roles"]),
            "source_doc": org["source_doc"],
        })
    for i, role in enumerate(gov_roles, 1):
        uid = gov_holder.get(role)
        holder = next((p for p in people if p["uid"] == uid), None)
        _ins(g, "GovernanceRole", {
            "_key": f"RGOV-{i:02d}", "role": role, "holder_uid": uid,
            "holder_display": holder["display_name"] if holder else None,
            "source_doc": org["source_doc"],
        })
    for m in docs:
        _ins(g, "PolicyDocument", {
            "_key": m["key"], "doc_id": m["doc_id"], "title": m["title"], "category": m["category"],
            "source_file": m["source_file"], "sha256": m["sha256"], "chunk_count": m["chunk_count"],
        })
    for c in clauses:
        _ins(g, "PolicyClause", {
            "_key": c["key"], "chunk_id": c["chunk_id"], "doc_key": c["doc_key"],
            "heading": c["heading"], "seq": c["seq"], "text": c["text"], "chars": c["chars"],
        })
    scn_key = {}
    for i, sc in enumerate(SCENARIOS, 1):
        key = f"RSCN-{i:02d}"
        scn_key[sc["kind"]] = key
        _ins(g, "ApprovalScenario", {
            "_key": key, "kind": sc["kind"], "name": sc["name"], "category": sc["category"],
            "description": sc["description"], "basis_confidence": sc["confidence"],
            "required_documents": ",".join(sc.get("required") or []),
        })
    rule_key = {}
    for i, r in enumerate(RULES, 1):
        key = f"RRULE-{i:02d}"
        rule_key[r["key"]] = key
        _ins(g, "PolicyRule", {
            "_key": key, "rule_key": r["key"], "name": r["name"], "value": r["value"],
            "unit": r["unit"], "description": r["desc"],
        })

    # 关系：组织
    for p in people:
        _rel(g, "belongs_to_department", "Employee", p["uid"], "Department", dept_key[p["depts"][0]])
        for sd in p["depts"][1:]:
            _rel(g, "concurrently_at_department", "Employee", p["uid"], "Department", dept_key[sd])
        if p.get("manager_uid"):
            _rel(g, "reports_to", "Employee", p["uid"], "Employee", p["manager_uid"])
        _rel(g, "holds_position", "Employee", p["uid"], "Position", pos_key[p["position"]])
    for dname, info in depts.items():
        if info["head"]:
            _rel(g, "headed_by", "Department", dept_key[dname], "Employee", info["head"])
    for i, role in enumerate(gov_roles, 1):
        uid = gov_holder.get(role)
        if uid:
            _rel(g, "held_by", "GovernanceRole", f"RGOV-{i:02d}", "Employee", uid)
    for c in clauses:
        _rel(g, "contains_clause", "PolicyDocument", c["doc_key"], "PolicyClause", c["key"])

    def find_clause(doc_substr: str, quote: str):
        qn = _norm(quote)
        for c in clauses:
            if doc_substr and doc_substr not in c["doc_title"] and doc_substr not in c["source_file"]:
                continue
            if qn and qn in _norm(c["text"]):
                return c
        return None

    missing = []
    for sc in SCENARIOS:
        sk = scn_key[sc["kind"]]
        for dsub in sc["docs"]:
            m = doc_by_title.get(dsub) or next((x for t, x in doc_by_title.items() if dsub in t), None)
            if m:
                _rel(g, "governed_by", "ApprovalScenario", sk, "PolicyDocument", m["key"])
            else:
                missing.append(f"scenario_doc {sc['kind']} -> {dsub}")
        for dsub, quote in sc.get("cites") or []:
            c = find_clause(dsub, quote)
            if c:
                _rel(g, "cites_clause", "ApprovalScenario", sk, "PolicyClause", c["key"])
            else:
                missing.append(f"scenario_clause {sc['kind']} -> {dsub} :: {quote[:24]}")
        for rkey in sc.get("rules") or []:
            if rkey in rule_key:
                _rel(g, "uses_rule", "ApprovalScenario", sk, "PolicyRule", rule_key[rkey])
            else:
                missing.append(f"scenario_rule {sc['kind']} -> {rkey}")
    for r in RULES:
        dsub, quote = r["clause"]
        c = find_clause(dsub, quote)
        if c:
            _rel(g, "derived_from_clause", "PolicyRule", rule_key[r["key"]], "PolicyClause", c["key"])
        else:
            missing.append(f"rule_clause {r['key']} -> {dsub} :: {quote[:24]}")

    db.close()

    # 独立实体注册表（v5_real）
    pg = psycopg2.connect(**PG_REAL)
    pc = pg.cursor()
    pc.execute("TRUNCATE real_entity_registry, real_alias_evidence")
    registry, aliases = [], []
    for dname in depts:
        registry.append((dept_key[dname], "Department", dname, "Department", "confirmed"))
        aliases.append((dname, dept_key[dname], "Department", "real_org", "真实组织架构部门（脱敏）"))
    for name in positions:
        registry.append((pos_key[name], "Position", name, "Position", "confirmed"))
        aliases.append((name, pos_key[name], "Position", "real_org", "真实组织岗位"))
    for p in people:
        registry.append((p["uid"], "Employee", p["display_name"], "Employee", "confirmed"))
        aliases.append((p["display_name"], p["uid"], "Employee", "real_org", "真实人员名单（脱敏为姓+职位）"))
    for i, role in enumerate(gov_roles, 1):
        uid = gov_holder.get(role)
        if uid:
            holder = next(p for p in people if p["uid"] == uid)
            registry.append((f"RGOV-{i:02d}", "GovernanceRole", f"{role}·{holder['display_name']}",
                             "GovernanceRole", "confirmed"))
            aliases.append((role, f"RGOV-{i:02d}", "GovernanceRole", "real_org",
                            f"治理角色：{role}（{holder['display_name']}）"))
    for m in docs:
        registry.append((m["key"], "PolicyDocument", m["title"], "PolicyDocument", "confirmed"))
        aliases.append((m["title"], m["key"], "PolicyDocument", "real_policy", "真实制度文档"))
        short = m["title"].split(".", 1)[-1]
        if short and short != m["title"]:
            aliases.append((short, m["key"], "PolicyDocument", "real_policy", "真实制度文档简称"))
    for i, sc in enumerate(SCENARIOS, 1):
        key = scn_key[sc["kind"]]
        registry.append((key, "ApprovalScenario", sc["name"], "ApprovalScenario", "confirmed"))
        aliases.append((sc["name"], key, "ApprovalScenario", "real_policy", "真实审批场景"))
    for i, r in enumerate(RULES, 1):
        key = rule_key[r["key"]]
        registry.append((key, "PolicyRule", r["name"], "PolicyRule", "confirmed"))
        aliases.append((r["name"], key, "PolicyRule", "real_policy", "真实制度规则"))
    for row in registry:
        pc.execute("INSERT INTO real_entity_registry (id, type, name, source_table, status) VALUES (%s,%s,%s,%s,%s)", row)
    for alias, nid, ntype, method, evidence in aliases:
        if alias:
            pc.execute("INSERT INTO real_alias_evidence (alias, node_id, type, method, evidence, chunk_id) "
                       "VALUES (%s,%s,%s,%s,%s,NULL) ON CONFLICT DO NOTHING",
                       (alias, nid, ntype, method, evidence))
    pg.commit()
    pg.close()

    if missing:
        print("未能落地的引用（需检查）：")
        for x in missing:
            print("  -", x)
    print(f"真实独立图入图完成：{gp}")
    print(f"  组织 {len(people)} 人 / {len(depts)} 部门 / {len(positions)} 岗位 / {len(gov_holder)} 治理角色；"
          f"制度 {len(docs)} 文档 / {len(clauses)} 条款 / {len(SCENARIOS)} 场景 / {len(RULES)} 规则；"
          f"独立注册表 {len(registry)} 条")
    return missing


def update_ontology():
    node_types, rel_types = {}, {}
    for label, (cn, cols) in NODE_META.items():
        node_types[label] = {
            "label_cn": cn, "source_table": label, "pk": ["_key"], "graph_key": "_key",
            "attributes": {c: "text" for c in cols}, "dataset": "real",
        }
    for rel, frm, to in REL_DDL:
        rel_types[rel] = {"from": frm, "to": to, "via": None, "label_cn": REL_CN.get(rel, rel),
                          "dataset": "real"}
    content = {"scope": "real", "dataset": "real", "node_types": node_types, "relation_types": rel_types}
    raw = json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    sha = hashlib.sha256(raw.encode("utf-8")).hexdigest()

    conn = psycopg2.connect(**PG_REAL)
    cur = conn.cursor()
    cur.execute("""CREATE TABLE IF NOT EXISTS real_ontology_version (
        version text primary key, created_at date default current_date,
        sha256 text not null, content jsonb not null, note text)""")
    cur.execute("SELECT version, sha256 FROM real_ontology_version ORDER BY created_at, version")
    rows = cur.fetchall()
    version = next((v for v, s in rows if s == sha), None)
    if not version:
        nums = [int(v.split(".")[-1]) for v, _ in rows if v.startswith("real-v1.") and v.split(".")[-1].isdigit()]
        version = f"real-v1.{max(nums) + 1 if nums else 0}"
        cur.execute("INSERT INTO real_ontology_version (version, created_at, sha256, content, note) "
                    "VALUES (%s,%s,%s,%s,%s)",
                    (version, date.today().isoformat(), sha, json.dumps(content, ensure_ascii=False),
                     f"真实企业域独立本体：{len(node_types)} 节点 / {len(rel_types)} 关系（real-only）"))
        conn.commit()
        print(f"真实独立本体新版本 {version}：{len(node_types)} 节点 / {len(rel_types)} 关系")
    else:
        print(f"真实独立本体未变：{version}")
    conn.close()

    doc = {"ontology_version": version, "created_at": date.today().isoformat(), "sha256": sha, **content}
    (ROOT / "ontology" / "real_ontology.json").write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    (ROOT / "ontology" / f"real_ontology_{version}.json").write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    print("写出 ontology/real_ontology.json 与", f"ontology/real_ontology_{version}.json")
    return version


def verify():
    os.chdir(ROOT)
    rel_arg = os.environ.get("V5_REAL_GRAPH_PATH") or REAL_GRAPH_REL
    gp = Path(rel_arg)
    if not gp.is_absolute():
        gp = ROOT / gp
    if not gp.exists():
        print("真实图不存在：", gp)
        return 1
    db_ref = str(rel_arg) if not Path(rel_arg).is_absolute() else str(gp)
    db = kuzu.Database(db_ref, read_only=True)
    g = kuzu.Connection(db)
    rows = g.execute("CALL show_tables() RETURN *").get_as_df().to_dict("records")
    nt = sorted(r["name"] for r in rows if r.get("type") == "NODE")
    rt = sorted(r["name"] for r in rows if r.get("type") == "REL")
    print("=== 真实独立图 ===")
    print("节点类型:", len(nt), nt)
    print("关系类型:", len(rt), rt)
    total_n = 0
    for lb in nt:
        c = int(g.execute(f"MATCH (n:`{lb}`) RETURN count(n)").get_as_df().iloc[0, 0])
        total_n += c
        print(f"  {lb}: {c}")
    total_r = 0
    for rel in rt:
        c = int(g.execute(f"MATCH ()-[e:`{rel}`]->() RETURN count(e)").get_as_df().iloc[0, 0])
        total_r += c
        print(f"  {rel}: {c}")
    print(f"真实独立图合计：{total_n} 节点 / {total_r} 关系")
    print("=== 抽样验证 ===")
    print(" 余工程师→直属上级:", g.execute(
        "MATCH (e:Employee {_key:'REMP-10'})-[:reports_to]->(m:Employee) RETURN e.display_name AS emp, m.display_name AS manager"
    ).get_as_df().to_dict("records"))
    print(" 技术部→负责人:", g.execute(
        "MATCH (d:Department {name:'技术部'})-[:headed_by]->(e:Employee) RETURN d.name AS dept, e.display_name AS head"
    ).get_as_df().to_dict("records"))
    print(" 胡部长→兼任部门:", g.execute(
        "MATCH (e:Employee {_key:'REMP-04'})-[:concurrently_at_department]->(d:Department) RETURN e.display_name AS person, d.name AS dept"
    ).get_as_df().to_dict("records"))
    print(" 出差申请→引用条款:", g.execute(
        "MATCH (s:ApprovalScenario {kind:'travel_application'})-[:cites_clause]->(c:PolicyClause) RETURN left(c.text, 50) AS text LIMIT 3"
    ).get_as_df().to_dict("records"))
    print(" 差旅办法→条款数:", g.execute(
        "MATCH (d:PolicyDocument {title:'05.差旅费用管理办法'})-[:contains_clause]->(c:PolicyClause) RETURN count(c) AS clauses"
    ).get_as_df().to_dict("records"))
    db.close()
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--skip-ontology", action="store_true")
    a = ap.parse_args()
    if a.verify:
        return verify()
    missing = build_graph()
    if not a.skip_ontology:
        update_ontology()
    verify()
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())

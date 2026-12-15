# -*- coding: utf-8 -*-
"""把现在这张图的"本体"写成一份带版本的文件，并记进 PG。

本体 = 节点类型（40）+ 关系类型（39）+ 每个类型的属性（来自 schema.json）。
版本化：版本号 + 内容 sha256；只有内容变了才发新版本，旧版本留在 PG 里不删。

输出：
  ontology/v5_ontology_v<X>.json     仓库里的正式本体文件（可 diff）
  PG 表 ontology_version(version, created_at, sha256, content)
"""
import hashlib
import json
import sys
from datetime import date
from pathlib import Path

import kuzu
import psycopg2

ROOT = Path(__file__).resolve().parent.parent
SCHEMA = json.load(open(ROOT / "data" / "v5" / "schema" / "schema.json", encoding="utf-8"))
GRAPH = Path(r"E:\v5_graph\v5.kuzu")
SVN = ROOT / "ontology" / "v5_ontology.json"   # 当前版本（content 稳定；version 另记）
ONT_DIR = ROOT / "ontology"

LABEL_CN = {
    "customer": "客户", "contract": "合同", "order": "订单", "invoice": "发票", "receipt": "回款",
    "project": "项目", "task": "任务", "bug": "缺陷", "employee": "员工", "department": "部门",
    "team": "小组", "product": "产品", "product_line": "产品线", "gpu_cluster": "GPU集群",
    "gpu_order": "GPU订单", "hardware_failure": "硬件故障", "api_tenant": "API租户",
    "api_incident": "API事件", "agent_app": "Agent应用", "subscription": "订阅",
    "asset": "资产", "lead": "线索客户", "test_case": "测试用例", "sprint": "迭代",
    "milestone": "里程碑", "acceptance": "验收单", "deploy_record": "发布记录",
    "change_order": "变更单", "competition_intel": "竞品情报", "purchase_request": "采购申请",
    "api_key": "API密钥", "quota_plan": "配额套餐", "model_catalog": "模型目录",
    "model_version": "模型版本", "agent_template": "Agent模板", "dataset": "数据集",
    "experiment": "实验", "training_job": "训练任务", "job_level_system": "职级", "refund": "退款",
}


def build():
    """从图（Kùzu）+ schema 生成本体内容（content 部分，不含版本元数据）。"""
    db = kuzu.Database(str(GRAPH), read_only=True)
    c = kuzu.Connection(db)

    r = c.execute("CALL show_tables() RETURN *")
    nodes, rels = [], []
    while r.has_next():
        row = r.get_next()
        (nodes if row[2] != "REL" else rels).append(row[1])

    node_types = {}
    for label in nodes:
        t = SCHEMA.get(label, {})
        attrs = {col: meta.get("type", "text") for col, meta in t.get("columns", {}).items()}
        node_types[label] = {
            "label_cn": LABEL_CN.get(label, label),
            "source_table": label,
            "pk": t.get("pk", []),
            "graph_key": "_key",
            "attributes": attrs,
        }

    rel_types = {}
    for rel in rels:
        info = c.execute(f"CALL show_connection('{rel}') RETURN *")
        from_t, to_t = None, None
        if info.has_next():
            row = info.get_next()
            from_t, to_t = row[0], row[1]
        # via：读一条边
        via = None
        try:
            q = c.execute(f"MATCH ()-[e:`{rel}`]->() RETURN e.via LIMIT 1")
            if q.has_next():
                via = q.get_next()[0]
        except Exception:
            pass
        rel_types[rel] = {"from": from_t, "to": to_t, "via": via}
    return {"node_types": node_types, "relation_types": rel_types}


def main():
    content = build()
    raw = json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    sha = hashlib.sha256(raw.encode("utf-8")).hexdigest()

    conn = psycopg2.connect(dbname="v5", user="postgres", host="127.0.0.1")
    cur = conn.cursor()
    cur.execute("""CREATE TABLE IF NOT EXISTS ontology_version (
        version text primary key, created_at date default current_date,
        sha256 text not null, content jsonb not null, note text)""")
    cur.execute("SELECT version, sha256 FROM ontology_version ORDER BY created_at DESC")
    rows = cur.fetchall()
    if any(s == sha for _, s in rows):
        version = next(v for v, s in rows if s == sha)
        print(f"本体没变，仍是 {version}（sha {sha[:12]}）")
    else:
        ver = "v1.0" if not rows else "v1." + str(len(rows))
        cur.execute("INSERT INTO ontology_version (version, created_at, sha256, content, note) "
                    "VALUES (%s, %s, %s, %s, %s)",
                    (ver, date.today().isoformat(), sha, json.dumps(content, ensure_ascii=False),
                     f"节点类型 {len(content['node_types'])} / 关系类型 {len(content['relation_types'])}"))
        conn.commit()
        version = ver
        print(f"新本体版本 {version}（sha {sha[:12]}）："
              f"{len(content['node_types'])} 类型 / {len(content['relation_types'])} 关系")

    # 写文件：当前版本 + 该版本的归档
    ONT_DIR.mkdir(parents=True, exist_ok=True)
    doc = {"ontology_version": version, "created_at": date.today().isoformat(), "sha256": sha,
           **content}
    (ONT_DIR / f"v5_ontology_{version}.json").write_text(
        json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    (ONT_DIR / "v5_ontology.json").write_text(
        json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    print("写出:", ONT_DIR / f"v5_ontology_{version}.json")


if __name__ == "__main__":
    sys.exit(main())

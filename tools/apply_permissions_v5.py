# -*- coding: utf-8 -*-
"""把 V5 权限从「internal 一刀切 66 张表 + hr 2 张」拆成权限包，并给文档块打 permission 标签。

输入：tools/permission_packages.json（权限定义 / 可见表 / 用户授权）
      data/v5/chunks/*.jsonl（chunk 的 permission 字段）+ PG v5_chunks.permission

用法（同时是 run_pipeline.py 的 7_permissions 阶段，在 7_detail 之后、7_fts 之前）：
    python tools/apply_permissions_v5.py            # 改 DB + 回写 jsonl
    python tools/apply_permissions_v5.py --dry-run  # 只看结果不落库/不写文件

inbox 块（chunk_type='inbox'）的 permission 由入库时指定，这里跳过不重算。

文档块 permission 取值：internal / sales / rd / admin / hr
（对应 v5_permission_scopes.scope；检索里 permission 必须命中用户 scope，NULL/unclassified 对所有人不可见——fail-closed）
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import psycopg2

ROOT = Path(__file__).resolve().parent.parent
PKG = Path(__file__).with_name("permission_packages.json")
CHUNK_DIR = ROOT / "data" / "v5" / "chunks"
SCHEMA_JSON = ROOT / "data" / "v5" / "schema" / "schema.json"

DDL = """
CREATE TABLE IF NOT EXISTS v5_permission_defs (
    perm text primary key,
    description text
);
CREATE TABLE IF NOT EXISTS v5_permission_scopes (
    perm text not null,
    scope text not null,
    primary key (perm, scope)
);
CREATE TABLE IF NOT EXISTS v5_permission_tables (
    perm text not null,
    table_name text not null,
    primary key (perm, table_name)
);
CREATE TABLE IF NOT EXISTS v5_user_permissions (
    uid text not null,
    perm text not null,
    granted_at timestamptz default now(),
    primary key (uid, perm)
);
"""

JSONL_FILES = ["md_chunks.jsonl", "pdf_contracts.jsonl", "docs_chunks.jsonl", "inbox_chunks.jsonl"]


def doc_permission(doc_id: str) -> str:
    """按 doc_id 路径/标题给文档块定 permission（模拟数据，粗粒度）。
    规则顺序：更具体的先判。"""
    d = doc_id or ""
    # 明细摘要
    if d.startswith("detail/salary") or d.startswith("detail/attendance"):
        return "hr"
    if d.startswith("detail/"):          # api / app / gpu / test_run
        return "rd"
    # 合同
    if d.startswith("contracts/"):
        return "sales"
    # SOP：按编号职能分
    if d.startswith("sop/"):
        if any(k in d for k in ("SOP-API", "SOP-OPS", "SOP-SEC", "SOP-DEL")):
            return "rd"
        if any(k in d for k in ("SOP-CS", "SOP-PRE", "SOP-PRI")):
            return "sales"
        if any(k in d for k in ("SOP-FIN", "SOP-HR")):
            return "admin"
        return "internal"
    # 产品线文档
    if d.startswith("L1_大模型API平台") or d.startswith("L2_GPU算力"):
        return "rd"
    if d.startswith("L3_Agent平台"):
        return "sales" if "案例" in d else "rd"
    if d.startswith("L4_行业解决方案"):
        return "sales"
    # 主数据
    if d.startswith("S0_主数据"):
        return "admin"          # 发票台账
    if d.startswith("C0_公司层"):
        return "admin"          # 客户营收明细 / 预算执行：管理层/财务
    # 会议：按标题主题分——客户/商务类→sales；组织/人事→admin；技术/运维→rd；其余经营会→admin
    if d.startswith("meetings/"):
        if any(k in d for k in ("客户", "竞标", "定价", "降价", "合同", "挽留",
                                "续约", "赔付", "安抚", "回款")):
            return "sales"
        if any(k in d for k in ("组织扩编", "离职", "交接", "招聘")):
            return "admin"
        if any(k in d for k in ("GPU", "H100", "掉卡", "限流", "密钥", "安全", "API",
                                "容量", "集群", "故障", "发布评审", "研发", "产品")):
            return "rd"
        return "admin"          # 经营周会/预算/目标/复盘
    # 报告
    if d.startswith("reports/"):
        if "培训" in d:
            return "admin"
        if "机房" in d or "模型评测" in d:
            return "rd"
        return "admin"          # 经营月报
    # 复盘
    if d.startswith("reviews/"):
        if any(k in d for k in ("组织", "招聘", "扩编", "交接", "离职", "预算", "费用", "年度经营", "培训")):
            return "admin"
        if any(k in d for k in ("客户", "竞标", "定价", "降价", "回款", "合同", "挽留",
                                "流失", "满意度", "验收", "项目", "交付")):
            return "sales"
        return "rd"             # 发布/机房/故障/集群/安全/API容量/模型
    return "unclassified"      # 兜底 fail-closed：没有规则认领的文档不给任何人看


def _jsonl_docs():
    """读所有 jsonl 里的 doc_id（去重）。"""
    out = set()
    for f in JSONL_FILES:
        p = CHUNK_DIR / f
        if not p.exists():
            continue
        for line in p.read_text(encoding="utf-8").splitlines():
            if line.strip():
                c = json.loads(line)
                out.add(c.get("doc_id") or "")
    return {d for d in out if d}


def apply_db(cur, cfg: dict) -> None:
    schema = json.loads(SCHEMA_JSON.read_text(encoding="utf-8"))
    all_tables = set(schema)
    for perm, defn in cfg["defs"].items():
        bad = sorted(set(defn["tables"]) - all_tables)
        if bad:
            raise SystemExit(f"{perm} 里有不存在的表: {bad}")
    cur.execute(DDL)
    for t in ("v5_user_permissions", "v5_permission_tables", "v5_permission_scopes", "v5_permission_defs"):
        cur.execute(f"DELETE FROM {t}")
    for perm, defn in cfg["defs"].items():
        cur.execute("INSERT INTO v5_permission_defs (perm, description) VALUES (%s,%s)", (perm, defn.get("description", "")))
        for sc in defn.get("scopes", []):
            cur.execute("INSERT INTO v5_permission_scopes (perm, scope) VALUES (%s,%s)", (perm, sc))
        for tb in defn["tables"]:
            cur.execute("INSERT INTO v5_permission_tables (perm, table_name) VALUES (%s,%s)", (perm, tb))
    for uid, perms in cfg["users"].items():
        for p in perms:
            cur.execute("INSERT INTO v5_user_permissions (uid, perm) VALUES (%s,%s) ON CONFLICT DO NOTHING", (uid, p))


def rewrite_jsonl(dry: bool) -> dict:
    stats: dict = {}
    for f in JSONL_FILES:
        p = CHUNK_DIR / f
        if not p.exists():
            continue
        lines = []
        for line in p.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            c = json.loads(line)
            if c.get("chunk_type") == "inbox":
                # inbox 块用入库时选定的 permission（v5_inbox_add 校验过），不按 doc_id 重算；
                # 但真实企业数据域强制 real（只有显式授 data:real 的账号能看）
                if (c.get("dataset") or "").strip().lower() == "real":
                    perm = "real"
                else:
                    perm = c.get("permission") or "internal"
            else:
                perm = doc_permission(c.get("doc_id") or "")
            c["permission"] = perm
            stats[perm] = stats.get(perm, 0) + 1
            lines.append(json.dumps(c, ensure_ascii=False))
        if not dry:
            p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return stats


def update_db_chunks(cur, dry: bool) -> dict:
    cur.execute("SELECT DISTINCT doc_id, chunk_type FROM v5_chunks")
    rows = cur.fetchall()
    inbox_docs = {d for d, t in rows if t == "inbox"}
    docs = sorted({d for d, _ in rows} - inbox_docs)
    stats: dict = {}
    for d in docs:
        perm = doc_permission(d)
        stats[perm] = stats.get(perm, 0) + 1
        if not dry:
            cur.execute("UPDATE v5_chunks SET permission=%s WHERE doc_id=%s", (perm, d))
    # 真实企业数据域强制 real（inbox 文档也一起；synthetic inbox 不动）
    cur.execute("SELECT count(*) FROM v5_chunks WHERE dataset='real' AND permission<>'real'")
    n_real = cur.fetchone()[0]
    if n_real:
        stats["real"] = stats.get("real", 0) + n_real
        if not dry:
            cur.execute("UPDATE v5_chunks SET permission='real' WHERE dataset='real'")
    return stats


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    cfg = json.loads(PKG.read_text(encoding="utf-8"))
    conn = psycopg2.connect(dbname="v5", user="postgres", host="127.0.0.1")
    conn.autocommit = False
    try:
        cur = conn.cursor()
        if not a.dry_run:
            apply_db(cur, cfg)
        else:
            # dry-run 也校验表名
            all_tables = set(json.loads(SCHEMA_JSON.read_text(encoding="utf-8")))
            for perm, defn in cfg["defs"].items():
                bad = sorted(set(defn["tables"]) - all_tables)
                if bad:
                    raise SystemExit(f"{perm} 里有不存在的表: {bad}")
        jstats = rewrite_jsonl(a.dry_run)
        cstats = update_db_chunks(cur, a.dry_run)
        if a.dry_run:
            conn.rollback()
        else:
            conn.commit()
        print("table packages:", {k: len(v["tables"]) for k, v in cfg["defs"].items()})
        print("jsonl chunks by permission:", dict(sorted(jstats.items(), key=lambda kv: -kv[1])))
        print("db docs by permission:", dict(sorted(cstats.items(), key=lambda kv: -kv[1])))
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

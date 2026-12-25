# -*- coding: utf-8 -*-
"""真实企业数据独立入库：独立 PG 库 `v5_real`（不与模拟数据 v5 混库）。

只读 `真实数据/` 13 份 docx：
  - 解析 → 脱敏（真实姓名→姓+职位；手机号/证件号/统一社会信用代码打码）→ 切块（13 份 → 67 块）
  - bge-m3 编码（1024 维）→ `v5_real.real_chunks`；jieba 分词 + tsvector/GIN
  - 独立权限表 `real_permission_defs/scopes/user_permissions`（真实域账号才可读）
  - 独立真实域脱敏账号 `real_accounts`（17 人，显示名为姓+职位/岗位）
  - 不碰模拟库 v5 的任何表

用法：
    .venv\\Scripts\\python.exe tools\\build_real_pg.py

2026-12-25 起推荐走 tools/run_real_pipeline.py（总控/影子表/原子换图/自检/real_meta）。
本脚本留着当手动入口；DDL 里补了共用检索 retrieve_v5 要的兼容列（chunk_type/doc_date/doc_type/candidate_entities）。
"""
from __future__ import annotations

import hashlib
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

import psycopg2
from psycopg2.extras import execute_values

from real_anonymize import load_real_people, sanitize_text

ROOT = Path(__file__).resolve().parent.parent
REAL_SOURCE = ROOT / "真实数据"
REAL_DB = os.environ.get("V5_REAL_PG_DB", "v5_real")
MAX_LEN = 800


def _load_env() -> None:
    p = ROOT / ".env"
    if not p.exists():
        return
    for raw in p.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_env()


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def ensure_database() -> None:
    conn = psycopg2.connect(dbname="postgres", user="postgres", host="127.0.0.1")
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute("SELECT 1 FROM pg_database WHERE datname=%s", (REAL_DB,))
    if not cur.fetchone():
        cur.execute(f'CREATE DATABASE "{REAL_DB}"')
        print(f"已创建独立真实库：{REAL_DB}")
    else:
        print(f"独立真实库已存在：{REAL_DB}（重建真实域表）")
    conn.close()


def _docx_text(path: Path) -> str:
    from docx import Document
    d = Document(path)
    parts = [p.text for p in d.paragraphs if p.text.strip()]
    for t in d.tables:
        for r in t.rows:
            parts.append(" | ".join(c.text.strip() for c in r.cells))
    return "\n".join(parts)


def _split_text(text: str, limit: int = MAX_LEN) -> list[str]:
    paras = [p.strip() for p in re.split(r"\n\s*\n", text or "") if p.strip()]
    if not paras:
        return []
    out, buf = [], ""
    for p in paras:
        if len(p) > limit:
            for i in range(0, len(p), limit):
                out.append(p[i:i + limit])
            continue
        if buf and len(buf) + 1 + len(p) > limit:
            out.append(buf)
            buf = p
        else:
            buf = f"{buf}\n{p}" if buf else p
    if buf:
        out.append(buf)
    return out


def _category(rel: str) -> str:
    if "财务制度" in rel:
        return "财务制度"
    if "人事制度" in rel:
        return "人事制度"
    if "组织架构" in rel:
        return "组织架构"
    return "其他"


def _tokenize(text: str, jieba_mod) -> list[str]:
    cjk = re.compile(r"[\u4e00-\u9fff]+")
    alnum = re.compile(r"[0-9A-Za-z]+")
    ok = re.compile(r"[0-9A-Za-z\u4e00-\u9fff]")
    out: list[str] = []
    for t in jieba_mod.cut(text or "", HMM=True):
        t = t.strip()
        if len(t) >= 2 and ok.search(t):
            out.append(t.lower())
    for run in cjk.findall(text or ""):
        for i in range(len(run) - 1):
            out.append(run[i:i + 2])
    for m in alnum.findall(text or ""):
        if len(m) >= 2:
            out.append(m.lower())
    return out


def _encode(texts: list[str]) -> list[list[float]]:
    import torch
    from transformers import AutoModel, AutoTokenizer
    mp = os.environ.get("V5_EMBED_MODEL_PATH") or str(ROOT / "models" / "bge-m3")
    path = Path(mp)
    if not path.is_absolute() and (ROOT / path).exists():
        path = ROOT / path
    model_ref = str(path) if path.exists() else "BAAI/bge-m3"
    tok = AutoTokenizer.from_pretrained(model_ref, local_files_only=True)
    model = AutoModel.from_pretrained(model_ref, local_files_only=True)
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    model = model.to(dev).eval()
    out: list[list[float]] = []
    batch = 16
    with torch.no_grad():
        for i in range(0, len(texts), batch):
            enc = tok(texts[i:i + batch], padding=True, truncation=True, max_length=512,
                      return_tensors="pt").to(dev)
            v = model(**enc).last_hidden_state[:, 0]
            v = torch.nn.functional.normalize(v, p=2, dim=1)
            out.extend(v.cpu().tolist())
    return out


DDL = """
CREATE EXTENSION IF NOT EXISTS vector;
DROP TABLE IF EXISTS real_chunks CASCADE;
DROP TABLE IF EXISTS real_documents CASCADE;
DROP TABLE IF EXISTS real_permission_defs CASCADE;
DROP TABLE IF EXISTS real_permission_scopes CASCADE;
DROP TABLE IF EXISTS real_user_permissions CASCADE;
DROP TABLE IF EXISTS real_accounts CASCADE;
DROP TABLE IF EXISTS real_ingest_log CASCADE;
DROP TABLE IF EXISTS real_entity_registry CASCADE;
DROP TABLE IF EXISTS real_alias_evidence CASCADE;

CREATE TABLE real_documents (
  doc_id text PRIMARY KEY,
  title text NOT NULL,
  category text,
  source_file text NOT NULL,
  sha256 text NOT NULL UNIQUE,
  chars int NOT NULL,
  chunk_count int NOT NULL DEFAULT 0,
  permission text NOT NULL DEFAULT 'real',
  dataset text NOT NULL DEFAULT 'real',
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE real_chunks (
  chunk_id text PRIMARY KEY,
  doc_id text NOT NULL REFERENCES real_documents(doc_id) ON DELETE CASCADE,
  title text NOT NULL,
  category text,
  source_file text NOT NULL,
  heading text,
  seq int NOT NULL,
  text text NOT NULL,
  permission text NOT NULL DEFAULT 'real',
  dataset text NOT NULL DEFAULT 'real',
  vec vector(1024),
  tokens text,
  tok_len int,
  tsv tsvector,
  chunk_type text NOT NULL DEFAULT 'section',
  doc_date date,
  doc_type text,
  candidate_entities text[]
);
CREATE INDEX ix_real_chunks_doc ON real_chunks(doc_id);
CREATE INDEX ix_real_chunks_vec ON real_chunks USING hnsw (vec vector_cosine_ops);
CREATE INDEX ix_real_chunks_tsv ON real_chunks USING gin (tsv);

CREATE TABLE real_permission_defs (
  perm text PRIMARY KEY,
  description text NOT NULL
);
CREATE TABLE real_permission_scopes (
  perm text NOT NULL,
  scope text NOT NULL,
  PRIMARY KEY (perm, scope)
);
CREATE TABLE real_accounts (
  uid text PRIMARY KEY,
  username text UNIQUE NOT NULL,
  display_name text NOT NULL,
  dept text,
  position text,
  level_band text,
  is_head boolean DEFAULT false,
  is_supervisor boolean DEFAULT false,
  governance_roles text,
  source_doc text,
  status text NOT NULL DEFAULT 'active'
);
CREATE TABLE real_user_permissions (
  uid text NOT NULL,
  perm text NOT NULL,
  granted_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (uid, perm)
);
CREATE TABLE real_entity_registry (
  id text PRIMARY KEY,
  type text NOT NULL,
  name text,
  source_table text,
  status text DEFAULT 'confirmed'
);
CREATE TABLE real_alias_evidence (
  alias text NOT NULL,
  node_id text NOT NULL,
  type text,
  method text NOT NULL,
  evidence text NOT NULL,
  chunk_id text,
  PRIMARY KEY (alias, node_id, method, evidence)
);
CREATE TABLE real_ingest_log (
  run_id text PRIMARY KEY,
  at timestamptz NOT NULL DEFAULT now(),
  real_db text,
  docs int,
  chunks int,
  vec_ok int,
  tsv_ok int,
  sensitive_hits int,
  note text
);
"""


def main() -> int:
    t0 = time.time()
    ensure_database()
    files = sorted(p for p in REAL_SOURCE.rglob("*.docx") if p.is_file() and not p.name.startswith("~$"))
    if not files:
        raise SystemExit(f"真实数据目录没有 docx：{REAL_SOURCE}")

    import jieba
    for w in ("差旅费用管理办法", "费用报销管理办法", "资金支付管理办法", "财务票据及印章管理办法",
              "无据支出审批单", "费用报销单", "会议申请表", "培训通知", "保密确认书", "离职交接单"):
        jieba.add_word(w)
    jieba.initialize()

    # 解析 + 脱敏 + 切块
    docs, chunks = [], []
    for idx, p in enumerate(files, 1):
        rel = str(p.relative_to(REAL_SOURCE)).replace("\\", "/")
        raw = p.read_bytes()
        sha = hashlib.sha256(raw).hexdigest()
        text = sanitize_text(_docx_text(p))
        doc_id = f"real:{sha[:16]}"
        title = p.stem
        category = _category(rel)
        pieces = _split_text(text)
        docs.append({
            "doc_id": doc_id, "title": title, "category": category, "source_file": rel,
            "sha256": sha, "chars": len(text), "chunk_count": len(pieces),
        })
        for i, piece in enumerate(pieces):
            chunk_id = f"{doc_id}#s{i}"
            chunks.append({
                "chunk_id": chunk_id, "doc_id": doc_id, "title": title, "category": category,
                "source_file": rel, "heading": f"real · {rel}", "seq": i, "text": piece,
                "permission": "real", "dataset": "real",
            })

    # 向量
    vecs = _encode([c["text"] for c in chunks])

    # 账号（真实域脱敏：姓+职位/岗位）
    org = load_real_people()
    people = org["people"]

    conn = psycopg2.connect(dbname=REAL_DB, user="postgres", host="127.0.0.1")
    cur = conn.cursor()
    cur.execute(DDL)

    for d in docs:
        cur.execute(
            """INSERT INTO real_documents (doc_id, title, category, source_file, sha256, chars, chunk_count)
               VALUES (%(doc_id)s,%(title)s,%(category)s,%(source_file)s,%(sha256)s,%(chars)s,%(chunk_count)s)""",
            d,
        )

    rows = []
    for c, v in zip(chunks, vecs):
        toks = _tokenize(c["text"], jieba)
        rows.append((
            c["chunk_id"], c["doc_id"], c["title"], c["category"], c["source_file"], c["heading"],
            c["seq"], c["text"], c["permission"], c["dataset"],
            "[" + ",".join(f"{x:.6f}" for x in v) + "]",
            " ".join(toks), len(toks),
        ))
    execute_values(cur, """INSERT INTO real_chunks
        (chunk_id, doc_id, title, category, source_file, heading, seq, text, permission, dataset,
         vec, tokens, tok_len) VALUES %s""", rows, page_size=200)
    cur.execute("UPDATE real_chunks SET tsv = to_tsvector('simple', tokens)")

    # 脱敏账号 + 独立权限
    cur.execute("INSERT INTO real_permission_defs (perm, description) VALUES (%s,%s)",
                ("data:real", "真实企业数据域（独立 PG 库 v5_real，仅真实域账号可读）"))
    cur.execute("INSERT INTO real_permission_scopes (perm, scope) VALUES (%s,%s)", ("data:real", "real"))
    for p in people:
        cur.execute(
            """INSERT INTO real_accounts (uid, username, display_name, dept, position, level_band,
               is_head, is_supervisor, governance_roles, source_doc)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (p["uid"], p["uid"], p["display_name"], p["depts"][0], p["position"], p["level_band"],
             bool(p["is_head"]), bool(p["is_supervisor"]), ",".join(p["governance_roles"]), org["source_doc"]),
        )
        cur.execute("INSERT INTO real_user_permissions (uid, perm) VALUES (%s,%s)", (p["uid"], "data:real"))

    # 自检
    cur.execute("SELECT count(*) FROM real_chunks WHERE vec IS NULL")
    vec_null = cur.fetchone()[0]
    cur.execute("SELECT count(*) FROM real_chunks WHERE tsv IS NULL")
    tsv_null = cur.fetchone()[0]
    cur.execute("""SELECT count(*) FROM real_chunks WHERE
        text ~ '(蒋兴莉|胡雪爽|杜威豪|余萄|杨林坤|赵嘉鑫|易晨翔|刘伊琳|万睿|夏萍|易倩|吴佳娣|夏明月|张惠颖|苟馨宇|胡强|田绍据)'
        OR text ~ '1[3-9][0-9]{9}' OR text ~ '[0-9A-HJ-NPQRTUWXY]{18}'""")
    sensitive = cur.fetchone()[0]
    run_id = "real-" + datetime.now().strftime("%Y%m%d-%H%M%S")
    cur.execute(
        """INSERT INTO real_ingest_log (run_id, real_db, docs, chunks, vec_ok, tsv_ok, sensitive_hits, note)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
        (run_id, REAL_DB, len(docs), len(chunks), len(chunks) - vec_null, len(chunks) - tsv_null,
         sensitive, "真实数据独立入库（脱敏、向量、FTS、权限、账号）；不触碰模拟库 v5"),
    )
    conn.commit()

    cur.execute("SELECT count(*), count(DISTINCT doc_id) FROM real_chunks")
    n_chunks, n_docs = cur.fetchone()
    cur.execute("SELECT count(*) FROM real_accounts")
    n_accounts = cur.fetchone()[0]
    cur.execute("SELECT count(*) FROM real_user_permissions WHERE perm='data:real'")
    n_grant = cur.fetchone()[0]
    conn.close()

    print(f"真实独立库 {REAL_DB} 入库完成（{time.time() - t0:.1f}s）：")
    print(f"  文档 {len(docs)} 份 → 块 {n_chunks}（覆盖文档 {n_docs}）")
    print(f"  向量非空 {len(chunks) - vec_null}/{len(chunks)}；FTS 非空 {len(chunks) - tsv_null}/{len(chunks)}")
    print(f"  敏感信息命中 {sensitive}；真实脱敏账号 {n_accounts}，data:real 授权 {n_grant}")
    print(f"  权限/账号/检索表均在独立库 {REAL_DB}，模拟库 v5 未改动")
    return 0 if (vec_null == 0 and tsv_null == 0 and sensitive == 0 and len(docs) == 13) else 1


if __name__ == "__main__":
    sys.exit(main())

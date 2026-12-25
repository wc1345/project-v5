# -*- coding: utf-8 -*-
"""真实域（v5_real）数据处理一条龙：按阶段跑，状态写 real_pipeline_runs，可断点续跑。

    python tools/run_real_pipeline.py --list
    python tools/run_real_pipeline.py                 # 从这个阶段全跑
    python tools/run_real_pipeline.py --start 1_chunks
    python tools/run_real_pipeline.py --only 1_chunks,4_selfcheck
    python tools/run_real_pipeline.py --resume        # 接着最近一条没跑完的运行继续

照模拟域 run_pipeline.py 的规矩：
  · 每阶段跑完就把结果写进 v5_real.real_pipeline_runs（planned 阶段表都在里面）；进程被杀→ --resume 接着跑；
  · 1_chunks 先建 real_documents_new / real_chunks_new 影子表，灌完向量/FTS 后一个事务里换名，失败不坏旧表；
  · 3_graph 先建 real.kuzu.new，校验过了才换名，失败不坏旧图；
  · 5_meta 写 v5_real.real_meta（data_version / 计数 / built_at）并提交 source_manifest 快照；
  · 日志写 data/real/logs/pipeline_<run_id>.log。
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
for _p in (str(TOOLS), str(ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

os.environ.setdefault("PYTHONIOENCODING", "utf-8")

DATA_DIR = ROOT / "data" / "real"
LOG_DIR = DATA_DIR / "logs"
SNAP = DATA_DIR / "source_manifest.json"
PENDING = DATA_DIR / "source_manifest.pending.json"
REAL_SOURCE = ROOT / "真实数据"
REAL_DB = os.environ.get("V5_REAL_PG_DB", "v5_real")
PY = sys.executable

# ---------------------------------------------------------------- DDL
NON_CHUNK_DDL = """
CREATE TABLE IF NOT EXISTS real_permission_defs (
  perm text PRIMARY KEY, description text NOT NULL
);
CREATE TABLE IF NOT EXISTS real_permission_scopes (
  perm text NOT NULL, scope text NOT NULL, PRIMARY KEY (perm, scope)
);
CREATE TABLE IF NOT EXISTS real_accounts (
  uid text PRIMARY KEY, username text UNIQUE NOT NULL, display_name text NOT NULL,
  dept text, position text, level_band text, is_head boolean DEFAULT false,
  is_supervisor boolean DEFAULT false, governance_roles text, source_doc text,
  status text NOT NULL DEFAULT 'active'
);
CREATE TABLE IF NOT EXISTS real_user_permissions (
  uid text NOT NULL, perm text NOT NULL, granted_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (uid, perm)
);
CREATE TABLE IF NOT EXISTS real_entity_registry (
  id text PRIMARY KEY, type text NOT NULL, name text, source_table text, status text DEFAULT 'confirmed'
);
CREATE TABLE IF NOT EXISTS real_alias_evidence (
  alias text NOT NULL, node_id text NOT NULL, type text, method text NOT NULL,
  evidence text NOT NULL, chunk_id text, PRIMARY KEY (alias, node_id, method, evidence)
);
CREATE TABLE IF NOT EXISTS real_ingest_log (
  run_id text PRIMARY KEY, at timestamptz NOT NULL DEFAULT now(), real_db text,
  docs int, chunks int, vec_ok int, tsv_ok int, sensitive_hits int, note text
);
CREATE TABLE IF NOT EXISTS real_pipeline_runs (
  run_id text PRIMARY KEY, started_at timestamptz, finished_at timestamptz,
  status text, stages jsonb, planned jsonb, ontology_version text, git_commit text
);
CREATE TABLE IF NOT EXISTS real_meta (
  id int PRIMARY KEY DEFAULT 1, data_version text, run_id text, ontology_version text,
  source_count int, chunk_count int, doc_count int, built_at timestamptz
);
CREATE TABLE IF NOT EXISTS real_source_manifest (
  source_file text PRIMARY KEY, sha256 text NOT NULL, size bigint, updated_at timestamptz DEFAULT now()
);
"""

DOCS_NEW_DDL = """
CREATE TABLE real_documents_new (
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
"""

# 多出来的 chunk_type / doc_date / doc_type / candidate_entities 是给共用检索 retrieve_v5 的兼容列
CHUNKS_NEW_DDL = """
CREATE TABLE real_chunks_new (
  chunk_id text PRIMARY KEY,
  doc_id text NOT NULL REFERENCES real_documents_new(doc_id) ON DELETE CASCADE,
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
CREATE INDEX ix_real_chunks_new_doc ON real_chunks_new(doc_id);
CREATE INDEX ix_real_chunks_new_vec ON real_chunks_new USING hnsw (vec vector_cosine_ops);
CREATE INDEX ix_real_chunks_new_tsv ON real_chunks_new USING gin (tsv);
"""


# ---------------------------------------------------------------- 小工具
def _real_pg():
    import psycopg2
    return psycopg2.connect(dbname=REAL_DB, user="postgres", host="127.0.0.1", port=5432)


SUPPORTED_EXTS = (".docx", ".md", ".txt", ".pdf", ".xlsx", ".log", ".yaml", ".yml", ".sql", ".json")


def _files():
    out = []
    for p in REAL_SOURCE.rglob("*"):
        if not p.is_file():
            continue
        if p.name.startswith(("~$", ".")):
            continue
        if p.suffix.lower() not in SUPPORTED_EXTS:
            continue
        out.append(p)
    return sorted(out)


def _md_sections(text: str):
    """按 # 标题切小节，返回 [(heading, body)]；没有标题就整篇一节。"""
    lines = text.splitlines()
    secs, h, buf = [], "", []
    for ln in lines:
        if re.match(r"^#{1,6}\s+", ln) and len(ln) <= 80:
            if "\n".join(buf).strip():
                secs.append((h, "\n".join(buf).strip()))
            h = ln.lstrip("# ").strip()
            buf = []
        else:
            buf.append(ln)
    if "\n".join(buf).strip():
        secs.append((h, "\n".join(buf).strip()))
    if not secs and text.strip():
        secs = [("", text.strip())]
    return secs


def _pdf_text(p: Path) -> str:
    """PDF 抽文本；页面几乎没有文字时走 rapidocr 兜底（标 [第N页 · OCR]）。"""
    import fitz
    try:
        from rapidocr_onnxruntime import RapidOCR
    except Exception:  # noqa: BLE001
        RapidOCR = None
    try:
        import numpy as np
    except Exception:  # noqa: BLE001
        np = None
    doc = fitz.open(p)
    ocr = None
    parts = []
    try:
        for i, pg in enumerate(doc, 1):
            t = pg.get_text() or ""
            if len(t.strip()) < 30 and RapidOCR and np is not None:
                try:
                    if ocr is None:
                        ocr = RapidOCR()
                    pix = pg.get_pixmap(dpi=200)
                    img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
                    if pix.n == 4:
                        img = img[:, :, :3]
                    res, _ = ocr(img)
                    t2 = "\n".join(x[1] for x in res) if res else ""
                    if t2.strip():
                        t = f"[第{i}页 · OCR]\n{t2}"
                except Exception as e:  # noqa: BLE001
                    print(f"  PDF OCR 失败 {p.name} 第{i}页: {str(e)[:80]}")
            if t.strip():
                parts.append(t)
    finally:
        doc.close()
    return "\n".join(parts)


def _xlsx_pieces(p: Path):
    """表格 sheet：每块重复表头，大约 800 字一块。返回 [(heading, text)]。"""
    import openpyxl
    wb = openpyxl.load_workbook(p, read_only=True, data_only=True)
    out = []
    try:
        for ws in wb.worksheets:
            rows = [["" if c is None else str(c) for c in r] for r in ws.iter_rows(values_only=True)]
            rows = [r for r in rows if any(x.strip() for x in r)]
            if not rows:
                continue
            header = " | ".join(rows[0])
            buf, cur = [], len(header)
            for r in rows[1:]:
                line = " | ".join(r)
                if buf and cur + 1 + len(line) > 800:
                    out.append((f"{p.stem} / {ws.title}", "\n".join([header] + buf)))
                    buf, cur = [], len(header)
                buf.append(line)
                cur += len(line) + 1
            if buf:
                out.append((f"{p.stem} / {ws.title}", "\n".join([header] + buf)))
    finally:
        wb.close()
    return out


def _file_chunks(p: Path, rel: str):
    """一份文件 → (chunks=[(chunk_type, heading, text)], chars)。docx 保持原切法不变。"""
    import build_real_pg as BRP
    from real_anonymize import sanitize_text
    ext = p.suffix.lower()
    if ext == ".docx":
        text = sanitize_text(BRP._docx_text(p))
        return [("section", f"real · {rel}", t) for t in BRP._split_text(text)], len(text)
    if ext == ".pdf":
        text = sanitize_text(_pdf_text(p))
        return [("section", p.stem, t) for t in BRP._split_text(text)], len(text)
    if ext == ".xlsx":
        xp = _xlsx_pieces(p)
        xp = [(hd, sanitize_text(t)) for hd, t in xp]
        return [("xlsx_table", hd, t) for hd, t in xp], sum(len(t) for _, t in xp)
    text = p.read_text(encoding="utf-8", errors="ignore")
    text = sanitize_text(text)
    if ext == ".md":
        out = []
        for hd, body in _md_sections(text):
            for t in BRP._split_text(body):
                out.append(("section", hd or p.stem, t))
        return out, len(text)
    ct = "log" if ext == ".log" else "text"
    return [(ct, p.stem, t) for t in BRP._split_text(text)], len(text)


def _sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _git_commit():
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
                              capture_output=True, text=True, timeout=10).stdout.strip()
    except Exception:
        return None


def _ontology_version():
    try:
        return json.load(open(ROOT / "ontology" / "real_ontology.json", encoding="utf-8")).get("ontology_version")
    except Exception:
        return None


def _load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


# ---------------------------------------------------------------- 各阶段
def _entries_now():
    """当前 真实数据/ 下所有 docx 的 sha256 清单。"""
    entries = {}
    for p in _files():
        rel = p.relative_to(REAL_SOURCE).as_posix()
        entries[rel] = {"sha256": _sha256_file(p), "size": p.stat().st_size}
    return entries


def _diff_entries(old: dict, new: dict):
    nw = sorted(k for k in new if k not in old)
    ch = sorted(k for k in new if k in old and old[k].get("sha256") != new[k]["sha256"])
    de = sorted(k for k in old if k not in new)
    return nw, ch, de


def stage_sources(run_id=""):
    """0_sources：真实数据/ docx 的 sha256 清单，和上一版快照比 new/changed/deleted。"""
    entries = _entries_now()
    if not entries:
        raise RuntimeError(f"真实数据目录没有 docx：{REAL_SOURCE}")
    old = (_load_json(SNAP, {}) or {}).get("entries", {})
    new, changed, deleted = _diff_entries(old, entries)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    PENDING.write_text(json.dumps({
        "run_id": run_id, "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "count": len(entries), "entries": entries,
    }, ensure_ascii=False), encoding="utf-8")
    print(f"真实源清单：{len(entries)} 份文件；new={len(new)} changed={len(changed)} deleted={len(deleted)}")
    for k in new[:20]:
        print("  +", k)
    for k in changed[:20]:
        print("  ~", k)
    for k in deleted[:20]:
        print("  -", k)
    return {"count": len(entries), "new": len(new), "changed": len(changed), "deleted": len(deleted)}


def _md5(t: str) -> str:
    return hashlib.md5((t or "").encode("utf-8")).hexdigest()


def stage_chunks(run_id=""):
    """1_chunks：docx → 脱敏 → 切块 → 向量 + FTS → 影子表一个事务换名。

    增量：按上一版源清单的 sha256 差异，只对 new/changed 文档的新块做 bge-m3 编码；
    未变块（chunk_id 和 text 的 md5 都没变）直接复用旧 real_chunks 的向量；deleted 的自动落掉。
    无任何变更 → 整阶段跳过（不加载模型）。
    """
    from psycopg2.extras import execute_values
    import build_real_pg as BRP
    from real_anonymize import sanitize_text

    entries = _entries_now()
    old_snap = (_load_json(SNAP, {}) or {}).get("entries", {})
    nw, ch, de = _diff_entries(old_snap, entries)

    conn = _real_pg()
    try:
        cur = conn.cursor()
        cur.execute("SELECT to_regclass('public.real_chunks'), to_regclass('public.real_documents')")
        _row = cur.fetchone()
        has_chunks = _row[0] is not None
        has_docs = _row[1] is not None
        old_docs = 0
        if has_chunks and has_docs:
            cur.execute("SELECT count(*) FROM real_documents")
            old_docs = cur.fetchone()[0]
        if (has_chunks and has_docs and old_snap and not nw and not ch and not de
                and old_docs == len(entries) and not os.environ.get("V5_REAL_FULL")):
            cur.execute("SELECT count(*) FROM real_chunks")
            ncur = cur.fetchone()[0]
            print(f"增量：源无变更（{len(entries)} 份文件），复用现有 real_chunks（{ncur} 块）/ 向量，跳过重编码")
            return {"docs": len(entries), "chunks": ncur, "reused": "no_change"}

        reuse: dict[str, tuple[str, str]] = {}
        if has_chunks:
            cur.execute("SELECT chunk_id, md5(text), vec::text FROM real_chunks")
            for cid, m, vtxt in cur.fetchall():
                if vtxt:
                    reuse[cid] = (str(m), str(vtxt))
    finally:
        conn.close()

    import jieba
    for w in ("差旅费用管理办法", "费用报销管理办法", "资金支付管理办法", "财务票据及印章管理办法",
              "无据支出审批单", "费用报销单", "会议申请表", "培训通知", "保密确认书", "离职交接单"):
        jieba.add_word(w)
    jieba.initialize()

    files = _files()
    if not files:
        raise RuntimeError(f"真实数据目录没有可处理的文件：{REAL_SOURCE}")
    docs, chunks = [], []
    for p in files:
        rel = p.relative_to(REAL_SOURCE).as_posix()
        raw = p.read_bytes()
        sha = hashlib.sha256(raw).hexdigest()
        doc_id = f"real:{sha[:16]}"
        title = p.stem
        category = BRP._category(rel)
        pieces, nchars = _file_chunks(p, rel)
        if not pieces:
            continue
        docs.append({"doc_id": doc_id, "title": title, "category": category, "source_file": rel,
                     "sha256": sha, "chars": nchars, "chunk_count": len(pieces)})
        for i, (ct, hd, piece) in enumerate(pieces):
            chunks.append({
                "chunk_id": f"{doc_id}#s{i}", "doc_id": doc_id, "title": title, "category": category,
                "source_file": rel, "heading": hd, "seq": i, "text": piece,
                "permission": "real", "dataset": "real",
                "chunk_type": ct, "doc_type": category,
            })
    if not chunks:
        raise RuntimeError("切块结果为空")

    # 决定哪些块要重新编码（其余复用旧向量）
    to_encode, vec_slot = [], {}
    for c in chunks:
        r = reuse.get(c["chunk_id"])
        if r and r[0] == _md5(c["text"]):
            vec_slot[c["chunk_id"]] = ("old", r[1])
        else:
            vec_slot[c["chunk_id"]] = ("new", len(to_encode))
            to_encode.append(c["text"])
    enc = BRP._encode(to_encode) if to_encode else []

    conn = _real_pg()
    try:
        cur = conn.cursor()
        cur.execute(NON_CHUNK_DDL)
        cur.execute("DROP TABLE IF EXISTS real_chunks_new CASCADE")
        cur.execute("DROP TABLE IF EXISTS real_documents_new CASCADE")
        cur.execute(DOCS_NEW_DDL)
        cur.execute(CHUNKS_NEW_DDL)
        for d in docs:
            cur.execute(
                """INSERT INTO real_documents_new (doc_id, title, category, source_file, sha256, chars, chunk_count)
                   VALUES (%(doc_id)s,%(title)s,%(category)s,%(source_file)s,%(sha256)s,%(chars)s,%(chunk_count)s)""",
                d)
        rows = []
        for c in chunks:
            kind, val = vec_slot[c["chunk_id"]]
            if kind == "old":
                vlit = val
            else:
                vlit = "[" + ",".join(f"{x:.6f}" for x in enc[val]) + "]"
            toks = BRP._tokenize(c["text"], jieba)
            rows.append((
                c["chunk_id"], c["doc_id"], c["title"], c["category"], c["source_file"], c["heading"],
                c["seq"], c["text"], c["permission"], c["dataset"], vlit,
                " ".join(toks), len(toks), c["chunk_type"], c["doc_type"],
            ))
        execute_values(cur, """INSERT INTO real_chunks_new
            (chunk_id, doc_id, title, category, source_file, heading, seq, text, permission, dataset,
             vec, tokens, tok_len, chunk_type, doc_type) VALUES %s""", rows, page_size=200)
        cur.execute("UPDATE real_chunks_new SET tsv = to_tsvector('simple', tokens)")
        cur.execute("SELECT count(*), count(vec), count(tsv) FROM real_chunks_new")
        n, nvec, ntsv = cur.fetchone()
        if n != len(chunks) or nvec != n or ntsv != n:
            raise RuntimeError(f"影子表不完整：chunks={n} vec={nvec} tsv={ntsv}（期望 {len(chunks)}）")
        cur.execute("""SELECT count(*) FROM real_chunks_new WHERE
            text ~ '1[3-9][0-9]{9}' OR text ~ '[0-9A-HJ-NPQRTUWXY]{18}'""")
        sensitive = cur.fetchone()[0]
        if sensitive:
            raise RuntimeError(f"脱敏检查命中 {sensitive} 块（不入库）")

        # ---- 原子换表 ----
        cur.execute("DROP TABLE IF EXISTS real_chunks CASCADE")
        cur.execute("DROP TABLE IF EXISTS real_documents CASCADE")
        cur.execute("ALTER TABLE real_documents_new RENAME TO real_documents")
        cur.execute("ALTER TABLE real_chunks_new RENAME TO real_chunks")
        cur.execute("ALTER INDEX ix_real_chunks_new_doc RENAME TO ix_real_chunks_doc")
        cur.execute("ALTER INDEX ix_real_chunks_new_vec RENAME TO ix_real_chunks_vec")
        cur.execute("ALTER INDEX ix_real_chunks_new_tsv RENAME TO ix_real_chunks_tsv")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    print(f"真实块入库（增量）：{len(docs)} 文档 → {len(chunks)} 块；"
          f"复用旧向量 {len(chunks) - len(to_encode)} / 重新编码 {len(to_encode)}；"
          f"文件 new={len(nw)} changed={len(ch)} deleted={len(de)}；脱敏命中 0（影子表换名完成）")
    return {"docs": len(docs), "chunks": len(chunks), "encoded": len(to_encode)}


def stage_org(run_id=""):
    """2_org：从《人员名单》块重建 real_employee/real_department；8 个岗位账号 + data:real 授权。"""
    from experience import real_org
    r1 = real_org.seed_from_docs()
    if r1.get("error"):
        raise RuntimeError(r1["error"])
    r2 = real_org.ensure_accounts()
    print("真实组织：", r1)
    print("真实账号：", r2)
    return {"employees": r1.get("employees"), "departments": r1.get("departments"),
            "representatives": r2.get("representatives")}


def _swap_graph():
    d = ROOT / "v5_export" / "kuzu_real"
    newp = d / "real.kuzu.new"
    old = d / "real.kuzu"
    bak = d / "real.kuzu.old"
    if not newp.exists():
        raise RuntimeError(f"新图没建出来：{newp}")
    for leftover in (bak,):
        if leftover.exists():
            leftover.unlink()
    if old.exists():
        os.replace(old, bak)
    os.replace(newp, old)
    if bak.exists():
        bak.unlink()
    for extra in list(d.glob("real.kuzu.new.wal")) + list(d.glob("real.kuzu.new.wal.*")):
        with contextlib.suppress(Exception):
            extra.unlink()


def stage_graph(run_id=""):
    """3_graph：先建 real.kuzu.new，成功才换名（失败旧图不动），顺带更新 real-v1.0 本体。"""
    env = os.environ.copy()
    env["V5_REAL_GRAPH_PATH"] = "v5_export/kuzu_real/real.kuzu.new"
    env["PYTHONIOENCODING"] = "utf-8"
    p = subprocess.run([PY, "tools/build_real_graph_kuzu.py"], cwd=str(ROOT), env=env,
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900)
    out = (p.stdout or "") + (p.stderr or "")
    print(out.strip())
    if p.returncode != 0:
        raise RuntimeError("build_real_graph_kuzu 失败（旧图未动）：" + out.strip()[-300:])
    _swap_graph()
    print("真实图已换名：v5_export/kuzu_real/real.kuzu")
    return {"graph": "v5_export/kuzu_real/real.kuzu"}


def stage_selfcheck(run_id=""):
    """4_selfcheck：verify_real_landing.py 全项回归（30 项）。"""
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env.pop("V5_REAL_GRAPH_PATH", None)
    p = subprocess.run([PY, "tools/verify_real_landing.py"], cwd=str(ROOT), env=env,
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)
    out = (p.stdout or "") + (p.stderr or "")
    lines = [x for x in out.splitlines() if x.startswith("PASS") or x.startswith("FAIL")
             or "通过" in x or "汇总" in x]
    print("\n".join(lines[-6:]))
    if p.returncode != 0:
        raise RuntimeError("verify_real_landing 未全过：" + "；".join(x for x in lines if x.startswith("FAIL")))
    return {"selfcheck": "ok"}


def stage_meta(run_id=""):
    """5_meta：提交源清单快照 + 写 real_meta / real_source_manifest / real_ingest_log。"""
    pend = _load_json(PENDING, None)
    if not pend:
        raise RuntimeError("没有待提交的源清单（先跑 0_sources）")
    entries = pend.get("entries") or {}
    conn = _real_pg()
    try:
        cur = conn.cursor()
        cur.execute(NON_CHUNK_DDL)
        cur.execute("DELETE FROM real_source_manifest")
        for rel, e in sorted(entries.items()):
            cur.execute("INSERT INTO real_source_manifest (source_file, sha256, size) VALUES (%s,%s,%s)",
                        (rel, e.get("sha256"), e.get("size")))
        cur.execute("SELECT count(*), count(DISTINCT doc_id) FROM real_chunks")
        nchunk, ndoc = cur.fetchone()
        cur.execute("SELECT count(DISTINCT source_file) FROM real_chunks")
        nsrc = cur.fetchone()[0]
        cur.execute("""INSERT INTO real_meta (id, data_version, run_id, ontology_version,
                       source_count, chunk_count, doc_count, built_at)
                       VALUES (1,%s,%s,%s,%s,%s,%s,now())
                       ON CONFLICT (id) DO UPDATE SET data_version=EXCLUDED.data_version, run_id=EXCLUDED.run_id,
                       ontology_version=EXCLUDED.ontology_version, source_count=EXCLUDED.source_count,
                       chunk_count=EXCLUDED.chunk_count, doc_count=EXCLUDED.doc_count, built_at=now()""",
                    (run_id, run_id, _ontology_version(), nsrc, nchunk, ndoc))
        cur.execute("""INSERT INTO real_ingest_log (run_id, real_db, docs, chunks, vec_ok, tsv_ok, sensitive_hits, note)
                       VALUES (%s,%s,%s,%s,%s,%s,0,%s) ON CONFLICT (run_id) DO NOTHING""",
                    (run_id, REAL_DB, ndoc, nchunk, nchunk, nchunk,
                     "真实域管线（run_real_pipeline）"))
        conn.commit()
    finally:
        conn.close()
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    pend["committed_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    SNAP.write_text(json.dumps(pend, ensure_ascii=False, indent=1), encoding="utf-8")
    with contextlib.suppress(FileNotFoundError):
        PENDING.unlink()
    print(f"写 real_meta：data_version={run_id} docs={ndoc} chunks={nchunk} sources={nsrc}")
    return {"data_version": run_id, "chunk_count": nchunk, "doc_count": ndoc}


STAGES = [
    ("0_sources", stage_sources, "真实源清单：真实数据/ 文件 sha256 + new/changed/deleted"),
    ("1_chunks", stage_chunks, "文件→脱敏→切块→向量/FTS→影子表原子换名（多格式，增量）"),
    ("2_org", stage_org, "真实组织 17 人 5 部门 + 8 个岗位账号"),
    ("3_graph", stage_graph, "真实图建 .new → 换名 + 本体 real-v1.0"),
    ("4_selfcheck", stage_selfcheck, "verify_real_landing 30 项回归"),
    ("5_meta", stage_meta, "提交源清单 + 写 real_meta 数据版本"),
]
STAGE_MAP = {k: (k, fn, d) for k, fn, d in STAGES}


# ---------------------------------------------------------------- 运行记录（v5_real.real_pipeline_runs）
def _ensure_run_table(cur):
    cur.execute("""CREATE TABLE IF NOT EXISTS real_pipeline_runs (
        run_id text primary key, started_at timestamptz, finished_at timestamptz,
        status text, stages jsonb, planned jsonb, ontology_version text, git_commit text)""")


def _rec_start(run_id, started, planned):
    try:
        c = _real_pg(); cur = c.cursor()
        _ensure_run_table(cur)
        cur.execute("""INSERT INTO real_pipeline_runs
            (run_id, started_at, status, stages, planned, ontology_version, git_commit)
            VALUES (%s,%s,'running','[]'::jsonb,%s,%s,%s)""",
                    (run_id, started, json.dumps(planned, ensure_ascii=False),
                     _ontology_version(), _git_commit()))
        c.commit(); c.close()
    except Exception as e:
        print("(real_pipeline_runs 没记上 running：%s)" % str(e)[:80])


def _rec_stage(run_id, res):
    try:
        c = _real_pg(); cur = c.cursor()
        cur.execute("""UPDATE real_pipeline_runs
                       SET stages = coalesce(stages, '[]'::jsonb) || %s::jsonb
                       WHERE run_id=%s""",
                    (json.dumps([res], ensure_ascii=False), run_id))
        c.commit(); c.close()
    except Exception as e:
        print("(real_pipeline_runs 没记上阶段 %s：%s)" % (res.get("stage"), str(e)[:80]))


def _rec_finish(run_id, finished, status):
    try:
        c = _real_pg(); cur = c.cursor()
        cur.execute("UPDATE real_pipeline_runs SET finished_at=%s, status=%s WHERE run_id=%s",
                    (finished, status, run_id))
        c.commit(); c.close()
    except Exception as e:
        print("(real_pipeline_runs 没记上收尾：%s)" % str(e)[:80])


def _load_run(run_id=None):
    try:
        c = _real_pg(); cur = c.cursor()
        _ensure_run_table(cur); c.commit()
        if run_id:
            cur.execute("SELECT run_id, planned, stages, status FROM real_pipeline_runs WHERE run_id=%s", (run_id,))
        else:
            cur.execute("""SELECT run_id, planned, stages, status FROM real_pipeline_runs
                           WHERE status IN ('running','failed') ORDER BY started_at DESC LIMIT 1""")
        row = cur.fetchone(); c.close()
        return row
    except Exception as e:
        sys.exit("读 real_pipeline_runs 失败：%s" % str(e)[:120])


def _stages_to_resume(row):
    run_id, planned, stages_json, _status = row
    if not planned:
        planned = [s[0] for s in STAGES]
    done = {x.get("stage") for x in (stages_json or []) if x.get("ok")}
    return run_id, [STAGE_MAP[k] for k in planned if k in STAGE_MAP and k not in done]


def _which_stages(a):
    keys = [s[0] for s in STAGES]
    if a.only:
        want = [x.strip() for x in a.only.split(",") if x.strip()]
        bad = [w for w in want if w not in keys]
        if bad:
            sys.exit(f"未知阶段：{bad}；可选：{keys}")
        return [s for s in STAGES if s[0] in want]
    out = STAGES
    if a.start:
        if a.start not in keys:
            sys.exit(f"未知起始阶段 {a.start}；可选：{keys}")
        out = out[keys.index(a.start):]
    skip = set(x.strip() for x in (a.skip or "").split(",") if x.strip())
    return [s for s in out if s[0] not in skip]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--only", default="")
    ap.add_argument("--start", default="")
    ap.add_argument("--skip", default="")
    ap.add_argument("--continue-on-error", action="store_true")
    ap.add_argument("--resume", nargs="?", const="", default=None)
    ap.add_argument("--full", action="store_true", help="忽略源清单差异，全部重新编码（1_chunks 用）")
    a = ap.parse_args()

    if a.list:
        for k, _fn, d in STAGES:
            print(f"  {k:12s} {d}")
        return 0

    resumed = a.resume is not None
    if resumed:
        row = _load_run(a.resume or None)
        if not row:
            sys.exit("没有可续的真实域管线运行（status=running/failed 的一条都没有）")
        run_id, stages = _stages_to_resume(row)
        if not stages:
            print(f"运行 {run_id} 的计划阶段都已完成，没有要续的。")
            return 0
        log_path = LOG_DIR / f"pipeline_{run_id}.log"
        try:
            c = _real_pg(); cur = c.cursor()
            cur.execute("UPDATE real_pipeline_runs SET status='running', finished_at=NULL WHERE run_id=%s", (run_id,))
            c.commit(); c.close()
        except Exception as e:
            print("(把 run 改回 running 没记上：%s)" % str(e)[:80])
        started = datetime.now().astimezone()
    else:
        stages = _which_stages(a)
        run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
        log_path = LOG_DIR / f"pipeline_{run_id}.log"
        started = datetime.now().astimezone()
        _rec_start(run_id, started, [s[0] for s in stages])

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    os.environ["V5_REAL_PIPELINE_RUN_ID"] = run_id
    if getattr(a, "full", False):
        os.environ["V5_REAL_FULL"] = "1"
    else:
        os.environ.pop("V5_REAL_FULL", None)

    results, failed = [], False
    with open(log_path, "a" if resumed else "w", encoding="utf-8") as log:
        head = (f"== 真实域管线运行 {run_id}{'（续跑）' if resumed else ''} | {len(stages)} 个阶段 ==")
        print(head); log.write(("" if not resumed else "\n") + head + "\n"); log.flush()
        for key, fn, desc in stages:
            t0 = time.time()
            log.write(f"\n===== {key} =====\n"); log.flush()
            print(f"\n[{key}] {desc} …", flush=True)
            buf = io.StringIO()
            ok = True
            err_msg = ""
            try:
                with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                    fn(run_id)
            except Exception as e:  # noqa: BLE001
                ok = False
                err_msg = f"{type(e).__name__}: {str(e)[:300]}"
            out = buf.getvalue()
            log.write(out); log.flush()
            if not ok:
                log.write("FAILED: " + err_msg + "\n"); log.flush()
            dt = round(time.time() - t0, 1)
            tail = "\n".join(x for x in out.strip().splitlines()[-3:] if x)
            res = {"stage": key, "ok": ok, "seconds": dt, "tail": (tail or err_msg)[-300:]}
            results.append(res)
            _rec_stage(run_id, res)
            if out.strip():
                print(out.strip()[-2000:])
            if not ok:
                print(f"    ✗ {dt}s | {err_msg}")
            else:
                print(f"    ✓ {dt}s")
            if not ok:
                failed = True
                if not a.continue_on_error:
                    print("   失败，停在这里（--continue-on-error 可继续，或 --resume 从断点续）")
                    break

    _rec_finish(run_id, datetime.now().astimezone(), "failed" if failed else "ok")
    print(f"\n== 结束：{'failed' if failed else 'ok'} | 日志 {log_path} ==")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

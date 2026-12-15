# -*- coding: utf-8 -*-
"""阶段 2：把 68 张 CSV 导进 PostgreSQL。

依据 data/v5/schema/schema.json：列类型、主键、外键都是上一步推出来的。
建库 → 建表（带主键）→ COPY 数据 → 建索引 → 行数对账。

用法：
    python tools/pg_import.py            # 全量重建
    python tools/pg_import.py --db v5    # 指定库名
"""
import argparse
import csv
import json
import sys
from pathlib import Path

import psycopg2
from psycopg2 import sql

DATA = Path(r"D:\模拟数据\新数据")
ROOT = Path(__file__).resolve().parent.parent
SCHEMA = json.load(open(ROOT / "data" / "v5" / "schema" / "schema.json", encoding="utf-8"))

TYPE_MAP = {
    "int": "numeric",     # 用 numeric 不用 bigint：有的「整数」列里混着 48.0 这种
    "float": "numeric",
    "date": "date",
    "month": "text",      # YYYY-MM 不是合法 date
    "quarter": "text",    # YYYYQn
    "code": "text",
    "enum": "text",
    "text": "text",
    "empty": "text",
    "bool": "text",       # 数据里是 是/否，不是 true/false
}


def connect(dbname):
    return psycopg2.connect(dbname=dbname, user="postgres", host="127.0.0.1")


def ensure_db(dbname):
    c = connect("postgres")
    c.autocommit = True
    cur = c.cursor()
    cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (dbname,))
    if not cur.fetchone():
        cur.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(dbname)))
        print(f"建库 {dbname}")
    else:
        print(f"库 {dbname} 已存在，重建表")
    c.close()


def create_table(cur, tname, table):
    cols = table["columns"]
    defs = []
    for cname, meta in cols.items():
        typ = TYPE_MAP.get(meta["type"], "text")
        defs.append(sql.SQL("{} {}").format(sql.Identifier(cname), sql.SQL(typ)))
    cur.execute(sql.SQL("DROP TABLE IF EXISTS {}").format(sql.Identifier(tname)))
    cur.execute(sql.SQL("CREATE TABLE {} ({})").format(
        sql.Identifier(tname), sql.SQL(", ").join(defs)))
    pk = table.get("pk") or []
    if pk:
        cur.execute(sql.SQL("ALTER TABLE {} ADD PRIMARY KEY ({})").format(
            sql.Identifier(tname), sql.SQL(", ").join(sql.Identifier(c) for c in pk)))


def copy_in(cur, tname, path, cols):
    """COPY 进去；空串转 NULL。"""
    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        # 用 COPY FROM STDIN，手动清洗空串
        import io
        buf = io.StringIO()
        n = 0
        for row in reader:
            vals = []
            for c in cols:
                v = row.get(c)
                if v is None or v.strip() == "":
                    vals.append("\\N")
                else:
                    vals.append(v.replace("\t", " ").replace("\n", " ").replace("\r", " "))
            buf.write("\t".join(vals) + "\n")
            n += 1
        buf.seek(0)
        cur.copy_expert(
            sql.SQL("COPY {} ({}) FROM STDIN WITH (FORMAT text, NULL '\\N')").format(
                sql.Identifier(tname), sql.SQL(", ").join(sql.Identifier(c) for c in cols)
            ).as_string(cur), buf)
        return n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="v5")
    args = ap.parse_args()

    ensure_db(args.db)
    conn = connect(args.db)
    conn.autocommit = False
    cur = conn.cursor()

    ok, bad = [], []
    total = 0
    for tname, table in SCHEMA.items():
        fp = DATA / table["file"]
        if not fp.exists():
            bad.append((tname, "文件不存在", 0, table["rows"]))
            continue
        try:
            create_table(cur, tname, table)
            n = copy_in(cur, tname, fp, list(table["columns"].keys()))
            cur.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(tname)))
            got = cur.fetchone()[0]
            if got != table["rows"]:
                bad.append((tname, f"行数 {got} != 字典 {table['rows']}", got, table["rows"]))
            else:
                ok.append(tname)
                total += got
            conn.commit()
        except Exception as e:
            conn.rollback()
            bad.append((tname, str(e).split("\n")[0][:120], 0, table["rows"]))
            print(f"  [失败] {tname}: {str(e).splitlines()[0][:120]}")

    # 索引：外键列 + 日期/月份列
    print("建索引…")
    n_idx = 0
    for tname, table in SCHEMA.items():
        if tname not in ok:
            continue
        for cname, meta in table["columns"].items():
            need = "fk_candidate" in meta or "fk_declared" in meta or meta["type"] in ("date", "month", "quarter")
            if not need:
                continue
            idx = f"ix_{tname}_{cname}"
            try:
                cur.execute(sql.SQL("CREATE INDEX IF NOT EXISTS {} ON {} ({})").format(
                    sql.Identifier(idx), sql.Identifier(tname), sql.Identifier(cname)))
                n_idx += 1
            except Exception as e:
                conn.rollback()
                print(f"  索引失败 {idx}: {e}")
        conn.commit()

    # 对账表
    cur.execute("DROP TABLE IF EXISTS _ingest_log")
    cur.execute("""CREATE TABLE _ingest_log (
        table_name text primary key, rows_expected int, rows_loaded int,
        pk text, status text)""")
    for tname, table in SCHEMA.items():
        st = "ok" if tname in ok else "fail"
        cur.execute("INSERT INTO _ingest_log VALUES (%s,%s,%s,%s,%s)",
                    (tname, table["rows"], table["rows"] if st == "ok" else 0,
                     ",".join(table.get("pk") or []), st))
    conn.commit()

    conn.close()
    print(f"\n成功 {len(ok)} 张，失败 {len(bad)} 张，共 {total} 行，索引 {n_idx} 个")
    for b in bad:
        print("  失败:", b)


if __name__ == "__main__":
    sys.exit(main())

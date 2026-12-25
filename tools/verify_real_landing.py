# -*- coding: utf-8 -*-
"""真实数据独立落地验收：逐项检测 PG 向量/权限/图谱/本体/检索 与模拟域完全隔离。

用法：
    .venv\\Scripts\\python.exe tools\\verify_real_landing.py
退出码 0 = 全部通过；1 = 有失败项。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))

for line in (ROOT / ".env").read_text(encoding="utf-8-sig").splitlines():
    line = line.strip()
    if line and not line.startswith("#") and "=" in line:
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))

import psycopg2

REAL_LABELS = {"Department", "Position", "Employee", "GovernanceRole",
               "PolicyDocument", "PolicyClause", "ApprovalScenario", "PolicyRule"}
REAL_RELS = {"belongs_to_department", "concurrently_at_department", "reports_to", "holds_position",
             "headed_by", "held_by", "contains_clause", "governed_by", "cites_clause",
             "uses_rule", "derived_from_clause"}

results: list[tuple[bool, str, str]] = []


def check(ok: bool, name: str, detail: str = ""):
    results.append((bool(ok), name, str(detail)))
    print(("PASS" if ok else "FAIL"), "|", name, "|", detail)


def pg(db):
    return psycopg2.connect(dbname=db, user="postgres", host="127.0.0.1")


def check_synthetic():
    conn = pg("v5")
    cur = conn.cursor()
    cur.execute("SELECT count(*), count(*) FILTER (WHERE dataset='synthetic'), count(vec), count(tsv) FROM v5_chunks")
    total, syn, vec_ok, tsv_ok = cur.fetchone()
    check(total == 4145 and syn == 4145, "模拟库 v5：块数与数据域纯净", f"total={total}, synthetic={syn}")
    check(vec_ok == total and tsv_ok == total, "模拟库 v5：向量/FTS 完整", f"vec={vec_ok}, tsv={tsv_ok}")
    cur.execute("SELECT count(*) FROM v5_chunks WHERE source_file LIKE 'real/%' OR doc_id LIKE 'real:%' OR dataset<>'synthetic'")
    check(cur.fetchone()[0] == 0, "模拟库 v5：无任何真实数据块", "")
    cur.execute("SELECT count(*) FROM inbox_items")
    check(cur.fetchone()[0] == 0, "模拟库 v5：inbox 无真实条目", "")
    cur.execute("SELECT count(*) FROM v5_user_permissions WHERE perm='data:real'")
    n_up = cur.fetchone()[0]
    cur.execute("SELECT count(*) FROM v5_permission_defs WHERE perm='data:real'")
    n_def = cur.fetchone()[0]
    cur.execute("SELECT count(*) FROM v5_permission_scopes WHERE perm='data:real'")
    n_sc = cur.fetchone()[0]
    check(n_up == 0 and n_def == 0 and n_sc == 0, "模拟库 v5：权限表无 data:real", f"user={n_up}, def={n_def}, scope={n_sc}")
    cur.execute("SELECT version FROM ontology_version ORDER BY created_at DESC, version DESC LIMIT 1")
    latest_ont = cur.fetchone()[0]
    check(latest_ont == "v1.2", "模拟库 v5：本体版本保持 v1.2", latest_ont)
    cur.execute("SELECT count(*), count(*) FILTER (WHERE type LIKE 'real_%' OR type IN ('Department','Employee','PolicyDocument')) FROM entity_registry")
    reg_total, reg_real = cur.fetchone()
    check(reg_total == 20514 and reg_real == 0, "模拟库 v5：实体注册表无真实域条目", f"total={reg_total}, real={reg_real}")
    conn.close()

    # 模拟图谱
    import kuzu
    db_path = "v5_export/kuzu/v5.kuzu"
    db = kuzu.Database(db_path, read_only=True)
    c = kuzu.Connection(db)
    rows = c.execute("CALL show_tables() RETURN *").get_as_df().to_dict("records")
    nt = {r["name"] for r in rows if r.get("type") == "NODE"}
    rt = {r["name"] for r in rows if r.get("type") == "REL"}
    tn = sum(int(c.execute(f"MATCH (n:`{t}`) RETURN count(n)").get_as_df().iloc[0, 0]) for t in nt)
    tr = sum(int(c.execute(f"MATCH ()-[e:`{t}`]->() RETURN count(e)").get_as_df().iloc[0, 0]) for t in rt)
    check(len(nt) == 40 and len(rt) == 58 and tn == 20514 and tr == 45112,
          "模拟图 v5.kuzu：类型/节点/关系保持基线", f"{len(nt)} 节点类/{len(rt)} 关系类, {tn} 节点/{tr} 关系")
    check(not (nt & REAL_LABELS) and not (rt & REAL_RELS), "模拟图 v5.kuzu：无真实域标签/关系", "")

    # 模拟本体文件
    ont = __import__("json").loads((ROOT / "ontology" / "v5_ontology.json").read_text(encoding="utf-8"))
    check(ont.get("ontology_version") == "v1.2" and len(ont["node_types"]) == 40
          and len(ont["relation_types"]) == 58, "模拟本体文件：保持 40/58 v1.2",
          f"{ont.get('ontology_version')} {len(ont['node_types'])}/{len(ont['relation_types'])}")

    # 模拟检索
    from tools import retrieve_v5 as rv
    hits = rv.search("字节跳动", k=1, role="boss", dataset="synthetic", rerank=False)
    check(len(hits) >= 1 and not str(hits[0].get("source_file", "")).startswith("real/"),
          "模拟检索：正常返回且不含真实数据", hits[0].get("source_file") if hits else "none")


def check_real():
    conn = pg("v5_real")
    cur = conn.cursor()
    cur.execute("SELECT count(*) FROM real_documents")
    ndoc = cur.fetchone()[0]
    cur.execute("SELECT count(*), count(DISTINCT doc_id), count(vec), count(tsv), count(*) FILTER (WHERE dataset='real' AND permission='real') FROM real_chunks")
    nchunk, ndoc_chunk, nvec, ntsv, nperm = cur.fetchone()
    cur.execute("""SELECT count(*) FROM real_documents d
                   WHERE d.chunk_count <> (SELECT count(*) FROM real_chunks c WHERE c.doc_id = d.doc_id)""")
    bad_cnt = cur.fetchone()[0]
    check(ndoc > 0 and ndoc == ndoc_chunk and bad_cnt == 0,
          "真实库 v5_real：文档数与块数自洽", f"docs={ndoc}, chunks={nchunk}, 不一致={bad_cnt}")
    check(nvec == nchunk and ntsv == nchunk, "真实库 v5_real：向量与 FTS 全量", f"vec={nvec}/{nchunk}, tsv={ntsv}/{nchunk}")
    check(nperm == nchunk, "真实库 v5_real：全部 permission=real / dataset=real", f"perm={nperm}/{nchunk}")
    cur.execute("""SELECT count(*) FROM real_chunks WHERE
        text ~ '(蒋兴莉|胡雪爽|杜威豪|余萄|杨林坤|赵嘉鑫|易晨翔|刘伊琳|万睿|夏萍|易倩|吴佳娣|夏明月|张惠颖|苟馨宇|胡强|田绍据)'
        OR text ~ '1[3-9][0-9]{9}' OR text ~ '[0-9A-HJ-NPQRTUWXY]{18}'""")
    check(cur.fetchone()[0] == 0, "真实库 v5_real：脱敏检查无敏感命中", "")
    cur.execute("SELECT count(*) FROM real_accounts")
    nacc = cur.fetchone()[0]
    cur.execute("SELECT count(*) FROM real_user_permissions WHERE perm='data:real'")
    ngrant = cur.fetchone()[0]
    cur.execute("SELECT count(*) FROM real_employee")
    nemp = cur.fetchone()[0]
    check(nacc == 8 and ngrant == 8 and nemp == 17, "真实库 v5_real：8 岗位代表账号 + 17 人组织事实 + 独立权限", f"accounts={nacc}, grants={ngrant}, employees={nemp}")
    cur.execute("SELECT count(*) FROM real_user_permissions WHERE uid IN ('demo_boss','demo_sales','demo_hr','demo_rd','mock_sales')")
    check(cur.fetchone()[0] == 0, "真实库 v5_real：不含任何模拟账号授权", "")
    cur.execute("SELECT count(*) FROM real_entity_registry")
    nreg = cur.fetchone()[0]
    cur.execute("SELECT count(*) FROM real_alias_evidence")
    nali = cur.fetchone()[0]
    cur.execute("SELECT count(*) FROM real_entity_registry WHERE type='PolicyDocument'")
    nreg_doc = cur.fetchone()[0]
    check(nreg >= 70 and nreg_doc == ndoc and nali >= ndoc,
          "真实库 v5_real：独立实体注册表/别名覆盖全部文档",
          f"entities={nreg}, aliases={nali}, registry_docs={nreg_doc}/{ndoc}")
    cur.execute("SELECT version FROM real_ontology_version ORDER BY created_at DESC, version DESC LIMIT 1")
    rv = cur.fetchone()[0]
    check(rv == "real-v1.0", "真实库 v5_real：独立本体版本 real-v1.0", rv)
    conn.close()

    # 真实独立图谱
    import kuzu
    gp = "v5_export/kuzu_real/real.kuzu"
    check((ROOT / gp).exists(), "真实独立图谱文件存在", gp)
    db = kuzu.Database(gp, read_only=True)
    c = kuzu.Connection(db)
    rows = c.execute("CALL show_tables() RETURN *").get_as_df().to_dict("records")
    nt = {r["name"] for r in rows if r.get("type") == "NODE"}
    rt = {r["name"] for r in rows if r.get("type") == "REL"}
    tn = sum(int(c.execute(f"MATCH (n:`{t}`) RETURN count(n)").get_as_df().iloc[0, 0]) for t in nt)
    tr = sum(int(c.execute(f"MATCH ()-[e:`{t}`]->() RETURN count(e)").get_as_df().iloc[0, 0]) for t in rt)
    check(nt == REAL_LABELS and rt == REAL_RELS, "真实独立图：8 节点/11 关系类型齐全", f"{len(nt)}/{len(rt)}")
    check(tn == 57 + ndoc + nchunk and tr >= 215,
          "真实独立图：节点/关系与文档块一致", f"{tn}/{tr}（期望节点 57+{ndoc}+{nchunk}）")
    q = ("MATCH (e:Employee {_key:'REMP-10'})-[:reports_to]->(m:Employee) "
         "RETURN e.display_name AS emp, m.display_name AS manager")
    r = c.execute(q).get_as_df().to_dict("records")
    check(bool(r) and r[0]["manager"] == "杜部长", "真实独立图：余工程师→杜部长", r)
    q = ("MATCH (e:Employee {_key:'REMP-04'})-[:concurrently_at_department]->(d:Department) "
         "RETURN d.name AS dept")
    r = c.execute(q).get_as_df().to_dict("records")
    check(bool(r) and r[0]["dept"] == "人事部", "真实独立图：胡部长兼任人事部", r)
    q = ("MATCH (s:ApprovalScenario {kind:'travel_application'})-[:cites_clause]->(c:PolicyClause) "
         "RETURN count(c) AS n")
    r = int(c.execute(q).get_as_df().iloc[0, 0])
    check(r >= 2, "真实独立图：出差申请→引用条款", f"cites={r}")
    db.close()

    ont = __import__("json").loads((ROOT / "ontology" / "real_ontology.json").read_text(encoding="utf-8"))
    check(ont.get("ontology_version") == "real-v1.0" and ont.get("dataset") == "real"
          and len(ont["node_types"]) == 8 and len(ont["relation_types"]) == 11,
          "真实独立本体文件：8/11 real-v1.0", f"{len(ont['node_types'])}/{len(ont['relation_types'])}")

    # 真实检索 + 权限隔离
    from retrieval import real_v5
    hits = real_v5.search("北京出差住宿标准 员工 住宿费", uid="dev_yu", k=3)
    srcs = [h["source_file"] for h in hits]
    routes = [h.get("routes") for h in hits]
    check(bool(hits) and any("05.差旅费用管理办法" in s for s in srcs),
          "真实检索：dev_yu 命中差旅制度", f"{srcs[:2]} routes={routes[:2]}")
    check(any("vec" in (h.get("routes") or []) for h in hits), "真实检索：向量路生效", "")
    denied = []
    for uid in ("demo_boss", "demo_sales"):
        try:
            real_v5.search("北京出差住宿标准", uid=uid, k=1)
            denied.append(f"{uid}:ALLOWED")
        except PermissionError:
            denied.append(f"{uid}:DENIED")
    check(all(x.endswith(":DENIED") for x in denied), "真实检索：模拟账号被拒绝", denied)
    st = real_v5.stats()
    check(st["chunks"] == nchunk and st["docs"] == ndoc, "真实检索：统计与独立库一致", st)


def main() -> int:
    print("================ 模拟域（v5）检查 ================")
    check_synthetic()
    print("================ 真实域（v5_real）检查 ================")
    check_real()
    fails = [r for r in results if not r[0]]
    print("================ 汇总 ================")
    print(f"通过 {len(results) - len(fails)} / {len(results)}")
    for ok, name, detail in fails:
        print("FAIL:", name, detail)
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(main())

# -*- coding: utf-8 -*-
"""V4 入口管线：raw 进来，一路走到「归并提案」，停在人面前。

不是每一步都做增量。**分流、映射、切块、合并各自只要几秒**，全量重跑比判断「哪份变了」
还快，也更不容易出错。真正贵的是三处，增量只花在这三处：

    OCR      30 秒上下，认字还会错       → 按文件指纹跳过没变的
    LLM 抽取 9 分钟，要花钱               → 按 chunk_id 跳过抽过的
    归并     14 分钟，要花钱              → 关系名集合没变就不跑

前两步的指纹和已抽清单存在 data/v4/pipeline_state.json，
它就是「谁进来过、处理到哪儿」的账本。删了它不会坏，只会全量重跑。

    python src_v4/pipeline.py                  # 有变化就跑，没变化就报一句
    python src_v4/pipeline.py --force          # 全部重来（包括 OCR 和抽取）
    python src_v4/pipeline.py --only-ocr       # 只补 OCR
    python src_v4/pipeline.py --accept         # 归并提案已经看过了，落成本体

归并这一站故意停下：类名是模型归纳的，换一次就可能把已有的边拆成两半，
所以「提案出了 → 人看一眼 → 再 apply」是设计，不是没做完。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(errors="replace")

ROOT = Path(r"E:\项目\1")
PY = str(ROOT.parent.parent / "项目" / ".venv" / "Scripts" / "python.exe")
if not Path(PY).exists():
    PY = sys.executable

V4 = ROOT / "data" / "v4"
RAW = V4 / "raw"
TEXT = V4 / "text"
STATE = V4 / "pipeline_state.json"
SRC = ROOT / "src_v4"

STRUCT = V4 / "triples_struct.jsonl"
GRAPH = V4 / "triples_graph.jsonl"
CHUNKS = V4 / "chunks.jsonl"
# 表格一行一块：进向量库、不进抽取（它的三元组映射阶段已经出过了，
# 再让模型抽一遍等于同一条边做两次，还会多出一个口径）。
CHUNKS_TBL = V4 / "chunks_tables.jsonl"
CHUNKS_VEC = V4 / "chunks_vec.jsonl"
VIS_CHUNKS = V4 / "visibility_chunks.json"
TRIPLES_TEXT = V4 / "triples_text.jsonl"
TRIPLES_ALL = V4 / "triples_all.jsonl"
PROPOSAL = V4 / "merge_proposal_v4.json"
ONTOLOGY = V4 / "ontology_v4.json"
TRIPLES_V1 = V4 / "triples_v1_v4.jsonl"
REGISTRY = V4 / "en_registry_v4.json"
OCR_REPORT = V4 / "ocr_report.json"
VECS = V4 / "v4_vecs.npz"


# ────────────────────────── 账本 ──────────────────────────

def load_state() -> dict:
    if STATE.exists():
        try:
            return json.loads(STATE.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            print("⚠ pipeline_state.json 坏了，当作第一次跑")
    return {"files": {}, "chunks_done": [], "rels_seen": [], "runs": []}


def save_state(s: dict) -> None:
    STATE.write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding="utf-8")


def fingerprint(p: Path) -> dict:
    """大小 + 改动时间 + 内容哈希。

    只看大小和 mtime 会漏：换一份同样大小的文件、或者被 touch 过一遍，
    都判不出来。哈希读全文，这批数据加起来不到 2MB，不心疼。
    """
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for blk in iter(lambda: f.read(1 << 20), b""):
            h.update(blk)
    st = p.stat()
    return {"size": st.st_size, "mtime": int(st.st_mtime), "hash": h.hexdigest()[:16]}


def scan_raw() -> dict[str, dict]:
    out: dict[str, dict] = {}
    if not RAW.exists():
        return out
    for dirpath, _d, names in os.walk(RAW):
        for n in names:
            if n.startswith("~$") or n.startswith("."):
                continue
            p = Path(dirpath) / n
            rel = p.relative_to(RAW).as_posix()
            out[rel] = fingerprint(p)
    return out


# ────────────────────────── 跑子步骤 ──────────────────────────

def run(script: str, *args: str, quiet: bool = False) -> int:
    """script 写相对 ROOT 的路径，比如 src_v4/ingest.py、src_v3/extract_free.py。"""
    p = Path(script)
    if not p.is_absolute():
        p = ROOT / script
    if not p.exists():
        print(f"✗ 找不到 {p}")
        return 2
    cmd = [PY, str(p), *args]
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    mark = time.strftime("%H:%M:%S")
    print(f"\n[{mark}] ▶ {p.name} {' '.join(args)}")
    r = subprocess.run(cmd, cwd=str(ROOT), env=env,
                       capture_output=quiet, text=True, encoding="utf-8", errors="replace")
    out = ((r.stdout or "") + (r.stderr or "")).strip()
    if quiet:
        for line in out.splitlines()[-6:]:
            print("   " + line)
    elif out:
        print(out)
    if r.returncode != 0:
        print(f"✗ {p.name} 退出码 {r.returncode}，后面的步骤不跑了")
    return r.returncode


def chunks_of(path: Path) -> dict[str, dict]:
    """读一遍 chunks.jsonl，按 chunk_id 建索引。"""
    out: dict[str, dict] = {}
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            c = json.loads(line)
        except json.JSONDecodeError:
            continue
        if c.get("chunk_id"):
            out[c["chunk_id"]] = c
    return out


def rel_names(path: Path) -> set[str]:
    if not path.exists():
        return set()
    out: set[str] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        if r.get("rel"):
            out.add(str(r["rel"]).strip())
    return out


# ────────────────────────── 主流程 ──────────────────────────

def main() -> int:
    ap = argparse.ArgumentParser(description="V4 入口管线：raw → 归并提案")
    ap.add_argument("--force", action="store_true", help="全部重来，包括 OCR 和抽取")
    ap.add_argument("--only-ocr", action="store_true", help="只补 OCR（新扫描件到了）")
    ap.add_argument("--no-induce", action="store_true", help="跑到合并就停，不花归并那笔钱")
    ap.add_argument("--graph", action="store_true", help="只重建图，本体不动")
    ap.add_argument("--refreeze", action="store_true",
                    help="整份重新归并（会换类名，图里的边会断，别随手用）")
    # 默认落本体：数据进来就该让本体跟着长，不再靠人记得加一个 --accept。
    # 安全的前提（12-11 定的三条规矩）：
    #   ① 只加不改——induce 带 --freeze，已生效的类名一个字不动，图里的边就不会断；
    #   ② 同名跳过——名字字面相同就不动它；意思像但字不同的不自动合（合错等于串味）；
    #   ③ 迁移单独跑——要把名字从一类挪到另一类，另开一次「重归类 + 重建边」。
    # 想只看不动，用 --no-accept。
    ap.add_argument("--accept", action=argparse.BooleanOptionalAction, default=True,
                    help="落成本体并入图（默认做；--no-accept 只看提案）")
    ap.add_argument("--dry", action="store_true", help="只报要做什么，一个步骤都不跑")
    ap.add_argument("--workers", type=int, default=6, help="抽取并发；网关限流就调小")
    a = ap.parse_args()

    t0 = time.time()
    state = load_state()
    before = scan_raw()
    old = state.get("files", {})

    added = [k for k in before if k not in old]
    changed = [k for k in before if k in old and before[k]["hash"] != old[k]["hash"]]
    removed = [k for k in old if k not in before]
    pdfs_todo = [k for k in added + changed if k.lower().endswith(".pdf")]

    print("=" * 62)
    print(f"raw 里 {len(before)} 个文件｜新增 {len(added)}｜改了 {len(changed)}"
          f"｜已经不在了 {len(removed)}")
    for k in added:
        print(f"  + {k}")
    for k in changed:
        print(f"  ~ {k}")
    for k in removed:
        print(f"  - {k}  （产出不自动删，要清就自己清 parts）")

    nothing_new = not (added or changed) and not a.force
    if nothing_new and not a.accept and not a.only_ocr and not a.graph:
        print("\n没有新文件、也没有改动 → 上游都不用重跑。")
        if PROPOSAL.exists():
            print(f"归并提案在：{PROPOSAL.relative_to(ROOT)}（没变化就不重花那 14 分钟）")
        print("要全部重来加 --force。")
        return 0

    only_ocr = a.only_ocr

    if a.dry:
        cur = chunks_of(CHUNKS)
        done0 = set(state.get("chunks_done", []))
        print("\n（--dry：只报判断，一个步骤都不跑）")
        print(f"  OCR   ：{len(pdfs_todo)} 份要认  {pdfs_todo or ''}")
        print(f"  抽取  ：现有 {len(cur)} 块，其中没抽过 {len(set(cur) - done0)} 块"
              f"（新文件切完还会多出来）")
        print(f"  归并  ：{'提案还没有，要跑' if not PROPOSAL.exists() else '看有没有新关系名'}")
        print(f"  落本体：{'会跑（--accept）' if a.accept else '不会跑（没给 --accept）'}")
        return 0

    # ① 分流：几只文件也要几秒，每次都扫
    if not only_ocr:
        if run("src_v4/ingest.py", "--root", str(RAW)) != 0:
            return 1

        # ② 表格映射（全量，5 秒）
        if run("src_v4/mappers.py", "--all", "--out", str(STRUCT)) != 0:
            return 1

        # ③ 图解析（全量，1 秒）
        if run("src_v4/mermaid_map.py", "--out", str(GRAPH)) != 0:
            return 1

    # ④ OCR：只认变了的那几份 PDF
    if pdfs_todo or a.force:
        if not pdfs_todo:
            print("\n[OCR] --force：所有 PDF 重认")
        else:
            print(f"\n[OCR] 只认这几份：{pdfs_todo}")
        ocr_args = ["--report", str(OCR_REPORT)]
        if pdfs_todo and not a.force:
            ocr_args += ["--only", ",".join(Path(k).name for k in pdfs_todo)]
        if run("src_v4/ocr.py", *ocr_args) != 0:
            return 1
    else:
        print("\n[OCR] 没有新扫描件，跳过")

    if only_ocr:
        for k in before:
            state["files"][k] = before[k]
        save_state(state)
        print(f"\nOCR 补完，用时 {time.time() - t0:.0f}s")
        return 0

    # ⑤ 切块（全量，1 秒）
    if run("src_v4/chunk.py", "--out", str(CHUNKS)) != 0:
        return 1

    # ⑤' 表格切块：一行一块，只给向量库用（抽取还是只读 chunks.jsonl）
    if run("src_v4/chunk_tables.py", "--from", str(STRUCT), "--out", str(CHUNKS_TBL)) != 0:
        return 1

    # ⑥ 抽取：只抽没抽过的块（这一站最贵，9 分钟）
    all_chunks = chunks_of(CHUNKS)
    done = set(state.get("chunks_done", []))
    todo = [c for c in all_chunks if c not in done]
    if a.force:
        todo = list(all_chunks)
    print(f"\n[抽取] 共 {len(all_chunks)} 块，已抽过 {len(done & set(all_chunks))} 块，"
          f"这次要抽 {len(todo)} 块")
    if todo:
        # --force 时不传 --resume：.done 里记着「这块抽过」，传了就会被全部拦掉，
        # 看起来重跑了，其实一条没抽（12-10 --force 真撞过，抽取秒退）。
        ex_args = ["--chunks", str(CHUNKS), "--out", str(TRIPLES_TEXT)]
        if not a.force:
            ex_args.append("--resume")
        rc = run("src_v3/extract_free.py", *ex_args, "--workers", str(a.workers))
        if rc != 0:
            return 1
        # 抽过的块记进账本。**抽 0 条的也要记**——不然下次 --resume 会把它当没跑过，
        # 每轮重跑一遍（12-10 真撞过，白烧 15 个块）
        done |= set(all_chunks)
    else:
        print("       没有新块，跳过")

    # ⑦ 合并（全量，1 秒）
    if run("src_v4/merge.py", "--out", str(TRIPLES_ALL)) != 0:
        return 1

    # ⑦' 向量入库：切块完成就能入，跟归并无关（99 块 7 秒，不值得做增量）
    if todo or a.force:
        rows = []
        for p in (CHUNKS, CHUNKS_TBL):
            if p.exists():
                rows += [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]
        CHUNKS_VEC.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows),
                              encoding="utf-8")
        n_tbl = len(rows) - len(chunks_of(CHUNKS))
        print(f"\n[向量] 编码 {len(rows)} 块（文档 {len(chunks_of(CHUNKS))} + 表格 {n_tbl}）"
              f" → pgvector 表 v4_chunks")
        # 可见性必须按文件来：不指定的话表格那 451 块全落到 --visibility-default，
        # 合同清单就从向量这条路绕过去了。
        # 12-13：默认值从 all 改成 closed。原来新文件漏标就静默全开（12 月那五份
        # 就是这么漏的），漏标应该挡上——挡上会打一行 ⚠，看得见；全开看不见。
        if run("src_v3/vec_build.py", "--chunks", str(CHUNKS_VEC), "--out", str(VECS),
               "--table", "v4_chunks", "--visibility-default", "closed",
               "--visibility-file", str(VIS_CHUNKS)) != 0:
            return 1
    else:
        print("\n[向量] 没有新块，跳过")

    # ⑧ 归并：关系名集合变了才花钱
    now_rels = rel_names(TRIPLES_ALL)
    seen = set(state.get("rels_seen", []))
    new_rels = now_rels - seen
    print(f"\n[归并] 关系名 {len(now_rels)} 个，上次见过 {len(seen)} 个，新的 {len(new_rels)} 个")
    if new_rels:
        print("       新关系名：" + "，".join(sorted(new_rels)[:12])
              + ("…" if len(new_rels) > 12 else ""))
    # --force 不再带着归并一起重来：全量重归每次都换一套类名（12-10 实测
    # 20 个类名换 8 个），图里的边会跟着断。真要整份重归得明说 --refreeze。
    need_induce = bool(new_rels) or not PROPOSAL.exists() or a.refreeze
    if need_induce and not a.no_induce:
        iargs = ["--in", str(TRIPLES_ALL), "--out", str(PROPOSAL)]
        if ONTOLOGY.exists() and not a.refreeze:
            # 有本体就冻结：只归没归过的名字，已生效的类一个字不动
            iargs += ["--freeze", str(ONTOLOGY)]
        if run("src_v3/induce_ontology.py", *iargs) != 0:
            return 1
    elif not need_induce:
        print("       没有新关系名，提案沿用上次的（真要整份重归加 --refreeze）")

    # ⑦'' 候选池：没归并进本体类的名字不丢，列成一张单子放着。
    # 升类门槛是「出现 ≥10 次，且两端类型固定占 80%」——12-11 实测：现有 126 个
    # 未归并名字全部 ≤4 次，够格的一个都没有。门槛降低到 3 次会升 24 个类，
    # 大半是「上限为／邮箱为／增加／减少」这种属性描述，会把本体弄脏。
    if PROPOSAL.exists():
        try:
            pr = json.loads(PROPOSAL.read_text(encoding="utf-8"))
            um = pr.get("unmerged") or []
            if um:
                cand = V4 / "ontology_candidates.md"
                head = ["# 候选池（没归并进本体类的名字）", "",
                        f"共 {len(um)} 个。升类门槛：出现 ≥10 次，且两端类型固定占 80%。",
                        "够格才会自动升类；不到门槛的先挂在这儿，不丢也不当类用。", ""]
                cand.write_text("\n".join(head + [f"- `{u['name']}`　{u.get('why', '')}"
                                                   for u in um]) + "\n", encoding="utf-8")
                print(f"\n[候选池] 未归并 {len(um)} 个 → {cand.name}")
        except Exception as e:
            print(f"\n[候选池] 读提案失败：{type(e).__name__}: {e}")

    # ⑨ 落本体 + 入图（默认做；--no-accept 只看提案）
    if a.accept:
        print("\n[落本体] 提案已确认，开始写 ontology")
        if run("src_v3/apply_ontology.py",
               "--prop", str(PROPOSAL), "--in", str(TRIPLES_ALL),
               "--out-ontology", str(ONTOLOGY), "--out-triples", str(TRIPLES_V1),
               "--registry", str(REGISTRY)) != 0:
            return 1
        # 入图幂等（节点按 key MERGE），重跑不会翻倍，所以跟 accept 一起走
        print("\n[入图] 写 Neo4j（前缀 V4_，不碰 V1-V3）")
        if run("src_v4/build_graph_v4.py") != 0:
            return 1
        # 本体这一轮长没长、长在哪儿，直接从 changelog 最后一行读出来
        try:
            o = json.loads(ONTOLOGY.read_text(encoding="utf-8"))
            print(f"\n[本体] {o.get('version')}　{(o.get('changelog') or [''])[-1]}")
        except Exception:
            pass
    elif a.graph:
        print("\n[入图] 只重建图，本体不动")
        if run("src_v4/build_graph_v4.py") != 0:
            return 1
    elif PROPOSAL.exists():
        print(f"\n停在归并提案（--no-accept）：{PROPOSAL.relative_to(ROOT)}")
        print("看一眼再说。认可就重跑一次，不带 --no-accept 就会落本体。")

    # 记账
    state["files"] = before
    state["chunks_done"] = sorted(done or set(state.get("chunks_done", [])))
    if need_induce and not a.no_induce:
        state["rels_seen"] = sorted(now_rels)
    state.setdefault("runs", []).append({
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "added": added, "changed": changed, "removed": removed,
        "chunks_new": len(todo), "rels_new": len(new_rels),
        "induce": bool(need_induce and not a.no_induce), "accept": a.accept,
    })
    state["runs"] = state["runs"][-50:]
    save_state(state)

    print(f"\n用时 {time.time() - t0:.0f}s｜账本 {STATE.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

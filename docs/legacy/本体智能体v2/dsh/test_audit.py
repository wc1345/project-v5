# -*- coding: utf-8 -*-
"""test_audit.py — 运行时治理冒烟：问答审计日志 + /health 扩展字段。

验收点：
  1. log_ask 返回 16 位 request_id，并按天写入 JSONL；
  2. 落盘字段齐全、中文未乱码、工具轨迹与文档引用计数正确、不记答案正文；
  3. KG_AUDIT=0 时不新增文件/行；
  4. /health 稳定返回 status/objects/relations 与新增键（docs/vectors 允许 null）。

用法：..\\ai企业\\.venv\\Scripts\\python.exe dsh\\test_audit.py
"""
import json
import os
import shutil
import sys
import tempfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("KG_DB", str(ROOT / "data" / "db" / "ai_company_v2.db"))
os.environ["KG_LLM_ENABLED"] = "0"

from dsh import kg_audit, main                 # noqa: E402

PASS, FAIL = "✅", "❌"
results = []


def check(name, ok, detail=""):
    results.append((name, ok, detail))
    print(f"  {PASS if ok else FAIL} {name}" + ("" if ok else f"   ← {detail}"))


# 假的问答结果：覆盖 route / trace / evidence / elapsed_ms
OUT = {
    "answer": "Q3 营收 1,234.5 万元，口径见《销售制度》第三章。",
    "success": True,
    "refused": False,
    "denied": False,
    "confidence": 0.9,
    "answer_source": "tools",
    "entry": "agent",
    "evidence": [
        {"type": "doc", "id": "DOC-SALES-0001", "name": "销售制度"},
        {"type": "doc", "doc_id": "DOC-SALES-0002"},
        {"type": "object", "id": "CUST-001", "name": "字节跳动"},
    ],
    "route": {"mode": "agent", "plan": "text_docs"},
    "trace": [
        {"step": 1, "tool": "kg_text_search", "args": {"query": "Q3 营收"},
         "rows": 5, "ms": 12, "ok": True},
        {"step": 2, "tool": "kg_cite", "args": {"chunk_ids": [1, 2]},
         "rows": 3, "ms": 4, "ok": True},
    ],
    "steps": 2,
    "elapsed_ms": 321,
}
USER = {"username": "boss", "role": "boss", "name": "老板", "token": "不应落盘的 token"}

_ORIG = {k: os.environ.get(k) for k in ("KG_AUDIT", "KG_AUDIT_DIR")}
tmpdir = tempfile.mkdtemp(prefix="kg_audit_")
try:
    os.environ["KG_AUDIT_DIR"] = tmpdir
    os.environ.pop("KG_AUDIT", None)

    print("\n=== 1. 审计写入 ===")
    rid = kg_audit.log_ask(USER, "boss", "Q3 营收多少？", OUT)
    check("返回 16 位 request_id", isinstance(rid, str) and len(rid) == 16
          and all(c in "0123456789abcdef" for c in rid), str(rid))

    day_file = Path(tmpdir) / f"{date.today().isoformat()}.jsonl"
    check("当天 jsonl 已生成", day_file.exists(), str(day_file))
    lines = day_file.read_text(encoding="utf-8").splitlines() if day_file.exists() else []
    check("只有 1 行", len(lines) == 1, f"{len(lines)} 行")

    rec = json.loads(lines[0]) if lines else {}
    need = {"request_id", "ts", "user", "role", "question", "entry", "plan",
            "answer_source", "steps", "tools", "refused", "denied",
            "confidence", "citations", "latency_ms", "answer_chars"}
    check("字段齐全", need <= set(rec), f"缺 {sorted(need - set(rec))}")
    check("request_id 与返回值一致", rec.get("request_id") == rid, str(rec.get("request_id")))
    check("中文未乱码", rec.get("question") == "Q3 营收多少？",
          repr(rec.get("question")))
    check("用户含中文名且不含 token",
          rec.get("user") == {"username": "boss", "role": "boss", "name": "老板"},
          str(rec.get("user")))
    check("plan 取 route.plan", rec.get("plan") == "text_docs", str(rec.get("plan")))
    check("steps 正确", rec.get("steps") == 2, str(rec.get("steps")))
    check("tools 数量正确且字段齐",
          isinstance(rec.get("tools"), list) and len(rec["tools"]) == 2
          and all({"tool", "rows", "ok", "ms"} <= set(t) for t in rec["tools"]),
          str(rec.get("tools")))
    check("citations 计数正确（DOC-* / doc_id 共 2）", rec.get("citations") == 2,
          str(rec.get("citations")))
    check("latency_ms 回落到 elapsed_ms", rec.get("latency_ms") == 321,
          str(rec.get("latency_ms")))
    check("answer_chars 只记长度", rec.get("answer_chars") == len(OUT["answer"]),
          str(rec.get("answer_chars")))
    raw = lines[0] if lines else ""
    check("不落答案正文", "口径见" not in raw, raw[:80])

    print("\n=== 2. KG_AUDIT=0 关闭 ===")
    before_files = sorted(p.name for p in Path(tmpdir).iterdir())
    os.environ["KG_AUDIT"] = "0"
    check("audit_enabled 为 False", kg_audit.audit_enabled() is False)
    rid2 = kg_audit.log_ask(USER, "boss", "关掉后的问题", OUT)
    after_files = sorted(p.name for p in Path(tmpdir).iterdir())
    lines2 = day_file.read_text(encoding="utf-8").splitlines() if day_file.exists() else []
    check("关闭后不新增文件", before_files == after_files, f"{before_files} → {after_files}")
    check("关闭后不新增行", len(lines2) == len(lines), f"{len(lines)} → {len(lines2)}")
    check("关闭后仍返回 request_id", isinstance(rid2, str) and len(rid2) == 16, str(rid2))

    print("\n=== 3. /health 扩展字段 ===")
    h = main.health()
    check("status=ok", h.get("status") == "ok", str(h.get("status")))
    check("objects > 0", (h.get("objects") or 0) > 0, str(h.get("objects")))
    check("relations > 0", (h.get("relations") or 0) > 0, str(h.get("relations")))
    for key in ("docs", "chunks", "vectors", "ontology_version",
                "agent", "llm_synth", "embed_model"):
        check(f"包含 {key}", key in h, str(sorted(h.keys())))
    check("docs/chunks 为数字或 null",
          all(h.get(k) is None or isinstance(h.get(k), int) for k in ("docs", "chunks")),
          f"docs={h.get('docs')} chunks={h.get('chunks')}")
    check("vectors 为数字或 null",
          h.get("vectors") is None or isinstance(h.get("vectors"), int),
          str(h.get("vectors")))
    check("ontology_version 非空", bool(h.get("ontology_version")),
          str(h.get("ontology_version")))
    # .env 统一加载后，/health 应该能反映配置（原先只有 kg_llm/kg_embed 自己解析）
    check("embed_model 反映 .env（不再恒为 null）",
          h.get("embed_model") == (os.environ.get("EMBED_MODEL") or None),
          f"health={h.get('embed_model')} env={os.environ.get('EMBED_MODEL')}")
    print(f"     health = {json.dumps(h, ensure_ascii=False)}")
finally:
    # 恢复环境变量，避免污染其它测试
    for k, v in _ORIG.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    shutil.rmtree(tmpdir, ignore_errors=True)

passed = sum(1 for _, ok, _ in results if ok)
print(f"\n结果：{passed}/{len(results)} 通过")
sys.exit(0 if passed == len(results) else 1)

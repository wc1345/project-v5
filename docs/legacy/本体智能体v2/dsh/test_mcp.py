# -*- coding: utf-8 -*-
"""test_mcp.py — MCP stdio 工具集契约：协议协商 / 工具清单 / 角色固定 / 审计。

覆盖三层：
  1) 协议：initialize 版本协商、tools/list、未知方法错误码；
  2) 工具：tools/call 的 content+structuredContent、枚举过滤在 MCP 侧生效；
  3) 加固：KG_MCP_ROLE 固定角色（tools/list 去掉 role、调用忽略客户端 role）与 tools/call 审计。

最后再起一次真实子进程（python -m dsh.kg_mcp）验 stdin/stdout 往返。
"""
import io
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("KG_DB", str(ROOT / "data" / "db" / "ai_company_v2.db"))
os.environ["KG_LLM_ENABLED"] = "0"
os.environ["KG_AUDIT"] = "1"
_AUDIT_DIR = tempfile.mkdtemp(prefix="kg_mcp_audit_")
os.environ["KG_AUDIT_DIR"] = _AUDIT_DIR
os.environ.pop("KG_MCP_ROLE", None)

import dsh.kg_mcp as mcp  # noqa: E402

PASS, FAIL = "✅", "❌"
results = []


def check(name, ok, detail=""):
    results.append((name, ok))
    print(f"  {PASS if ok else FAIL} {name}" + ("" if ok else f"   ← {detail}"))


def rpc(req: dict):
    """进程内调用协议处理器，抓 stdout 里的最后一条响应。"""
    buf = io.StringIO()
    old = sys.stdout
    sys.stdout = buf
    try:
        mcp.handle(req)
    finally:
        sys.stdout = old
    lines = [ln for ln in buf.getvalue().splitlines() if ln.strip()]
    return json.loads(lines[-1]) if lines else None


def call_tool(name, args):
    return rpc({"jsonrpc": "2.0", "id": 9, "method": "tools/call",
                "params": {"name": name, "arguments": args}})


print("\n=== 1. 协议 ===")
r = rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                    "clientInfo": {"name": "test", "version": "1"}}})
check("initialize 回显客户端协议版本",
      r["result"]["protocolVersion"] == "2025-06-18", str(r)[:120])
r = rpc({"jsonrpc": "2.0", "id": 2, "method": "initialize",
         "params": {"protocolVersion": "2099-01-01"}})
check("未知协议版本回落到最新支持版本",
      r["result"]["protocolVersion"] == mcp.PROTOCOL, str(r)[:120])
r = rpc({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
tools = r["result"]["tools"]
check("tools/list 返回 8 个工具", len(tools) == 8, str(len(tools)))
check("工具清单含 kg_enumerate 且声明 filters",
      any(t["name"] == "kg_enumerate" and "filters" in t["inputSchema"]["properties"]
          for t in tools))
r = rpc({"jsonrpc": "2.0", "id": 4, "method": "nope"})
check("未知方法返回 -32601", (r.get("error") or {}).get("code") == -32601, str(r)[:120])

print("\n=== 2. 工具调用 ===")
r = call_tool("kg_enumerate", {"role": "sales", "object_type": "contract",
                               "filters": [{"field": "cont_type", "op": "eq",
                                            "value": "试用合同"}], "limit": 3})
sc = r["result"].get("structuredContent") or {}
check("tools/call 同时返回 content 与 structuredContent",
      bool(r["result"].get("content")) and bool(sc), str(r)[:120])
check("content 文本是合法 JSON",
      json.loads(r["result"]["content"][0]["text"]).get("count") == sc.get("count"))
check("MCP 侧枚举过滤生效（试用合同 61 个）", sc.get("count") == 61, str(sc)[:120])
check("isError=false", r["result"].get("isError") is False)
r = call_tool("kg_search", {"role": "sales", "object_type": "contract",
                            "keyword": "HT-0001", "limit": 2})
items = (r["result"].get("structuredContent") or {}).get("items") or []
check("按对象编码检索命中", bool(items) and items[0].get("id") == "HT-0001",
      str(items)[:120])
r = call_tool("kg_search", {"object_type": "contract", "keyword": "HT-0001"})
check("缺 role 时拒绝并提示 KG_MCP_ROLE",
      r["result"].get("isError") is True
      and "KG_MCP_ROLE" in r["result"]["content"][0]["text"], str(r)[:160])

print("\n=== 3. 角色固定与审计 ===")
os.environ["KG_MCP_ROLE"] = "sales"
try:
    r = rpc({"jsonrpc": "2.0", "id": 5, "method": "tools/list"})
    t = next(x for x in r["result"]["tools"] if x["name"] == "kg_search")
    check("固定角色后 tools/list 去掉 role 参数",
          "role" not in t["inputSchema"]["properties"]
          and "role" not in t["inputSchema"]["required"], str(t["inputSchema"])[:120])
    r = call_tool("kg_enumerate", {"object_type": "contract",
                                   "filters": [{"field": "cont_type", "op": "eq",
                                                "value": "试用合同"}], "limit": 3})
    check("固定角色后免传 role 仍可调用",
          (r["result"].get("structuredContent") or {}).get("count") == 61, str(r)[:120])
    # 客户端硬传 boss，也必须被固定角色覆盖：sales 问薪资应当被拒
    r = call_tool("kg_answer", {"role": "boss", "question": "员工薪资"})
    sc = r["result"].get("structuredContent") or {}
    check("客户端传入的 role 被固定角色覆盖",
          bool(sc.get("denied")) or "无权" in (sc.get("answer") or ""), str(sc)[:160])
finally:
    os.environ.pop("KG_MCP_ROLE", None)

log_path = Path(_AUDIT_DIR) / f"{__import__('datetime').date.today().isoformat()}.jsonl"
recs = []
if log_path.exists():
    recs = [json.loads(x) for x in log_path.read_text(encoding="utf-8").splitlines() if x.strip()]
check("tools/call 写入审计（entry=mcp）",
      bool(recs) and all(x.get("entry") == "mcp" for x in recs), str(log_path))
check("审计带 tool/role/rows/耗时",
      bool(recs) and {"tool", "role", "rows", "latency_ms"} <= set(recs[0]),
      str(recs[:1])[:160])
check("审计不记录参数原文（无薪资字样）",
      all("薪资" not in json.dumps(x, ensure_ascii=False) for x in recs),
      str(recs[:1])[:160])

print("\n=== 4. 真实 stdio 子进程 ===")
env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8", KG_MCP_ROLE="sales")
reqs = "\n".join([
    json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2025-03-26"}}),
    json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
]) + "\n"
try:
    p = subprocess.run([sys.executable, "-m", "dsh.kg_mcp"], cwd=str(ROOT), env=env,
                       input=reqs, capture_output=True, text=True,
                       encoding="utf-8", timeout=120)
    outs = [json.loads(x) for x in (p.stdout or "").splitlines() if x.strip()]
    check("子进程退出码 0", p.returncode == 0, (p.stderr or "")[-200:])
    check("子进程往返 initialize + tools/list",
          len(outs) == 2 and outs[0]["result"]["protocolVersion"] == "2025-03-26"
          and len(outs[1]["result"]["tools"]) == 8, str(outs)[:160])
except subprocess.TimeoutExpired:
    check("子进程往返 initialize + tools/list", False, "timeout")

print("\n=== 5. 启动器（任意 cwd）===")
launcher = ROOT / "tools" / "mcp_server.py"
env2 = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
env2.pop("PYTHONPATH", None)          # 证明不依赖 PYTHONPATH
env2["KG_MCP_ROLE"] = "sales"
try:
    p = subprocess.run([sys.executable, str(launcher)], cwd=str(ROOT.parent), env=env2,
                       input=reqs, capture_output=True, text=True,
                       encoding="utf-8", timeout=120)
    outs = [json.loads(x) for x in (p.stdout or "").splitlines() if x.strip()]
    check("启动器在项目上级目录也能启动（不依赖 cwd/PYTHONPATH）",
          p.returncode == 0 and len(outs) == 2
          and len(outs[1]["result"]["tools"]) == 8,
          (p.stderr or "")[-160:])
except subprocess.TimeoutExpired:
    check("启动器在项目上级目录也能启动（不依赖 cwd/PYTHONPATH）", False, "timeout")

passed = sum(1 for _, ok in results if ok)
print(f"\n结果：{passed}/{len(results)} 通过")
sys.exit(0 if passed == len(results) else 1)

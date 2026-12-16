"""V4 本地前端：一个页面，问问题 + 看知识图谱。

为什么用标准库不用 Flask/FastAPI
--------------------------------
这个 venv 里没有 flask 和 fastapi（uvicorn 是 mcp 带进来的）。给老师演示要的是
「双击就能起」，不是「先装三个包」。标准库的 http.server 够用了——三个路由，
没有中间件，没有模板。

身份
----
前端选一个名字，后端把它映射成角色，再带着 X-Role 去问 MCP。
前端永远不直接碰 MCP 服务，也不碰 roles_v4.json——身份只能从这边给。
demo 没有密码，等于「谁都能选陈屿」，这一点写在页面上，不藏着。

两个接口
--------
POST /api/ask     {"role": "陈屿", "q": "..."}  → agent 的答案
GET  /api/graph   ?name=齐鲁重装&role=陈屿&depth=2 → 子图（节点+边）
GET  /            页面
"""
import json
import os
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import kg_v4                    # noqa: E402

# agent 默认走 LangChain 版（lc_agent），和手写版同一套接口（ask/render）。
# 出问题时 V4_AGENT=hand 切回手写版做兜底——手写版一行没动，永远能退回去。
if os.environ.get("V4_AGENT", "lc").lower() in ("hand", "written"):
    import agent_v4             # noqa: E402
    AGENT_NAME = "手写版"
else:
    import lc_agent as agent_v4  # noqa: E402
    AGENT_NAME = "LangChain 版"

WEB_DIR = HERE / "web"
INDEX = WEB_DIR / "index.html"
ROLES_PATH = HERE / "roles_v4.json"


def load_roles() -> dict:
    return {k: v for k, v in json.loads(ROLES_PATH.read_text(encoding="utf-8")).items()
            if not k.startswith("_")}


def tags_of(role: str) -> list[str]:
    return (load_roles().get(role) or {}).get("visibility") or ["all"]


def subgraph(name: str, role: str, depth: int = 2, limit: int = 80) -> dict:
    """以 name 为中心的子图。

    可见性两条规矩跟图查询一致：节点是并集（任何一份看得到的材料提到它，名字就可见），
    边是单来源（一条边只按它自己那份材料定）。所以这里节点和边各判一次——
    只判节点会让「两个都看得见的实体之间那条看不见的边」漏出去。
    """
    tags = tags_of(role)
    depth = max(1, min(int(depth or 2), 3))
    with kg_v4._driver().session() as s:
        # 不返回 p（Path 经 .data() 会变成 list，.nodes 就没了），拆成 nodes/relationships
        # 两个列表，这样还能拿到关系两端的名字。
        res = s.run(f"""
            MATCH (c) WHERE any(l IN labels(c) WHERE l STARTS WITH 'V4_')
              AND c.name CONTAINS $name
              AND any(t IN coalesce(c.visibility, ['all']) WHERE t IN $tags)
            WITH c LIMIT 3
            MATCH p = (c)-[*1..{depth}]-(m)
            WHERE all(x IN nodes(p) WHERE any(t IN coalesce(x.visibility, ['all']) WHERE t IN $tags))
              AND all(r IN relationships(p) WHERE any(t IN coalesce(r.visibility, ['all']) WHERE t IN $tags))
            RETURN nodes(p) AS ns, relationships(p) AS rs
            LIMIT $limit
        """, name=name, tags=tags, limit=limit)

        nodes: dict[str, dict] = {}
        edges: dict[str, dict] = {}
        for rec in res:
            for n in rec["ns"]:
                nid = n.get("name") or str(n.element_id)
                if nid in nodes:
                    continue
                lab = next((l.replace("V4_", "") for l in n.labels if l.startswith("V4_")), "?")
                nodes[nid] = {"id": nid, "label": nid, "group": lab}
            for r in rec["rs"]:
                # Relationship 的 start_node/end_node 只在没转成 dict 时可用
                a = r.start_node.get("name") or str(r.start_node.element_id)
                b = r.end_node.get("name") or str(r.end_node.element_id)
                if a not in nodes or b not in nodes:
                    continue
                rel = r.get("raw_rel") or r.type
                eid = f"{a}|{rel}|{b}"
                edges[eid] = {"id": eid, "from": a, "to": b, "label": rel}

    return {"role": role, "center": name, "visible_tags": tags,
            "n_nodes": len(nodes), "n_edges": len(edges),
            "nodes": list(nodes.values()), "edges": list(edges.values()),
            "note": (f"{len(nodes)} 个节点、{len(edges)} 条边（{depth} 跳内，按你的可见范围过滤过）。"
                     if nodes else "没找到这个实体，或者它不在你的可见范围里。")}


class Handler(BaseHTTPRequestHandler):
    server_version = "V4Web/0.1"

    def log_message(self, fmt, *a):        # 别把每个请求都打到控制台
        pass

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code: int = 200) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def do_GET(self) -> None:
        u = urllib.parse.urlparse(self.path)
        if u.path in ("/", "/index.html"):
            if not INDEX.exists():
                self._send(500, b"index.html missing", "text/plain")
                return
            self._send(200, INDEX.read_bytes(), "text/html; charset=utf-8")
            return
        # 静态文件（vis-network.min.js）。之前漏了这条，页面引的脚本是 404，
        # 图那块容器一直是空的——但控制台不报错，看着就像"没做"。
        if u.path.endswith((".js", ".css")):
            f = (WEB_DIR / u.path.lstrip("/")).resolve()
            if WEB_DIR.resolve() in f.parents and f.is_file():
                ct = "application/javascript" if f.suffix == ".js" else "text/css"
                self._send(200, f.read_bytes(), ct + "; charset=utf-8")
                return
            self._send(404, b"not found", "text/plain")
            return
        if u.path == "/api/ask_stream":
            q = urllib.parse.parse_qs(u.query)
            name = (q.get("role") or [""])[0]
            question = (q.get("q") or [""])[0].strip()
            if name not in load_roles():
                self._json({"error": f"没有这个角色：{name}"}, 400)
                return
            if not question:
                self._json({"error": "问题不能为空"}, 400)
                return
            # SSE。总时长不变，但每一步先推出去，人能看到它在查什么。
            released = False             # 客户端断开后别再白推
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()

            def push(obj) -> None:
                nonlocal released
                if released:
                    return
                try:
                    self.wfile.write(("data: " + json.dumps(obj, ensure_ascii=False) + chr(10) + chr(10)).encode())
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    released = True

            try:
                agent_v4.ask(name, question, verbose=False, on_step=push)
            except SystemExit as e:
                push({"type": "error", "msg": str(e)})
            except Exception as e:
                push({"type": "error", "msg": f"{type(e).__name__}: {e}"})
            finally:
                push({"type": "done"})
            return
        if u.path == "/api/graph":
            q = urllib.parse.parse_qs(u.query)
            name = (q.get("name") or [""])[0].strip()
            role = (q.get("role") or ["陈屿"])[0]
            depth = (q.get("depth") or ["2"])[0]
            if not name:
                self._json({"error": "要给 name"}, 400)
                return
            if role not in load_roles():
                self._json({"error": f"没有这个角色：{role}"}, 400)
                return
            try:
                self._json(subgraph(name, role, int(depth)))
            except Exception as e:
                self._json({"error": f"{type(e).__name__}: {e}"}, 500)
            return
        if u.path == "/api/roles":
            self._json({k: {"title": v.get("title", "")} for k, v in load_roles().items()})
            return
        self._send(404, b"not found", "text/plain")

    def do_POST(self) -> None:
        u = urllib.parse.urlparse(self.path)
        if u.path != "/api/ask":
            self._send(404, b"not found", "text/plain")
            return
        n = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            self._json({"error": "请求体不是 JSON"}, 400)
            return
        role = str(body.get("role") or "").strip()
        q = str(body.get("q") or "").strip()
        if role not in load_roles():
            self._json({"error": f"没有这个角色：{role}"}, 400)
            return
        if not q:
            self._json({"error": "问题不能为空"}, 400)
            return
        try:
            r = agent_v4.ask(role, q, verbose=False)
        except SystemExit as e:
            self._json({"error": str(e)}, 503)
            return
        except Exception as e:
            self._json({"error": f"{type(e).__name__}: {e}"}, 500)
            return
        self._json(r)


def main() -> int:
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=5000)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--open", action="store_true", help="起来之后自动开浏览器")
    args = ap.parse_args()

    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    url = f"http://{args.host}:{args.port}/"
    print(f"V4 前端在 {url}")
    print(f"角色：{'、'.join(load_roles())}")
    print("（Ctrl+C 停）")
    if args.open:
        import webbrowser
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n停了。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

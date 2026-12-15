# -*- coding: utf-8 -*-
"""本地看图 / 查图的小服务（模仿 Neo4j Browser 的交互）。

    python tools/graph_view.py        → http://127.0.0.1:8770

接口：
    GET /                     页面
    GET /api/neighbors?q=&depth=   取一个实体的邻域
    GET /api/expand?label=&key=    展开某个节点的 1 跳邻居（双击用）
    GET /api/cypher?q=             直接跑 Cypher，返回表格
    GET /api/stats
只读打开图文件，不写。
"""
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import kuzu

ROOT = Path(__file__).resolve().parent.parent
GRAPH = Path(r"E:\v5_graph\v5.kuzu")
WEB = ROOT / "tools" / "graph_web"
VIS = ROOT / "src_v4" / "web" / "vis-network.min.js"

MAX_NODES = 700

db = kuzu.Database(str(GRAPH), read_only=True)
conn = kuzu.Connection(db)

LABEL_NAMED = {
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

IDX = {}       # key -> (label, name, props)
REL = []       # (rel, from_label, to_label)


def load_index():
    r = conn.execute("CALL show_tables() RETURN *")
    tables = []
    while r.has_next():
        row = r.get_next()
        tables.append((row[1], row[2]))
    node_labels = [n for n, t in tables if t != "REL"]
    rel_names = [n for n, t in tables if t == "REL"]

    for label in node_labels:
        info = conn.execute(f"CALL table_info('{label}') RETURN *")
        cols = []
        while info.has_next():
            cols.append(info.get_next()[1])
        cols = [c for c in cols if c != "_key"]
        disp = [c for c in ("name", "display", "title", "level_name", "model_name", "cluster_id",
                            "project_id", "contract_id", "order_id", "invoice_id", "task_id",
                            "employee_id", "customer_id", "tenant_id", "failure_id", "app_id")
                if c in cols]
        col_sql = ", ".join(["n.`_key`"] + [f"n.`{c}`" for c in disp[:6]])
        res = conn.execute(f"MATCH (n:`{label}`) RETURN {col_sql}")
        while res.has_next():
            row = res.get_next()
            key = row[0]
            name = next((str(v) for v in row[1:] if v), key)
            props = {c: ("" if row[i + 1] is None else str(row[i + 1])) for i, c in enumerate(disp[:6])}
            IDX[key] = (label, name, props)

    for rel in rel_names:
        info = conn.execute(f"CALL show_connection('{rel}') RETURN *")
        while info.has_next():
            row = info.get_next()
            if len(row) >= 2:
                REL.append((rel, row[0], row[1]))
    print(f"索引 {len(IDX)} 节点 / {len(REL)} 种关系", flush=True)


_ncache = {}


def neighbors_of(label, key):
    ck = (label, key)
    if ck in _ncache:
        return _ncache[ck]
    out = []
    for rel, f_label, t_label in REL:
        if f_label == label:
            try:
                r = conn.execute(f"MATCH (a:`{label}` {{`_key`: $k}})-[e:`{rel}`]->(b:`{t_label}`) RETURN b.`_key`",
                                 {"k": key})
                while r.has_next():
                    out.append((rel, t_label, r.get_next()[0], "out"))
            except Exception:
                pass
        if t_label == label:
            try:
                r = conn.execute(f"MATCH (a:`{f_label}`)-[e:`{rel}`]->(b:`{label}` {{`_key`: $k}}) RETURN a.`_key`",
                                 {"k": key})
                while r.has_next():
                    out.append((rel, f_label, r.get_next()[0], "in"))
            except Exception:
                pass
    _ncache[ck] = out
    return out


def node_payload(key, root=False):
    lb, name, props = IDX.get(key, ("?", key, {}))
    return {"id": key, "label": lb, "label_name": LABEL_NAMED.get(lb, lb),
            "name": name, "key": key, "root": root, "props": props}


def resolve(q):
    if q in IDX:
        return IDX[q][0], q
    low = q.lower()
    for key, (label, name, props) in IDX.items():
        if name and name.lower() == low:
            return label, key
    for key, (label, name, props) in IDX.items():
        if name and low in name.lower():
            return label, key
    if low in IDX:
        return IDX[low][0], low
    return None, None


def subgraph(q, depth):
    label, key = resolve(q)
    if not label:
        return {"error": f"图里没有 {q!r}"}
    seen = {key}
    frontier = [(label, key)]
    edges = []
    truncated = False
    for _ in range(depth):
        nxt = []
        for lb, k in frontier:
            for rel, other_label, other_key, direction in neighbors_of(lb, k):
                if len(seen) >= MAX_NODES:
                    truncated = True
                    break
                edges.append((k, other_key, rel) if direction == "out" else (other_key, k, rel))
                if other_key not in seen:
                    seen.add(other_key)
                    nxt.append((other_label, other_key))
        frontier = nxt
        if not frontier or truncated:
            break
    nodes = [node_payload(k, k == key) for k in seen]
    edges = [e for e in edges if e[0] in seen and e[1] in seen]
    lb, name, _ = IDX.get(key, (label, key, {}))
    return {"root": {"label": label, "label_name": LABEL_NAMED.get(label, label), "name": name, "key": key},
            "nodes": nodes,
            "edges": [{"from": a, "to": b, "rel": r} for a, b, r in edges],
            "truncated": truncated}


def expand(label, key):
    out_nodes, out_edges = [], []
    for rel, other_label, other_key, direction in neighbors_of(label, key):
        out_nodes.append(node_payload(other_key))
        out_edges.append({"from": key, "to": other_key, "rel": rel}
                         if direction == "out" else {"from": other_key, "to": key, "rel": rel})
    return {"nodes": out_nodes, "edges": out_edges}


def run_cypher(q):
    r = conn.execute(q)
    cols = r.get_column_names()
    rows = []
    node_keys = []
    while r.has_next():
        row = r.get_next()
        for v in row:
            if isinstance(v, dict) and v.get("_label") and v.get("_key"):
                if v["_key"] not in node_keys:
                    node_keys.append(v["_key"])
        rows.append([("" if v is None else v) for v in row])
        if len(rows) >= 500:
            break
    return {"columns": cols, "rows": rows, "truncated": len(rows) >= 500,
            "node_keys": node_keys}


def induced(keys):
    """给定一批 key，返回它们之间的子图（把 Cypher 查到的东西画出来）。"""
    s = set(keys)
    nodes = [node_payload(k) for k in keys if k in IDX]
    edges = []
    for k in keys:
        if k not in IDX:
            continue
        lb = IDX[k][0]
        for rel, other_label, other_key, direction in neighbors_of(lb, k):
            if other_key in s:
                edges.append({"from": k, "to": other_key, "rel": rel}
                             if direction == "out" else {"from": other_key, "to": k, "rel": rel})
    return {"nodes": nodes, "edges": edges}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        qs = parse_qs(u.query)
        one = lambda k, d="": (qs.get(k) or [d])[0]
        if u.path == "/":
            return self._send(200, (WEB / "index.html").read_bytes(), "text/html; charset=utf-8")
        if u.path == "/vis-network.min.js":
            return self._send(200, VIS.read_bytes(), "application/javascript")
        try:
            if u.path == "/api/neighbors":
                body = subgraph(one("q"), int(one("depth", "2") or 2))
            elif u.path == "/api/expand":
                body = expand(one("label"), one("key"))
            elif u.path == "/api/cypher":
                body = run_cypher(one("q"))
            elif u.path == "/api/induced":
                body = induced([k for k in one("keys").split(",") if k])
            elif u.path == "/api/overview":
                body = overview()
            elif u.path == "/api/all":
                body = all_graph()
            elif u.path == "/api/labels":
                body = by_labels([x for x in one("names").split(",") if x])
            elif u.path == "/api/stats":
                body = {"nodes": len(IDX), "rels": len(REL)}
            else:
                return self._send(404, b"{}")
            self._send(200, json.dumps(body, ensure_ascii=False, default=str).encode("utf-8"))
        except Exception as e:
            self._send(200, json.dumps({"error": str(e)[:300]}, ensure_ascii=False).encode("utf-8"))


def overview():
    """全库概览：40 个类型当节点，类型之间的关系当边，边上是条数。"""
    r = conn.execute("MATCH (n) RETURN label(n), count(*)")
    counts = {}
    while r.has_next():
        row = r.get_next()
        counts[row[0]] = row[1]
    r = conn.execute("MATCH (a)-[e]->(b) RETURN label(a), label(e), label(b), count(*)")
    edges = []
    while r.has_next():
        a, rel, b, n = r.get_next()
        edges.append({"from": a, "rel": rel, "to": b, "count": n})
    nodes = [{"id": k, "label": k, "label_name": LABEL_NAMED.get(k, k), "count": v}
             for k, v in counts.items()]
    return {"nodes": nodes, "edges": edges}


def by_labels(names):
    """某些类型的全部实例 + 它们之间的边（核心实体图用）。"""
    keys = []
    for lb in names:
        if lb not in LABEL_NAMED:
            continue
        try:
            r = conn.execute(f"MATCH (n:`{lb}`) RETURN n.`_key`")
            while r.has_next():
                keys.append(r.get_next()[0])
        except Exception:
            pass
    return induced(keys)


def all_graph():
    """全部节点 + 全部边（不带属性，2.7 MB 左右）。"""
    r = conn.execute("MATCH (n) RETURN n.`_key`, label(n), "
                     "coalesce(n.`name`, n.`display`, n.`project_id`, n.`contract_id`, n.`task_id`, n.`_key`)")
    nodes = []
    while r.has_next():
        nodes.append(list(r.get_next()))
    r = conn.execute("MATCH (a)-[e]->(b) RETURN a.`_key`, label(e), b.`_key`")
    edges = []
    while r.has_next():
        edges.append(list(r.get_next()))
    return {"nodes": nodes, "edges": edges}


def main():
    load_index()
    port = 8770
    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    print(f"看图：http://127.0.0.1:{port}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    sys.exit(main())

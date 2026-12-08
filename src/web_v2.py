"""v2 网页：敲一个词，看它在 ultralytics 文档图（:UL）里周围一跳，带原文证据。

跟 v1 的 web.py 不共用：那边是 :Note 标签 + ask.py 七类模板，这边边的类型是
REQUIRES / HAS_PARAM / COMPARES_WITH 这些，模板抄过来会答错。零新依赖，标准库。

用法：
  E:/项目/.venv/Scripts/python.exe src/web_v2.py          # 127.0.0.1:8801
"""
import json, os, sys, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from neo4j import GraphDatabase

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
ROOT = os.path.dirname(os.path.dirname(HERE))
PORT = int(os.environ.get("WEB_PORT", "8801"))
LABEL = "UL"
# agent 层在 知识图谱/ 下（retrieval + agent_kg），跟 src/ 是两套实现，共用同一张图。
KB = os.path.join(ROOT, "知识图谱")
if os.path.isdir(KB):
    sys.path.insert(0, KB)
ENGINE = os.environ.get("WEB_ENGINE", "agent")   # agent | rules
_AGENT = None


def get_agent():
    global _AGENT
    if _AGENT is None:
        import agent_kg
        _AGENT = agent_kg.build()
    return _AGENT

PAGE = r"""<!doctype html><meta charset="utf-8"><title>ultralytics 文档图</title>
<style>
body{font:15px/1.6 system-ui,"Microsoft YaHei";margin:0;display:flex;height:100vh}
#left{width:46%;padding:18px;overflow:auto;border-right:1px solid #ddd}
#right{flex:1;background:#fafafa}
input{width:72%;padding:7px;font-size:15px}
button{padding:7px 14px;font-size:15px}
#ans{margin-top:14px;white-space:pre-wrap}
svg text{font-size:11px;fill:#222}
</style>
<div id="left"><h3>ultralytics 文档 · 知识图谱</h3>
<div><input id="q" placeholder="问一句，比如 YOLO26 导出要外部 NMS 吗" onkeydown="if(event.key==='Enter')go()"><button onclick="go()">问</button></div>
<div id="ans">问一句，agent 会自己查图再答；右边画它查过的一跳子图。</div></div><div id="right"></div>
<script>
const q=document.getElementById('q'),ans=document.getElementById('ans'),right=document.getElementById('right');
function go(){const v=q.value.trim();if(!v)return;ans.textContent='查询中…（agent 要几步）';
fetch('/ask',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({q:v})})
.then(r=>r.json()).then(d=>{ans.innerHTML=md(d.answer||'（没有）');draw(d.graph)})
.catch(e=>ans.textContent='出错：'+e);}
function md(t){return t.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;')
.replace(/\*\*(.+?)\*\*/g,'<b>$1</b>').replace(/`([^`]+)`/g,'<code>$1</code>');}
function draw(g){right.innerHTML='';
const NS='http://www.w3.org/2000/svg',W=right.clientWidth,H=right.clientHeight;
if(!g||!g.nodes.length){right.innerHTML='<p style="padding:18px">没有可画的边</p>';return}
const svg=document.createElementNS(NS,'svg');svg.setAttribute('width',W);svg.setAttribute('height',H);
const cx=W/2,cy=H/2,R=Math.min(W,H)/2-70;
const pos={};g.nodes.forEach((n,i)=>{const a=i*2*Math.PI/Math.max(g.nodes.length-1,1);
pos[n.name]=i===0?[cx,cy]:[cx+R*Math.cos(a),cy+R*Math.sin(a)]});
g.edges.forEach(e=>{const [x1,y1]=pos[e.from],[x2,y2]=pos[e.to];
const l=document.createElementNS(NS,'line');l.setAttribute('x1',x1);l.setAttribute('y1',y1);
l.setAttribute('x2',x2);l.setAttribute('y2',y2);l.setAttribute('stroke','#999');svg.appendChild(l);});
g.nodes.forEach((n,i)=>{const [x,y]=pos[n.name];
const c=document.createElementNS(NS,'circle');c.setAttribute('cx',x);c.setAttribute('cy',y);
c.setAttribute('r',i===0?11:6);c.setAttribute('fill',i===0?'#2b6cb0':'#e2a03f');svg.appendChild(c);
const t=document.createElementNS(NS,'text');t.setAttribute('x',x+9);t.setAttribute('y',y+4);
t.textContent=n.name.length>22?n.name.slice(0,22)+'…':n.name;svg.appendChild(t);});
right.appendChild(svg);}
</script>"""


def cs():
    env = {}
    for line in open(os.path.join(ROOT, ".env"), encoding="utf-8"):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1); env[k.strip()] = v.strip()
    return GraphDatabase.driver(env.get("NEO4J_URI", "bolt://localhost:7687"),
                                auth=(env.get("NEO4J_USER", "neo4j"), env.get("NEO4J_PASS", "")))


DRV = cs()


def lookup(word):
    """先精确，再子串；子串最多 8 个候选，取度数最高的那个当种子。"""
    with DRV.session() as s:
        r = s.run(f"MATCH (n:{LABEL} {{name:$w}}) RETURN n.name AS n LIMIT 1", w=word).single()
        if not r:
            r = s.run(f"MATCH (n:{LABEL}) WHERE n.name CONTAINS $w "
                      "RETURN n.name AS n, COUNT { (n)--() } AS d ORDER BY d DESC LIMIT 8", w=word).data()
            if len(r) == 1:
                return r[0]["n"], []
            if r:
                return None, [x["n"] for x in r]
            return None, []
    return word, []


def answer(name):
    with DRV.session() as s:
        n = s.run(f"MATCH (n:{LABEL} {{name:$n}}) RETURN n", n=name).single()
        if not n:
            return "图里没有这个节点", {"nodes": [], "edges": []}
        node = n["n"]
        lines = [f"{name}（{node.get('kind') or '?'}）"]
        rows = s.run(f"MATCH (a:{LABEL} {{name:$n}})-[e]-(b:{LABEL}) "
                     "RETURN type(e) AS t, b.name AS m, e.evidence AS ev, "
                     "startNode(e).name AS f, endNode(e).name AS to ORDER BY t, m LIMIT 16",
                     n=name).data()
        if not rows:
            lines.append("没有连边。")
        for r in rows:
            d = "→" if r["f"] == name else "←"
            lines.append(f"{d} {r['t']}  {r['m']}")
            if r["ev"]:
                lines.append(f"    原文：{r['ev'][:200]}")
        nodes = [{"name": name}] + [{"name": r["m"]} for r in rows[:12]]
        edges = [{"from": name if r["f"] == name else r["m"], "to": r["to"] if r["f"] == name else name} for r in rows[:12]]
        return "\n".join(lines), {"nodes": nodes, "edges": edges}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        b = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if urllib.parse.urlparse(self.path).path in ("/", "/index.html"):
            page = PAGE.replace("ultralytics 文档 · 知识图谱",
                                f"ultralytics 文档 · 知识图谱（{ENGINE}）")
            self._send(200, page, "text/html; charset=utf-8")
        else:
            self._send(404, json.dumps({"error": "not found"}))

    def do_POST(self):
        if urllib.parse.urlparse(self.path).path != "/ask":
            return self._send(404, json.dumps({"error": "not found"}))
        n = int(self.headers.get("Content-Length") or 0)
        try:
            q = (json.loads(self.rfile.read(n) or b"{}").get("q") or "").strip()
        except Exception:
            return self._send(400, json.dumps({"error": "bad json"}, ensure_ascii=False))
        if not q:
            return self._send(400, json.dumps({"error": "空问题"}, ensure_ascii=False))
        ans, name, g = "", None, {"nodes": [], "edges": []}
        if ENGINE == "agent":
            try:
                import agent_kg
                r = agent_kg.ask(get_agent(), q)
                ans = r.get("answer") or ""
                name = r.get("focus")
                if name:
                    ans += f"\n\n（工具调用 {r['n_tools']} 次）"
                    _, g = answer(name)
            except Exception as e:  # noqa: BLE001
                # agent 挂了别让页面也跟着挂，退回规则层，并在答案里说一句。
                ans = f"[agent 出错，退回规则层：{e}]\n"
        if not ans.strip() or (ENGINE == "agent" and not name):
            try:
                # A 套的规则入口（B 套的 ask_v2 12-06 退休了）
                import ask_rules
                r = ask_rules.answer(q)
                if r.get("ok"):
                    ans = (ans + r["answer"]) if ans else r["answer"]
                    name = r["name"]
                    _, g = answer(name)
            except Exception:
                pass
        if not ans.strip() and not name:
            name, cands = lookup(q)
            if name is None:
                ans = "没找到，相近的有：" + chr(10) + (chr(10).join(cands) or "（没有）")
            else:
                ans, g = answer(name)
        body = {"answer": ans, "graph": g}
        self._send(200, json.dumps(body, ensure_ascii=False))


if __name__ == "__main__":
    print(f"http://127.0.0.1:{PORT}")
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()

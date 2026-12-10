"""V3 · 自由抽取：不给类型表，让模型自己提实体和关系。

和 src/extract.py 的差别只有一处，但很要紧：**prompt 里没有实体类型和关系类型清单。**
V2 是把六类实体、八种关系塞死在 prompt 里，模型只负责往格子里填；
这一版反过来——先让它自由抽，抽完再回头看它自己冒出了哪些「类」，那才是本体的来源。

输出 data/v3/triples_raw.jsonl，一行一条：
  {"chunk_id","docId","head","head_type","rel","tail","tail_type","evidence"}

跑法：
  E:/项目/.venv/Scripts/python.exe src_v3/extract_free.py --limit 3     # 先看手感
  E:/项目/.venv/Scripts/python.exe src_v3/extract_free.py               # 全量 43 块
  ... --resume      断过之后接着跑，按 chunk_id 跳过
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
CHUNKS = ROOT / "data" / "v3" / "chunks.jsonl"
OUT = ROOT / "data" / "v3" / "triples_raw.jsonl"

SYSTEM = """你在从一家公司的内部文档里抽实体和关系，给后面的知识整理用。

这次不给你任何类型表。你自己判断它们各是什么，自己起名字。

规则：
1. 只用这段文字里说过的。不许补常识，不许推理。文字没写就不抽。
2. 实体是具体的、能在别的句子里再被提到的东西：人、岗位、部门、产品、系统、指标、事故、流程、文档、客户。
   名字要短，用原文的叫法（稳定叫法就行，别自己发明缩写）；不要把整句话当名字。
3. 关系用两到六个字，说清前面那个实体对后面那个做了什么、是什么、属于谁、依赖什么、导致什么。
   方向别反：「A 依赖 B」不要写成「B 依赖 A」。
   时间的说法尤其容易反——原文「KnowHub 在恒远制造上线」，那是 KnowHub 服务这家客户（客户是对象，不是时间点），
   不是「恒远制造发生于 KnowHub」。头必须是「发生的那件事」，不是地点、客户或时间。
4. 每条关系带 evidence：原文里支持它的那一句（可以只截半句），原样抄，不超过 60 字。
5. 类型名你自己起，但要一致：同一种东西始终用同一个词，别一会儿「产品」一会儿「系统」。
6. 这段里没有可抽的，就返回空数组。宁少勿滥。

只输出 JSON：
{"triples":[{"head":"","head_type":"","rel":"","tail":"","tail_type":"","evidence":""}]}"""


def api_call(text: str, api_key: str, base: str, model: str) -> list[dict]:
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": f"这段文档：\n\n{text}"},
        ],
        "temperature": 0,
        "response_format": {"type": "json_object"},
    }
    r = requests.post(
        f"{base.rstrip('/')}/chat/completions",
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json=payload,
        timeout=120,
    )
    r.raise_for_status()
    content = r.json()["choices"][0]["message"]["content"]
    content = re.sub(r"<think[\s\S]*?<｜end▁of▁thinking｜>", "", content).strip()
    content = re.sub(r"^```(?:json)?|```$", "", content, flags=re.M).strip()
    if not content:
        return []
    try:
        data = json.loads(content)
    except json.JSONDecodeError:
        return []
    triples = data.get("triples", []) if isinstance(data, dict) else []
    return triples if isinstance(triples, list) else []


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--model", default=os.environ.get("LLM_MODEL") or "deepseek-chat")
    ap.add_argument("--chunks", default="", help="切块文件（默认 V3 的 data/v3/chunks.jsonl）")
    ap.add_argument("--out", default="")
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--workers", type=int, default=1, help="并发数；网关限流就调小")
    args = ap.parse_args()

    # key 和 base 必须成对取。以前是「谁先读到用谁」，.env 里 DEEPSEEK_API_KEY
    # 排在 LLM_API_KEY 前面，于是拿官方站的 key 去打自建网关 → 401（12-10 撞上）。
    def resolve() -> tuple[str, str]:
        for kname, bname, default in (("LLM_API_KEY", "LLM_BASE", "https://api.deepseek.com"),
                                      ("DEEPSEEK_API_KEY", "DEEPSEEK_BASE", "https://api.deepseek.com")):
            key = os.environ.get(kname) or ""
            base = os.environ.get(bname) or ""
            if key:
                return key, base or default
        env = ROOT.parent / ".env"
        if not env.exists():
            return "", ""
        vals: dict[str, str] = {}
        for line in env.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                vals[k.strip()] = v.strip()
        for kname, bname, default in (("LLM_API_KEY", "LLM_BASE", "https://api.deepseek.com"),
                                      ("DEEPSEEK_API_KEY", "DEEPSEEK_BASE", "https://api.deepseek.com")):
            if vals.get(kname):
                return vals[kname], vals.get(bname) or default
        return "", ""

    api_key, base = resolve()
    if not api_key:
        print("没有 LLM_API_KEY / DEEPSEEK_API_KEY")
        return 1

    # 模型名也要从 .env 读：自建网关只认它自己列出来的名字，
    # 传 deepseek-chat 会 404（12-10 撞上，跟 key 无关）。
    if not os.environ.get("LLM_MODEL") and args.model == "deepseek-chat":
        envf = ROOT.parent / ".env"
        if envf.exists():
            for line in envf.read_text(encoding="utf-8").splitlines():
                if line.startswith("LLM_MODEL="):
                    args.model = line.split("=", 1)[1].strip()
                    break

    chunks_path = Path(args.chunks) if args.chunks else CHUNKS
    rows = [json.loads(l) for l in chunks_path.read_text(encoding="utf-8").splitlines() if l.strip()]
    if args.limit:
        rows = rows[: args.limit]

    out_path = Path(args.out) if args.out else OUT
    done: set[str] = set()
    lines: list[str] = []
    # 抽过的块记在一个旁挂文件里（同名 + .done），一行一个 chunk_id。
    # 不能只靠 out 文件：抽 0 条的块在 out 里没有行，--resume 就以为它没跑过，
    # 每轮重跑一遍（12-10 白烧过 15 个块）。
    done_file = out_path.with_name(out_path.name + ".done")
    if args.resume and done_file.exists():
        for line in done_file.read_text(encoding="utf-8").splitlines():
            if line.strip():
                done.add(line.strip())
    if args.resume and out_path.exists():
        for line in out_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue
            done.add(r.get("chunk_id", ""))
        lines = out_path.read_text(encoding="utf-8").splitlines()
        print(f"续跑：已有 {len(done)} 个块")

    print(f"抽 {len(rows)} 块，模型 {args.model}，并发 {args.workers}")
    total = 0
    t0 = time.time()
    todo = [c for c in rows if c["chunk_id"] not in done]

    def mark_done(cid: str) -> None:
        with open(done_file, "a", encoding="utf-8") as fh:
            fh.write(cid + "\n")

    def one(c: dict) -> tuple[str, list[dict], str]:
        """返回 (chunk_id, 三元组, 错误)。异常不往外抛，一块坏了不拖死整批。"""
        try:
            return c["chunk_id"], api_call(c["text"], api_key, base, args.model), ""
        except Exception as e:                     # noqa: BLE001
            return c["chunk_id"], [], str(e)[:120]

    if args.workers > 1:
        from concurrent.futures import ThreadPoolExecutor, as_completed
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futs = {pool.submit(one, c): c for c in todo}
            done_n = 0
            for fut in as_completed(futs):
                cid, triples, err = fut.result()
                done_n += 1
                c = futs[fut]
                if err:
                    print(f"  [{done_n}/{len(todo)}] 失败 {cid} :: {err}")
                    continue
                n = 0
                for t in triples:
                    if not isinstance(t, dict):
                        continue
                    if not (t.get("head") and t.get("rel") and t.get("tail")):
                        continue
                    t["chunk_id"] = cid
                    t["docId"] = c["docId"]
                    lines.append(json.dumps(t, ensure_ascii=False))
                    n += 1
                total += n
                mark_done(cid)
                print(f"  [{done_n}/{len(todo)}] {n:>2} 条  {cid} · {c['section'][:30]}")
    else:
        for i, c in enumerate(todo, 1):
            cid, triples, err = one(c)
            if err:
                print(f"  [{i}/{len(todo)}] 失败 {cid} :: {err}")
                continue
            n = 0
            for t in triples:
                if not isinstance(t, dict):
                    continue
                if not (t.get("head") and t.get("rel") and t.get("tail")):
                    continue
                t["chunk_id"] = cid
                t["docId"] = c["docId"]
                lines.append(json.dumps(t, ensure_ascii=False))
                n += 1
            total += n
            mark_done(cid)
            print(f"  [{i}/{len(todo)}] {n:>2} 条  {cid} · {c['section'][:30]}")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    print(f"\n共 {total} 条（本次），用时 {time.time() - t0:.0f}s → {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

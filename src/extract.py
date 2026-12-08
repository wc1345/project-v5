"""从块里抽三元组。

一段一块地问：这段话里有哪些实体、哪些关系。只抽文中明确说的，不补常识。
输出 jsonl：每条一行 {"head","head_type","rel","tail","tail_type","file","section","evidence"}

先拿 --limit 20 试跑，看抽出来的东西像不像，再决定要不要全量。
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
CHUNKS = ROOT / "data" / "processed" / "chunks.jsonl"
OUT = ROOT / "data" / "processed" / "triples.jsonl"

SYSTEM = """你在为一张「Ultralytics YOLO 文档」知识图谱抽三元组。

实体类型只能从这几个里选：
- Model     具体模型，如 YOLO26、YOLO11、YOLOv8、SAM 3、RT-DETR
- Task      视觉任务，如 object detection、instance segmentation、pose estimation、classification、OBB
- Mode      使用模式，如 train、val、predict、export、track、benchmark
- Parameter 配置项，如 imgsz、batch、epochs、conf、device、resume
- Concept   概念，如 mAP、NMS、checkpoint、anchor、data augmentation
- Pitfall   会让人出错或卡住的情况，如 CUDA out of memory、中文路径报错、标签格式不对

关系类型只能从这几个里选：
- SUPPORTS      模型支持某个任务
- REQUIRES      做某事需要某前提（数据格式、依赖、前置步骤）
- USES          用某个组件或接口
- HAS_PARAM     某个模式/工具可配置某个参数
- SOLVES        某参数或方法解决某个坑
- CAUSES        某情况导致某个坑
- PART_OF       A 是 B 的一部分
- COMPARES_WITH 两个模型被拿来比较

规则：
1. 只用这段文字里说过的内容，不许补常识、不许推理。文字没说就不抽。
2. 名字用原文的写法，保留大小写（imgsz 就写 imgsz，不要写成 ImgSize）。实体名要是干净的名字：
   不要带函数调用括号、不要带参数赋值（写 imgsz，不写 imgsz=640）、不要带反引号和标点。
3. 别把整句现象当实体名。Pitfall 也要短：「显存不足」「标签格式错误」这种，不要写成一句话。
3. evidence 抄原文里支持这条关系的那一句，不超过 120 字，必须原文有。
4. 这段文字里没有可抽的东西，就返回空数组。
5. 宁少勿滥：拿不准就不抽。

只输出 JSON，格式：
{"triples":[{"head":"","head_type":"","rel":"","tail":"","tail_type":"","evidence":""}]}"""


THINK_RE = re.compile(r"<think.*?<｜end▁of▁thinking｜>", re.S)


def api_call(text: str, api_key: str, base: str, model: str = "deepseek-chat", no_think: bool = False) -> list[dict]:
    user = f"这段文档：\n\n{text}"
    messages = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": user},
    ]

    # 本地 ollama：走原生 /api/chat，能关 thinking、能强约束 JSON
    if ":11434" in base or "localhost" in base:
        payload = {
            "model": model,
            "messages": messages,
            "stream": False,
            "think": False,
            "format": "json",
            "options": {"temperature": 0, "num_predict": 900, "num_ctx": 6144},
        }
        r = requests.post(
            f"{base.rstrip('/').removesuffix('/v1')}/api/chat",
            json=payload,
            timeout=600,
        )
        r.raise_for_status()
        content = r.json().get("message", {}).get("content", "")
    else:
        payload = {
            "model": model,
            "messages": messages,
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
    ap.add_argument("--limit", type=int, default=0, help="只抽前 N 块（0=全量）")
    ap.add_argument("--sample", action="store_true", help="随机抽而不是取前 N 块")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--base-url", default="", help="覆盖 API base，如 http://127.0.0.1:11434/v1")
    ap.add_argument("--model", default="deepseek-chat")
    ap.add_argument("--no-think", action="store_true")
    ap.add_argument("--out", default="")
    ap.add_argument("--resume", action="store_true")
    args = ap.parse_args()

    api_key = os.environ.get("DEEPSEEK_API_KEY")
    base = os.environ.get("DEEPSEEK_BASE", "https://api.deepseek.com")
    if not api_key:
        env = ROOT.parent / ".env"
        if env.exists():
            for line in env.read_text(encoding="utf-8").splitlines():
                if line.startswith("DEEPSEEK_API_KEY="):
                    api_key = line.split("=", 1)[1].strip()
                elif line.startswith("DEEPSEEK_BASE="):
                    base = line.split("=", 1)[1].strip()
    if args.base_url:
        base = args.base_url
        api_key = api_key or "local"
    if not api_key:
        print("没有 DEEPSEEK_API_KEY")
        return 1

    rows = [json.loads(l) for l in CHUNKS.read_text(encoding="utf-8").splitlines()]
    if args.limit:
        if args.sample:
            random.seed(args.seed)
            rows = random.sample(rows, min(args.limit, len(rows)))
        else:
            rows = rows[: args.limit]

    out_path = Path(args.out) if args.out else OUT
    done_keys = set()
    if args.resume and out_path.exists():
        for line in out_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue
            done_keys.add((r.get("file"), r.get("section")))
        print(f"续跑：已有 {len(done_keys)} 个块的结果")
    print(f"抽 {len(rows)} 块，模型 {args.model}，base {base}")
    out_lines: list[str] = []
    total = 0
    t0 = time.time()
    for i, c in enumerate(rows, 1):
        if (c["slug"], c["section"]) in done_keys:
            continue
        try:
            triples = api_call(c["text"], api_key, base, args.model, args.no_think)
        except Exception as e:  # noqa: BLE001
            print(f"  [{i}/{len(rows)}] 失败 {c['slug']} :: {e}")
            continue
        for t in triples:
            if not isinstance(t, dict):
                continue
            if not (t.get("head") and t.get("rel") and t.get("tail")):
                continue
            t["file"] = c["slug"]
            t["section"] = c["section"]
            out_lines.append(json.dumps(t, ensure_ascii=False))
        total += len(triples)
        print(f"  [{i}/{len(rows)}] {len(triples):>2} 条  {c['slug']}::{c['section'][:36]}")

    out_path = Path(args.out) if args.out else OUT
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(out_lines) + ("\n" if out_lines else ""), encoding="utf-8")

    print(f"\n共 {total} 条，用时 {time.time() - t0:.0f}s → {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

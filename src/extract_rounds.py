"""四轮抽取：每一轮问一个不同的东西。

第 1 轮  整体抽三元组
第 2 轮  只抽坑（限制、报错、容易做错的地方）
第 3 轮  只抽前置（用 A 之前必须先有什么）
第 4 轮  校验：拿前三轮的每条，回原文问「支持吗、方向对吗」

用法：
    python src/extract_rounds.py --round 1 --out data/processed/r1.jsonl
    python src/extract_rounds.py --round 2 --out data/processed/r2.jsonl
    python src/extract_rounds.py --round 3 --out data/processed/r3.jsonl
    python src/extract_rounds.py --round 4 --in data/processed/merged.jsonl --out data/processed/r4.jsonl
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
CHUNKS = ROOT / "data" / "processed" / "chunks.jsonl"

TYPES = """实体类型只能从这几个里选：
- Model     具体模型，如 YOLO26、YOLO11、YOLOv8、SAM 3、RT-DETR
- Task      视觉任务，如 object detection、instance segmentation、pose estimation、classification、OBB
- Mode      使用模式，如 train、val、predict、export、track、benchmark
- Parameter 配置项，如 imgsz、batch、epochs、conf、device、resume
- Concept   概念，如 mAP、NMS、checkpoint、anchor、data augmentation
- Pitfall   会让人出错或卡住的情况，如 CUDA out of memory、中文路径报错、标签格式不对

关系类型只能从这几个里选：
- SUPPORTS 模型支持某任务 / REQUIRES 做某事需要某前提 / USES 用某组件
- HAS_PARAM 某模式可配某参数 / SOLVES 某参数解决某坑 / CAUSES 某情况导致某坑
- PART_OF A 是 B 的一部分 / COMPARES_WITH 两个模型被比较"""

RULES = """规则：
1. 只用这段文字里说过的，不许补常识、不许推理。
2. 实体名要干净：不带括号、不带赋值（写 imgsz，不写 imgsz=640）、不带反引号。
3. evidence 抄原文那一句，不超过 120 字，必须原文有。
4. 拿不准就不抽。
只输出 JSON：{"triples":[{"head":"","head_type":"","rel":"","tail":"","tail_type":"","evidence":""}]}"""

SYSTEM = {
    1: f"""你在为一张「Ultralytics YOLO 文档」知识图谱抽三元组。

{TYPES}

{RULES}""",
    2: f"""你在为一张「Ultralytics YOLO 文档」知识图谱找「坑」。

「坑」= 让人出错、卡住、踩雷的地方。包括：报错、限制、不支持的用法、参数设错的后果、
版本不兼容、路径或编码问题、显存不够、数据格式要求。

例子（照这个样子抽）：
- 原文说「标签文件必须是 YOLO 格式，每行 class x_center y_center w h」→
  坑名就叫「标签格式错误」，关系：标签格式错误 -CAUSES-> 训练失败
- 原文说「batch 设太大会 CUDA out of memory」→
  坑名「显存不足」，关系：batch 过大 -CAUSES-> 显存不足
- 原文说「Windows 下路径含中文会报错」→
  坑名「中文路径报错」，关系：中文路径报错 -CAUSES-> 模型加载失败

{TYPES}

规则：
1. 只用这段文字里说过的。
2. 坑的名字要短，两到六个字，像上面例子里那样，不要写成一句话。
3. 每个坑配一条关系：什么导致它（CAUSES），或者什么能解决它（SOLVES）。
4. 这段里确实没有任何限制、注意事项、出错情况，才返回空数组。
只输出 JSON：{{"triples":[{{"head":"","head_type":"","rel":"","tail":"","tail_type":"","evidence":""}}]}}""",
    3: f"""你在为一张「Ultralytics YOLO 文档」知识图谱找「前置关系」。

只找这类东西：做 A 之前必须先有 B 或先做 B。比如训练之前要有数据集和标签，
导出之前要先训练出权重，用某个模式之前要先装某个依赖。

{TYPES}

规则：
1. 只用这段文字里说过的，文字没明说就别推。
2. 关系用 REQUIRES 或 PART_OF。
3. 这段里没有前置关系，就返回空数组。
只输出 JSON：{{"triples":[{{"head":"","head_type":"","rel":"","tail":"","tail_type":"","evidence":""}}]}}""",
}

VERIFY_SYSTEM = """你在一张知识图谱做校验。

下面给你一段原文，和从它抽出来的若干条三元组。逐条判断：
- 原文真的支持这条吗？（supported: true/false）
- 方向对吗？比如原文说「A 用 B」，抽成「B 用 A」就是反的（direction_ok: true/false）
- 关系类型合适吗？（rel_ok: true/false）

只输出 JSON：
{"verdicts":[{"index":0,"supported":true,"direction_ok":true,"rel_ok":true,"reason":""}]}"""


ALLOWED_REL = {"SUPPORTS", "REQUIRES", "USES", "HAS_PARAM", "SOLVES", "CAUSES", "PART_OF", "COMPARES_WITH"}
ALLOWED_TYPE = {"Model", "Task", "Mode", "Parameter", "Concept", "Pitfall"}


def keep(t: dict) -> bool:
    """只看白名单里的关系和类型，别的一律丢。"""
    if not isinstance(t, dict):
        return False
    if not (t.get("head") and t.get("rel") and t.get("tail")):
        return False
    if str(t.get("rel", "")).strip().upper() not in ALLOWED_REL:
        return False
    if str(t.get("head_type", "")).strip() not in ALLOWED_TYPE:
        return False
    if str(t.get("tail_type", "")).strip() not in ALLOWED_TYPE:
        return False
    return True



# 用 JSON Schema 卡住输出：字段名和枚举值都由 schema 定，模型填不进别的东西
REL_ENUM = ["SUPPORTS", "REQUIRES", "USES", "HAS_PARAM", "SOLVES", "CAUSES", "PART_OF", "COMPARES_WITH"]
TYPE_ENUM = ["Model", "Task", "Mode", "Parameter", "Concept", "Pitfall"]

SCHEMA_TRIPLES = {
    "type": "object",
    "properties": {
        "triples": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "head": {"type": "string"},
                    "head_type": {"type": "string", "enum": TYPE_ENUM},
                    "rel": {"type": "string", "enum": REL_ENUM},
                    "tail": {"type": "string"},
                    "tail_type": {"type": "string", "enum": TYPE_ENUM},
                    "evidence": {"type": "string"},
                },
                "required": ["head", "head_type", "rel", "tail", "tail_type", "evidence"],
            },
        }
    },
    "required": ["triples"],
}

SCHEMA_PITFALLS = {
    "type": "object",
    "properties": {
        "pitfalls": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "trigger": {"type": "string"},
                    "fix": {"type": "string"},
                    "evidence": {"type": "string"},
                },
                "required": ["name", "evidence"],
            },
        }
    },
    "required": ["pitfalls"],
}

SCHEMA_PRE = {
    "type": "object",
    "properties": {
        "prerequisites": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "doing": {"type": "string"},
                    "needs": {"type": "string"},
                    "evidence": {"type": "string"},
                },
                "required": ["doing", "needs", "evidence"],
            },
        }
    },
    "required": ["prerequisites"],
}

SCHEMAS = {1: SCHEMA_TRIPLES, 2: SCHEMA_PITFALLS, 3: SCHEMA_PRE}


def api_call(system: str, user: str, base: str, model: str, api_key: str = "local", schema: dict | None = None) -> dict:
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    if ":11434" in base or "localhost" in base:
        payload = {
            "model": model,
            "messages": messages,
            "stream": False,
            "think": False,
            "format": schema if schema else "json",
            "options": {"temperature": 0, "num_predict": 1200, "num_ctx": 8192},
        }
        r = requests.post(f"{base.rstrip('/').removesuffix('/v1')}/api/chat", json=payload, timeout=900)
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
            timeout=300,
        )
        r.raise_for_status()
        content = r.json()["choices"][0]["message"]["content"]

    content = re.sub(r"<think[\s\S]*?<｜end▁of▁thinking｜>", "", content).strip()
    content = re.sub(r"^```(?:json)?|```$", "", content, flags=re.M).strip()
    if not content:
        return {}
    try:
        return json.loads(content)
    except json.JSONDecodeError:
        return {}


def load_chunks() -> list[dict]:
    return [json.loads(l) for l in CHUNKS.read_text(encoding="utf-8").splitlines() if l.strip()]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--round", type=int, required=True, choices=[1, 2, 3, 4])
    ap.add_argument("--base", default="http://127.0.0.1:11434")
    ap.add_argument("--model", default="qwen3-4b")
    ap.add_argument("--in", dest="inp", default="")
    ap.add_argument("--out", required=True)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--resume", action="store_true")
    args = ap.parse_args()

    out_path = Path(args.out)
    if not out_path.is_absolute():
        out_path = ROOT / out_path
    out_path.parent.mkdir(parents=True, exist_ok=True)

    done = set()
    if args.resume and out_path.exists():
        for line in out_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    r = json.loads(line)
                except json.JSONDecodeError:
                    continue
                done.add((r.get("file"), r.get("section")))
        print(f"续跑：已有 {len(done)} 条记录")

    chunks = load_chunks()
    if args.limit:
        chunks = chunks[: args.limit]

    t0 = time.time()
    n_rows = 0
    with out_path.open("a" if args.resume else "w", encoding="utf-8") as fh:
        if args.round in (1, 2, 3):
            for i, c in enumerate(chunks, 1):
                if (c["slug"], c["section"]) in done:
                    continue
                try:
                    data = api_call(
                        SYSTEM[args.round],
                        f"这段文档：\n\n{c['text']}",
                        args.base,
                        args.model,
                        schema=SCHEMAS[args.round],
                    )
                except Exception as e:  # noqa: BLE001
                    print(f"  [{i}] 失败 {c['slug']} :: {e}")
                    continue
                raw = data.get("triples") or []
                if args.round == 2:
                    raw = []
                    for pf in data.get("pitfalls", []):
                        name = (pf.get("name") or "").strip()
                        if not name:
                            continue
                        trig = (pf.get("trigger") or "").strip()
                        fix = (pf.get("fix") or "").strip()
                        if trig:
                            raw.append({"head": trig, "head_type": "Pitfall", "rel": "CAUSES",
                                        "tail": name, "tail_type": "Pitfall",
                                        "evidence": pf.get("evidence", "")})
                        if fix:
                            raw.append({"head": fix, "head_type": "Parameter", "rel": "SOLVES",
                                        "tail": name, "tail_type": "Pitfall",
                                        "evidence": pf.get("evidence", "")})
                elif args.round == 3:
                    raw = []
                    for pr in data.get("prerequisites", []):
                        a = (pr.get("doing") or "").strip()
                        b = (pr.get("needs") or "").strip()
                        if a and b:
                            raw.append({"head": a, "head_type": "Mode", "rel": "REQUIRES",
                                        "tail": b, "tail_type": "Concept",
                                        "evidence": pr.get("evidence", "")})

                for t in raw:
                    if not keep(t):
                        continue
                    t["file"] = c["slug"]
                    t["section"] = c["section"]
                    t["round"] = args.round
                    fh.write(json.dumps(t, ensure_ascii=False) + "\n")
                    n_rows += 1
                fh.flush()
                print(f"  [{i}/{len(chunks)}] {len(raw)} 条  {c['slug']}::{c['section'][:30]}")
        else:
            # round 4：拿候选边回原文校验
            by_chunk: dict[tuple, list[dict]] = {}
            for line in Path(args.inp).read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                r = json.loads(line)
                by_chunk.setdefault((r.get("file"), r.get("section")), []).append(r)

            cmap = {(c["slug"], c["section"]): c for c in chunks}
            items = [(k, v) for k, v in by_chunk.items() if k not in done]
            for i, (key, triples) in enumerate(items, 1):
                c = cmap.get(key)
                if not c:
                    continue
                listing = "\n".join(
                    f"{j}. {t['head']} -{t['rel']}-> {t['tail']}" for j, t in enumerate(triples)
                )
                user = f"原文：\n\n{c['text']}\n\n抽出来的三元组：\n{listing}"
                try:
                    data = api_call(VERIFY_SYSTEM, user, args.base, args.model)
                except Exception as e:  # noqa: BLE001
                    print(f"  [{i}] 失败 {key} :: {e}")
                    continue
                verdicts = {v.get("index"): v for v in data.get("verdicts", []) if isinstance(v, dict)}
                for j, t in enumerate(triples):
                    v = verdicts.get(j, {})
                    t["supported"] = bool(v.get("supported"))
                    t["direction_ok"] = bool(v.get("direction_ok"))
                    t["rel_ok"] = bool(v.get("rel_ok"))
                    t["reason"] = v.get("reason", "")
                    fh.write(json.dumps(t, ensure_ascii=False) + "\n")
                    n_rows += 1
                fh.flush()
                print(f"  [{i}/{len(items)}] 校验 {len(triples)} 条  {key[0]}::{key[1][:30]}")

    print(f"\n第 {args.round} 轮完成：{n_rows} 条，用时 {time.time() - t0:.0f}s → {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

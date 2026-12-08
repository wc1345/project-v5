"""把 v2 图里的英文实体名翻成中文，产出一张对照表。

只翻 Task / Mode / Concept / Pitfall 四类——Model（YOLO26、SAM 3）和
Parameter（imgsz、batch）本来就是标识符，翻了反而对不上原文和代码。

输出 data/name_zh.json：{"英文原名": {"zh": "中文", "type": "Concept"}}
断点续跑：已有结果的跳过。

用法：
  E:/项目/.venv/Scripts/python.exe src/translate_names.py          # 全量
  E:/项目/.venv/Scripts/python.exe src/translate_names.py --limit 60 --show
"""
import argparse
import concurrent.futures as cf
import json
import os
import sys
import time
from pathlib import Path

import requests

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent          # E:\项目
SRC = HERE.parent / "data" / "processed" / "triples_norm.jsonl"
OUT = HERE.parent / "data" / "name_zh.json"

TRANSLATE_TYPES = {"Task", "Mode", "Concept", "Pitfall"}

SYS = """你在给一张中文知识图谱统一译名。输入是一批英文术语（YOLO 目标检测文档里的），
你要给出简洁、准确的简体中文译名。

规则：
1. 术语用业界通用译法，不要生造。参考：
   object detection=目标检测  instance segmentation=实例分割  semantic segmentation=语义分割
   pose estimation=姿态估计  classification=图像分类  OBB=有向边界框  tracking=跟踪
   open-vocabulary=开放词汇  promptable=可提示  train=训练  val=验证  predict=推理
   export=导出  benchmark=基准测试  tune=调参  fine-tuning=微调  NMS=非极大值抑制
   checkpoint=检查点  anchor=锚框  augmentation=数据增强  mAP=平均精度均值
   inference=推理  dataset=数据集  annotation=标注  label=标签  resolution=分辨率
   batch=批次  epoch=训练轮次  confidence=置信度  threshold=阈值  class=类别
2. 产品名、库名、文件字段名不翻：YOLO、SAM、TensorRT、ONNX、CUDA、NMS、FLOPs、
   imgsz、batch、epochs 这类保持原样。整体里既有产品名又有普通词的，只翻普通词部分，
   例如 "YOLO OBB format" → "YOLO OBB 格式"。
3. 译文要短，名词短语，不加句号，不加解释，不加括号。
4. 坑（Pitfall）要译成人会怎么描述这件事，例如 "CUDA out of memory" → "显存不足"，
   "duplicate IDs" → "ID 重复"。
5. 同一批里同一概念只给一种译法。

只输出 JSON，不要解释：{"英文": "中文", ...}"""


def load_env():
    env = {}
    p = ROOT / ".env"
    if p.exists():
        for line in open(p, encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip()
    return env


def collect(src=None):
    names = {}
    for line in open(src or SRC, encoding="utf-8"):
        r = json.loads(line)
        for n, t in ((r["head"], r["head_type"]), (r["tail"], r["tail_type"])):
            n = (n or "").strip()
            if n and t in TRANSLATE_TYPES and n not in names:
                names[n] = t
    return names


def api(key, items, base="https://api.deepseek.com"):
    body = {
        "model": "deepseek-chat",
        "messages": [
            {"role": "system", "content": SYS},
            {"role": "user", "content": json.dumps(items, ensure_ascii=False, indent=1)},
        ],
        "temperature": 0.1,
        "response_format": {"type": "json_object"},
    }
    r = requests.post(f"{base}/chat/completions",
                      headers={"Authorization": f"Bearer {key}",
                               "Content-Type": "application/json"},
                      json=body, timeout=180)
    r.raise_for_status()
    txt = r.json()["choices"][0]["message"]["content"].strip()
    if txt.startswith("```"):
        txt = txt.split("```")[1]
        txt = txt[4:] if txt.startswith("json") else txt
    return json.loads(txt)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--batch", type=int, default=50)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--show", action="store_true")
    ap.add_argument("--src", default="", help="从哪个 jsonl 收名字，默认 triples_norm.jsonl")
    ap.add_argument("--out", default="", help="写到哪个文件，默认 name_zh.json")
    args = ap.parse_args()

    key = load_env().get("DEEPSEEK_API_KEY") or os.environ.get("DEEPSEEK_API_KEY", "")
    if not key:
        sys.exit("没有 DEEPSEEK_API_KEY（在 E:/项目/.env）")

    out_path = Path(args.out) if args.out else OUT
    names = collect(args.src)
    done = {}
    if out_path.exists():
        done = json.loads(out_path.read_text(encoding="utf-8"))
    todo = [(n, t) for n, t in names.items() if n not in done]
    if args.limit:
        todo = todo[:args.limit]
    print(f"共 {len(names)} 个待翻名，已完成 {len(done)}，这次要翻 {len(todo)}")

    batches = [todo[i:i + args.batch] for i in range(0, len(todo), args.batch)]

    def work(b):
        items = [{"en": n, "type": t} for n, t in b]
        for attempt in range(3):
            try:
                return api(key, items)
            except Exception as e:  # noqa: BLE001
                print(f"  批次失败（第 {attempt+1} 次）：{e}")
                time.sleep(3)
        return {}

    with cf.ThreadPoolExecutor(args.workers) as ex:
        for b, res in zip(batches, ex.map(work, batches)):
            for n, t in b:
                zh = (res.get(n) or "").strip()
                if zh:
                    done[n] = {"zh": zh, "type": t}
            out_path.write_text(json.dumps(done, ensure_ascii=False, indent=1), encoding="utf-8")
            print(f"  进度 {len(done)}/{len(names)}")

    print(f"完成 {len(done)}/{len(names)} → {out_path}")
    if args.show:
        for n in list(done)[:40]:
            print(f"  {n:45s} → {done[n]['zh']}")


if __name__ == "__main__":
    main()

"""探活：这套 OpenAI 兼容接口通不通、有哪些模型、上下文多长。

用法：
    E:/项目/.venv/Scripts/python.exe src_v3/llm_probe.py

只读 .env 里的 LLM_BASE / LLM_API_KEY，不打印 key。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import requests

ENV = Path(r"E:\项目\.env")


def load_env(path: Path = ENV) -> dict:
    out = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def main() -> int:
    env = load_env()
    base = env.get("LLM_BASE", "").rstrip("/")
    key = env.get("LLM_API_KEY", "")
    if not base or not key:
        print("缺 LLM_BASE / LLM_API_KEY")
        return 2

    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}

    # 1) 找 models 的真实路径
    found = None
    for cand in (f"{base}/v1/models", f"{base}/models"):
        try:
            r = requests.get(cand, headers=headers, timeout=20)
        except Exception as e:
            print(f"{cand} 连不上：{type(e).__name__}")
            continue
        print(f"GET {cand} -> {r.status_code}")
        if r.status_code == 200:
            found = cand
            break
        print("  ", r.text[:200].replace("\n", " "))
    if not found:
        return 1

    data = requests.get(found, headers=headers, timeout=20).json()
    ids = [m.get("id") for m in data.get("data", [])]
    print(f"模型 {len(ids)} 个：")
    for i in ids:
        print("  -", i)

    # 2) 打一句最便宜的，确认推理链通
    want = "deepseek-v4.1-flash-1017"
    model = want if want in ids else (ids[0] if ids else want)
    chat_base = found[: -len("/models")]  # .../v1
    body = {
        "model": model,
        "messages": [{"role": "user", "content": "回一个字：好"}],
        "max_tokens": 8,
        "temperature": 0,
    }
    r = requests.post(f"{chat_base}/chat/completions", headers=headers, json=body, timeout=60)
    print(f"\nPOST {chat_base}/chat/completions model={model} -> {r.status_code}")
    if r.status_code != 200:
        print("  ", r.text[:500])
        return 1
    j = r.json()
    print("  回复：", repr(j["choices"][0]["message"]["content"]))
    usage = j.get("usage", {})
    print("  usage：", json.dumps(usage, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

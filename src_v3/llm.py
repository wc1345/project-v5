"""调那套 OpenAI 兼容接口的薄封装。

坑（实测 2026-12-09）：
- 模型带思考，max_tokens 给小了会返回空字符串（token 全烧在 reasoning_tokens 上）。
  所以默认 max_tokens=2000，别往下调太低。
- 上下文实测 36k token 前后都能读到，不需要急着切碎。

用法：
    from llm import chat, chat_json
    print(chat([{"role": "user", "content": "你好"}]))
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

import requests

ENV = Path(r"E:\项目\.env")
DEFAULT_MODEL = "deepseek-v4.1-flash-1017"


def load_env(path: Path = ENV) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


_ENV = load_env()
BASE = _ENV.get("LLM_BASE", "").rstrip("/") + "/v1"
KEY = _ENV.get("LLM_API_KEY", "")


def credentials() -> tuple[str, str, str]:
    """(base, key, model)：一条链只用一处配置。

    优先 LLM_*（47.109.16.128 那套），没有才回落到老的 DEEPSEEK_*。
    12-09 之前 agent_v3 自己写死读 DEEPSEEK_*，结果「出题走新口、答题走老口」，
    账单分不清哪笔是哪件活——都收在这里，别再各写各的。
    """
    base = (_ENV.get("LLM_BASE") or _ENV.get("DEEPSEEK_BASE") or "").rstrip("/")
    if base and not base.endswith("/v1") and "api.deepseek.com" not in base:
        base += "/v1"
    key = _ENV.get("LLM_API_KEY") or _ENV.get("DEEPSEEK_API_KEY", "")
    if _ENV.get("LLM_MODEL"):
        model = _ENV["LLM_MODEL"]
    elif _ENV.get("LLM_API_KEY"):
        model = DEFAULT_MODEL
    else:
        model = "deepseek-chat"
    return base, key, model


def chat(
    messages: list[dict[str, Any]],
    model: str = DEFAULT_MODEL,
    max_tokens: int = 2000,
    temperature: float = 0.0,
    retries: int = 3,
) -> str:
    """发一轮对话，返回正文。失败重试三次，仍失败就抛 RuntimeError。"""
    if not BASE or not KEY:
        raise RuntimeError("缺 LLM_BASE / LLM_API_KEY（见 E:/项目/.env）")

    body = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
    }
    last = ""
    for i in range(retries):
        try:
            r = requests.post(
                f"{BASE}/chat/completions",
                headers={"Authorization": f"Bearer {KEY}", "Content-Type": "application/json"},
                json=body,
                timeout=600,
            )
            if r.status_code == 200:
                j = r.json()
                text = j["choices"][0]["message"].get("content") or ""
                if text.strip():
                    return text
                # 空回复 = 预算被思考吃光了，加预算重试一次
                body["max_tokens"] = int(body["max_tokens"] * 2)
                last = "空回复（reasoning 吃光 max_tokens）"
            else:
                last = f"{r.status_code} {r.text[:300]}"
        except Exception as e:  # 网络类
            last = f"{type(e).__name__}: {e}"
        time.sleep(2 * (i + 1))
    raise RuntimeError(f"调模型失败：{last}")


def chat_json(
    messages: list[dict[str, Any]],
    model: str = DEFAULT_MODEL,
    max_tokens: int = 4000,
    retries: int = 2,
) -> Any:
    """要求模型只回 JSON，剥掉 ```json 围栏后解析。解析失败重问一次。"""
    for i in range(retries + 1):
        text = chat(messages, model=model, max_tokens=max_tokens)
        m = re.search(r"```(?:json)?\s*(.+?)\s*```", text, re.S)
        raw = m.group(1) if m else text
        raw = raw.strip()
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            start = min([p for p in (raw.find("["), raw.find("{")) if p >= 0] or [-1])
            if start < 0:
                continue
            tail = raw[start:]
            end = max(tail.rfind("]"), tail.rfind("}"))
            if end < 0:
                continue
            try:
                return json.loads(tail[: end + 1])
            except json.JSONDecodeError:
                continue
    raise RuntimeError("两次都不是合法 JSON")


if __name__ == "__main__":
    print(chat([{"role": "user", "content": "回三个字：接上了"}]))

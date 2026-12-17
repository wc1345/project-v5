"""本地配置：先读仓库根 .env，再读进程环境变量。"""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _read_dotenv() -> dict[str, str]:
    path = ROOT / ".env"
    out: dict[str, str] = {}
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        out[key.strip()] = value.strip().strip('"').strip("'")
    return out


_DOTENV = _read_dotenv()


def env(name: str, default: str = "") -> str:
    value = os.environ.get(name)
    if value is not None:
        return value
    return _DOTENV.get(name, default)


def _first(*names: str) -> str:
    for name in names:
        value = env(name)
        if value:
            return value
    return ""


LLM_BASE = _first("LLM_BASE", "LLM_BASE_URL")
LLM_API_KEY = _first("LLM_API_KEY")
LLM_MODEL = _first("LLM_MODEL", "deepseek-chat")

# 兼容 V5/V4 旧 .env 的 key 名；仅在显式配置了别名时生效。
if not LLM_API_KEY:
    if "bigmodel" in LLM_BASE.lower():
        LLM_API_KEY = _first("GLM_API_KEY")
        LLM_MODEL = env("LLM_MODEL") or env("GLM_MODEL") or LLM_MODEL
    elif "deepseek" in LLM_BASE.lower():
        LLM_API_KEY = _first("DEEPSEEK_API_KEY")

MCP_URL = env("V5_MCP_URL", "http://127.0.0.1:8765/mcp")
API_HOST = env("V5_API_HOST", "127.0.0.1")
API_PORT = int(env("V5_API_PORT", "8787"))
MCP_PORT = int(env("V5_MCP_PORT", "8765"))


def require_llm() -> None:
    missing = []
    if not LLM_BASE:
        missing.append("LLM_BASE")
    if not LLM_API_KEY:
        missing.append("LLM_API_KEY")
    if missing:
        raise RuntimeError(
            "没有配置 " + "、".join(missing) + "；请在项目根 .env 里填写后重启服务。"
        )

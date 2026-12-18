# -*- coding: utf-8 -*-
"""数据处理脚本共用：项目根、.env 加载与路径解析。"""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_env() -> None:
    """读取项目根 .env，只补充进程里尚未设置的变量。"""
    path = ROOT / ".env"
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not key:
            continue
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


load_env()


def data_dir() -> Path:
    """数据目录：V5_DATA_DIR 优先，否则项目内 新数据。"""
    raw = os.environ.get("V5_DATA_DIR") or "新数据"
    path = Path(raw)
    return path if path.is_absolute() else ROOT / path


def graph_path() -> Path:
    """Kùzu 图路径：V5_GRAPH_PATH 优先，默认项目内相对 ASCII 路径。

    相对路径会先把工作目录切到项目根（Kùzu 打不开含中文的绝对路径）。
    """
    raw = os.environ.get("V5_GRAPH_PATH") or "v5_export/kuzu/v5.kuzu"
    path = Path(raw)
    if not path.is_absolute():
        os.chdir(ROOT)
        return Path(raw)
    if any(ord(ch) > 127 for ch in str(path)):
        raise RuntimeError(
            f"Kùzu 图路径不能含中文：{path}；请将 V5_GRAPH_PATH 设为相对路径或纯 ASCII 绝对路径"
        )
    return path

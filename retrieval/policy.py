"""V5 角色策略：V4 角色卡是唯一来源，检索层只负责按角色过滤。"""
from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv() -> None:
    """把项目根 .env 补充进 os.environ（不覆盖已设置的进程变量）。"""
    path = ROOT / ".env"
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key:
            os.environ.setdefault(key, value.strip().strip('"').strip("'"))


_load_dotenv()
ROLES_PATH = ROOT / "agent" / "roles_v5.json"


@lru_cache(maxsize=1)
def load_roles() -> dict[str, dict[str, Any]]:
    return json.loads(ROLES_PATH.read_text(encoding="utf-8"))


def roles() -> list[str]:
    return list(load_roles())


def role_names() -> dict[str, str]:
    return {key: cfg.get("role_label") or key for key, cfg in load_roles().items()}


def role_config(role: str) -> dict[str, Any]:
    roles_map = load_roles()
    if role not in roles_map:
        raise ValueError(f"没有这个角色：{role}（有 {'、'.join(roles_map)}）")
    return roles_map[role]


def allowed_doc_permissions(role: str) -> list[str]:
    return list(role_config(role).get("doc_permissions") or [])


def doc_permission_sql(role: str) -> tuple[str, list[Any]]:
    """返回可以拼进 SQL 的权限条件。

    `permission IS NULL` 永远可见；角色卡里的 doc_permissions 是额外可见的
    特殊权限（目前 V5 只有 `hr`）。条件的列名固定为 permission，调用方
    不要把这个字符串当用户输入。
    """
    perms = allowed_doc_permissions(role)
    if perms:
        return "(permission IS NULL OR permission = ANY(%s))", [perms]
    return "permission IS NULL", []


def can_see_doc_permission(role: str, permission: str | None) -> bool:
    return permission is None or permission in allowed_doc_permissions(role)


def allowed_doc_types(role: str) -> list[str]:
    """角色卡可选的文档类型白名单；空列表或 * 表示不限类型。"""
    raw = role_config(role).get("doc_types") or []
    types = [str(item) for item in raw if str(item).strip()]
    return [] if not types or "*" in types else types


def doc_type_sql(role: str) -> tuple[str, list[Any]]:
    types = allowed_doc_types(role)
    if not types:
        return "", []
    return "doc_type = ANY(%s)", [types]


def can_see_doc_type(role: str, doc_type: str | None) -> bool:
    types = allowed_doc_types(role)
    return not types or str(doc_type or "") in types


def graph_labels(role: str) -> list[str] | None:
    labels = role_config(role).get("graph_labels") or []
    if "*" in labels:
        return None
    return list(labels)


def can_see_graph_label(role: str, label: str) -> bool:
    allowed = graph_labels(role)
    return allowed is None or label in allowed


def redact_attributes(role: str, label: str, attrs: dict[str, Any]) -> dict[str, Any]:
    denied = set(
        (role_config(role).get("redact_attributes") or {}).get(label) or []
    )
    denied.update({"_id", "_label", "_key", "_src", "_dst"})
    return {key: value for key, value in attrs.items() if key not in denied}

"""记录 agent 真正执行过的工具调用，供答案适配器生成引用和 trace。"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class ToolCallRecord:
    index: int
    name: str
    args: dict[str, Any]
    result: dict[str, Any] | None
    elapsed_ms: int
    ok: bool
    error: str | None = None


@dataclass
class EvidenceCollector:
    calls: list[ToolCallRecord] = field(default_factory=list)

    def record(
        self,
        name: str,
        args: dict[str, Any],
        result: dict[str, Any] | None,
        elapsed_ms: int,
        ok: bool,
        error: str | None = None,
    ) -> None:
        self.calls.append(
            ToolCallRecord(
                index=len(self.calls) + 1,
                name=name,
                args=dict(args),
                result=result,
                elapsed_ms=elapsed_ms,
                ok=ok,
                error=error,
            )
        )

    def merge(self, other: "EvidenceCollector") -> None:
        """把另一条（并行预检索用的）collector 按顺序并入当前记录。"""
        for call in other.calls:
            self.calls.append(
                ToolCallRecord(
                    index=len(self.calls) + 1,
                    name=call.name,
                    args=dict(call.args),
                    result=call.result,
                    elapsed_ms=call.elapsed_ms,
                    ok=call.ok,
                    error=call.error,
                )
            )

    def results_for(self, name: str) -> list[dict[str, Any]]:
        return [
            call.result
            for call in self.calls
            if call.name == name and call.result is not None
        ]

    def has_denied(self) -> bool:
        for call in self.calls:
            error = call.result.get("error") if call.result else None
            if error in {"denied", "not_visible"}:
                return True
        return False

    def has_ambiguous(self) -> bool:
        return any(
            call.result is not None and call.result.get("error") == "ambiguous"
            for call in self.calls
        )

    def succeeded_results(self) -> list[dict[str, Any]]:
        return [
            call.result
            for call in self.calls
            if call.result is not None and call.ok and not call.result.get("error")
        ]

"""P2.2a 通用表格工具的权限与投影测试（不需要数据库）。"""
from __future__ import annotations

import unittest

from agent import answer_adapter
from agent.collector import EvidenceCollector
from agent.lc_agent import _schema_type
from retrieval import tables_v5


class GenericRoleTest(unittest.TestCase):
    def test_non_boss_roles_are_denied(self) -> None:
        for role in ("sales", "admin", "rd"):
            self.assertEqual(tables_v5.find_rows(role, "contract")["error"], "denied")
            self.assertEqual(
                tables_v5.aggregate(role, "contract", "total_amount", "sum")["error"],
                "denied",
            )
            self.assertEqual(
                tables_v5.columns_info(role, "contract")["error"], "denied"
            )
            self.assertEqual(tables_v5.allowed_tables(role), [])

    def test_bad_aggregate_op_is_rejected_before_query(self) -> None:
        result = tables_v5.aggregate("boss", "contract", "total_amount", "median")
        self.assertEqual(result["error"], "invalid_request")
        self.assertIn("count", result["note"])


class GenericProjectionTest(unittest.TestCase):
    def test_aggregate_result_projects_table_and_chart(self) -> None:
        collector = EvidenceCollector()
        collector.record(
            "aggregate",
            {"table": "contract", "column": "total_amount", "op": "sum", "group_by": ["status"]},
            {
                "tool": "aggregate",
                "table_name": "contract",
                "rows": [
                    {"status": "验收中", "值": 61694503},
                    {"status": "已到期", "值": 41220000},
                ],
                "table": {
                    "title": "contract · SUM(total_amount)",
                    "columns": ["status", "值"],
                    "rows": [["验收中", 61694503], ["已到期", 41220000]],
                },
                "chart": {
                    "type": "bar",
                    "title": "contract · SUM(total_amount)",
                    "categories": ["验收中", "已到期"],
                    "series": [{"name": "SUM(total_amount)", "data": [61694503, 41220000]}],
                },
                "n": 2,
                "source": "PG:v5.contract",
                "table_name": "contract",
                "note": "测试",
            },
            9,
            True,
        )
        result = answer_adapter.project(
            {"结论": "合同金额按状态汇总。", "依据": [], "没有的": ""},
            collector,
            "req-table",
            "lc",
        )
        self.assertEqual(
            [block["type"] for block in result["blocks"]].count("chart"), 1
        )
        self.assertEqual(
            [block["type"] for block in result["blocks"]].count("table"), 1
        )
        self.assertEqual(result["citations"][0]["kind"], "table")
        self.assertEqual(result["citations"][0]["source"], "PG:v5.contract")


class SchemaTypeTest(unittest.TestCase):
    def test_nullable_array_and_object(self) -> None:
        array_schema = {
            "anyOf": [
                {"type": "array", "items": {"type": "string"}},
                {"type": "null"},
            ]
        }
        object_schema = {"anyOf": [{"type": "object"}, {"type": "null"}]}
        self.assertEqual(_schema_type(array_schema), list[str])
        self.assertEqual(_schema_type(object_schema), dict)


if __name__ == "__main__":
    unittest.main()

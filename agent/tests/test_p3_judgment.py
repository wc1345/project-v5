"""P3 判断类工具（verify / profile / compare / assess）的离线契约测试。"""
from __future__ import annotations

import unittest
from unittest import mock

from agent import agent_v4, answer_adapter
from agent.collector import EvidenceCollector
from retrieval import judgment_v5, metrics_v5, policy, tables_v5


class ClaimParsingTest(unittest.TestCase):
    def test_extract_number_with_units(self) -> None:
        parsed = judgment_v5.extract_claim_number("2026 Q3 营业收入 4,964.5 万元")
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["value"], 4964.5)
        self.assertEqual(parsed["unit"], "万")
        parsed = judgment_v5.extract_claim_number("2026Q3 市场部执行率 115.0%")
        self.assertEqual(parsed["value"], 115.0)
        self.assertEqual(parsed["unit"], "%")
        parsed = judgment_v5.extract_claim_number("现在在职员工 148 人")
        self.assertEqual(parsed["value"], 148.0)
        self.assertEqual(parsed["unit"], "人")

    def test_split_names(self) -> None:
        self.assertEqual(
            judgment_v5._split_names("字节跳动, 美团、中国移动；字节跳动"),
            ["字节跳动", "美团", "中国移动"],
        )

    def test_parse_where(self) -> None:
        self.assertEqual(judgment_v5._parse_where({"status": "执行中"}), {"status": "执行中"})
        self.assertEqual(
            judgment_v5._parse_where("status=执行中 contract_id=HT-0001"),
            {"status": "执行中", "contract_id": "HT-0001"},
        )
        with self.assertRaises(ValueError):
            judgment_v5._parse_where("status")


class VerifyLogicTest(unittest.TestCase):
    def test_aggregate_verify_ok_and_mismatch(self) -> None:
        fake = {
            "tool": "aggregate",
            "rows": [{"值": 49645000}],
            "n": 1,
            "source": "PG:v5.contract",
            "note": "test",
        }
        with mock.patch.object(tables_v5, "aggregate", return_value=fake):
            ok = judgment_v5.verify(
                "2026 Q3 营收 4,964.5 万元",
                "contract.total_amount",
                "boss",
                op="sum",
            )
            self.assertTrue(ok["ok"])
            bad = judgment_v5.verify(
                "2026 Q3 营收 5,000 万元",
                "contract.total_amount",
                "boss",
                op="sum",
            )
            self.assertFalse(bad["ok"])
            # 含「约」的说法按 2% 容差
            approx = judgment_v5.verify(
                "约 5,000 万元",
                "contract.total_amount",
                "boss",
                op="sum",
            )
            self.assertTrue(approx["ok"])

    def test_aggregate_denied_is_not_swallowed(self) -> None:
        fake = {"tool": "aggregate", "error": "denied", "note": "表不在白名单"}
        with mock.patch.object(tables_v5, "aggregate", return_value=fake):
            result = judgment_v5.verify("合同 147 份", "contract", "admin", op="count")
        self.assertIsNone(result["ok"])
        self.assertEqual(result["error"], "denied")

    def test_metric_verify_prefers_named_row(self) -> None:
        result = {
            "tool": "ask",
            "intent": "budget_execution",
            "unit": "%",
            "total": 83.8,
            "rows": [
                {"部门": "市场部", "预算(万元)": 471.98, "实际(万元)": 542.77, "执行率(%)": 115.0},
                {"部门": "财务部", "预算(万元)": 173.69, "实际(万元)": 126.49, "执行率(%)": 72.8},
            ],
        }
        with mock.patch.object(metrics_v5, "ask_metric", return_value=result):
            ok = judgment_v5.verify("2026Q3 市场部执行率 115.0%", "budget_execution", "admin")
        self.assertTrue(ok["ok"])
        self.assertEqual(ok["table_value"], 115.0)

    def test_redacted_column_is_denied_before_query(self) -> None:
        result = judgment_v5.verify(
            "HT-0001 合同金额 200 万元",
            "contract.total_amount",
            "rd",
            where={"contract_id": "HT-0001"},
            op="sum",
        )
        self.assertIsNone(result["ok"])
        self.assertEqual(result["error"], "denied")
        self.assertIn("脱敏", result["note"])

    def test_metric_resolution_aliases(self) -> None:
        self.assertEqual(metrics_v5.resolve_metric("revenue_by_line"), "revenue_by_line")
        self.assertEqual(metrics_v5.resolve_metric("分产品线营收"), "revenue_by_line")
        self.assertEqual(metrics_v5.resolve_metric("在职员工人数"), "headcount")
        self.assertIsNone(metrics_v5.resolve_metric("不存在的指标"))


class JudgmentRoleWiringTest(unittest.TestCase):
    def test_all_roles_have_new_tools(self) -> None:
        for role in ("boss", "sales", "admin", "rd"):
            tools = policy.load_roles()[role]["tools"]
            for tool in ("verify", "profile", "compare", "assess"):
                self.assertIn(tool, tools)

    def test_prompt_lists_enabled_tools_only(self) -> None:
        cat = {
            "classes": [],
            "predicates": [],
            "docs_visible": {},
            "docs_hidden": [],
            "hidden_classes": 0,
        }
        for role in ("boss", "rd", "admin"):
            cfg = policy.load_roles()[role]
            prompt = agent_v4._base_prompt(role, cfg, cat)
            self.assertIn("verify", prompt)
            self.assertIn("profile", prompt)
            self.assertIn("compare", prompt)
            self.assertIn("assess", prompt)
        minimal = dict(policy.load_roles()["boss"])
        minimal["tools"] = ["describe", "search_docs", "ask_kg"]
        prompt = agent_v4._base_prompt("boss", minimal, cat)
        self.assertNotIn("`verify`", prompt)
        self.assertNotIn("`profile`", prompt)


class JudgmentProjectionTest(unittest.TestCase):
    def test_verify_projection_sets_verified_and_table(self) -> None:
        collector = EvidenceCollector()
        collector.record(
            "verify",
            {"claim": "2026 Q3 营收 4,964.5 万元", "metric": "revenue_by_line"},
            {
                "tool": "verify",
                "ok": True,
                "claim_value": 4964.5,
                "claim_unit": "万",
                "table_value": 4964.5,
                "unit": "万元",
                "metric_title": "分产品线营收 · total",
                "source": "revenue_monthly",
                "rows": [{"项": "说法", "值": "4,964.5 万元"}],
                "table": {
                    "title": "数值核对 · 分产品线营收",
                    "columns": ["项", "值"],
                    "rows": [["说法", "4,964.5 万元"], ["重算值", "4,964.5 万元"], ["是否一致", "一致"]],
                },
                "n": 1,
                "note": "对上了",
            },
            8,
            True,
        )
        result = answer_adapter.project(
            {"结论": "2026 Q3 营收 4,964.5 万元，核对一致。", "依据": [], "没有的": ""},
            collector,
            "req-verify",
            "lc",
        )
        self.assertEqual(result["status"], "verified")
        tables = [b for b in result["blocks"] if b["type"] == "table"]
        self.assertEqual(len(tables), 1)
        self.assertEqual(result["citations"][0]["kind"], "metric")

    def test_profile_projection_adds_graph_citation(self) -> None:
        collector = EvidenceCollector()
        collector.record(
            "profile",
            {"name": "字节跳动"},
            {
                "tool": "profile",
                "entity": {"id": "CUS-0001", "type": "customer", "label_cn": "客户", "name": "字节跳动"},
                "facts": [
                    {"subject": "字节跳动", "rel": "tier", "object": "标杆KA", "source": "Kuzu:customer.tier"}
                ],
                "groups": [{"rel": "tier", "n": 1, "items": []}],
                "n": 1,
                "note": "test",
                "graph": {
                    "center": {"id": "CUS-0001", "label": "字节跳动", "type": "customer"},
                    "nodes": [],
                    "edges": [],
                    "stats": {"nodes": 0, "edges": 0},
                },
            },
            4,
            True,
        )
        result = answer_adapter.project(
            {"结论": "字节跳动是标杆KA 客户。", "依据": [], "没有的": ""},
            collector,
            "req-profile",
            "lc",
        )
        self.assertEqual(result["citations"][0]["kind"], "graph")
        self.assertIn("graph", result)

    def test_detail_projects_to_paragraphs(self) -> None:
        collector = EvidenceCollector()
        result = answer_adapter.project(
            {
                "结论": "2026 Q3 营收 4,964.5 万元。",
                "说明": "解决方案贡献 1,886.5 万元，占比最高。\nGPU 算力 1,588.7 万元，毛利率 38.5%。",
                "依据": [],
                "没有的": "",
            },
            collector,
            "req-detail",
            "lc",
        )
        paragraphs = [b["text"] for b in result["blocks"] if b["type"] == "paragraph"]
        self.assertEqual(paragraphs[0], "解决方案贡献 1,886.5 万元，占比最高。")
        self.assertIn("GPU 算力", paragraphs[1])

    def test_compare_projection_adds_table(self) -> None:
        collector = EvidenceCollector()
        collector.record(
            "compare",
            {"names": "字节跳动,美团", "dimension": "tier"},
            {
                "tool": "compare",
                "source": "Kuzu v5",
                "rows": [["字节跳动", "tier", "标杆KA", "Kuzu:customer.tier"]],
                "table": {
                    "title": "tier · 横向对照（2 个实体）",
                    "columns": ["实体", "关系/字段", "值", "出处"],
                    "rows": [["字节跳动", "tier", "标杆KA", "Kuzu:customer.tier"]],
                },
                "n": 2,
                "note": "test",
            },
            6,
            True,
        )
        result = answer_adapter.project(
            {"结论": "两家客户层级不同。", "依据": [], "没有的": ""},
            collector,
            "req-compare",
            "lc",
        )
        self.assertEqual([b["type"] for b in result["blocks"]].count("table"), 1)
        self.assertEqual(result["citations"][0]["kind"], "table")


if __name__ == "__main__":
    unittest.main()

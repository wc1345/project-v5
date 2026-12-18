"""P2.1 指标语义层与投影的离线测试。"""
from __future__ import annotations

import unittest

from agent import answer_adapter
from agent.collector import EvidenceCollector
from retrieval import metrics_v5


class IntentTest(unittest.TestCase):
    def test_four_core_intents(self) -> None:
        self.assertEqual(
            metrics_v5.detect_intent("2026 Q3 各产品线营收")["intent"],
            "revenue_by_line",
        )
        top = metrics_v5.detect_intent("现在 Top 5 客户是谁")
        self.assertEqual(top["intent"], "top_customers")
        self.assertEqual(top["limit"], 5)
        head = metrics_v5.detect_intent("现在有多少在职员工")
        self.assertEqual(head["intent"], "headcount")
        self.assertIsNone(head.get("group_by"))
        dept = metrics_v5.detect_intent("各部门人数")
        self.assertEqual(dept["intent"], "headcount")
        self.assertEqual(dept.get("group_by"), "department")
        self.assertEqual(
            metrics_v5.detect_intent("合同状态分布")["intent"],
            "contract_status",
        )

    def test_role_gates(self) -> None:
        self.assertTrue(metrics_v5.can_answer("boss", "revenue_by_line"))
        self.assertTrue(metrics_v5.can_answer("admin", "headcount"))
        self.assertFalse(metrics_v5.can_answer("admin", "revenue_by_line"))
        self.assertTrue(metrics_v5.can_answer("admin", "budget_execution"))
        self.assertFalse(metrics_v5.can_answer("admin", "api_usage"))
        self.assertTrue(metrics_v5.can_answer("rd", "api_usage"))
        self.assertTrue(metrics_v5.can_answer("rd", "gpu_utilization"))
        self.assertFalse(metrics_v5.can_answer("rd", "budget_execution"))
        self.assertTrue(metrics_v5.can_answer("sales", "top_customers"))
        self.assertTrue(metrics_v5.can_answer("sales", "contract_status"))
        self.assertEqual(
            metrics_v5.supported_for("sales"),
            ["Top 客户营收", "合同状态分布", "销售本人经营金额"],
        )

    def test_new_metric_intents(self) -> None:
        self.assertEqual(metrics_v5.detect_intent("2026 Q3 各产品线毛利率")["intent"], "gross_margin")
        self.assertEqual(
            metrics_v5.detect_intent("2026 Q3 各部门预算执行情况")["intent"],
            "budget_execution",
        )
        self.assertEqual(
            metrics_v5.detect_intent("2026年11月 API 调用量与错误率")["intent"],
            "api_usage",
        )
        self.assertEqual(
            metrics_v5.detect_intent("2026年11月 GPU 利用率")["intent"],
            "gpu_utilization",
        )

    def test_product_line_customers_intent(self) -> None:
        q = "NLP 行业解决方案这个业务线目前都服务哪些公司"
        self.assertEqual(
            metrics_v5.detect_intent(q)["intent"], "product_line_customers"
        )
        self.assertTrue(metrics_v5.can_answer("boss", "product_line_customers"))
        self.assertFalse(metrics_v5.can_answer("sales", "product_line_customers"))
        self.assertIsNone(metrics_v5.detect_intent("各产品线的订单总金额")["intent"])

    def test_sales_metrics_require_employee_binding(self) -> None:
        for question in (
            "我名下 Top 5 客户",
            "我名下合同状态分布",
            "我名下营收、回款和订单金额",
        ):
            result = metrics_v5.ask(question, "sales")
            self.assertEqual(result["error"], "denied")
            self.assertIn("employee_id", result["note"])


class MetricProjectionTest(unittest.TestCase):
    def test_table_chart_blocks_and_metric_citation(self) -> None:
        collector = EvidenceCollector()
        collector.record(
            "ask",
            {"q": "2026 Q3 各产品线营收"},
            {
                "tool": "ask",
                "intent": "revenue_by_line",
                "metric": "分产品线营收",
                "title": "分产品线营收",
                "source": "revenue_monthly",
                "unit": "万元",
                "rows": [
                    {"产品线": "解决方案", "营收(万元)": 1886.5},
                    {"产品线": "GPU算力", "营收(万元)": 1588.7},
                ],
                "table": {
                    "title": "2026 Q3 各产品线营收",
                    "columns": ["产品线", "营收（万元）"],
                    "rows": [["解决方案", 1886.5], ["GPU算力", 1588.7]],
                },
                "chart": {
                    "type": "bar",
                    "title": "2026 Q3 各产品线营收",
                    "categories": ["解决方案", "GPU算力"],
                    "series": [{"name": "营收", "data": [1886.5, 1588.7]}],
                    "unit": "万元",
                },
                "n": 2,
                "note": "2026 Q3 按 business_line 汇总。",
            },
            20,
            True,
        )
        result = answer_adapter.project(
            {"结论": "2026 Q3 解决方案 1,886.5 万元，GPU 算力 1,588.7 万元。", "依据": [], "没有的": ""},
            collector,
            "req-metric",
            "lc",
        )
        charts = [block for block in result["blocks"] if block["type"] == "chart"]
        tables = [block for block in result["blocks"] if block["type"] == "table"]
        self.assertEqual(len(charts), 1)
        self.assertEqual(len(tables), 1)
        self.assertEqual(charts[0]["spec"]["refs"], ["c1"])
        self.assertEqual(tables[0]["spec"]["refs"], ["c1"])
        self.assertEqual(result["citations"][0]["kind"], "metric")
        self.assertEqual(result["citations"][0]["source"], "revenue_monthly")
        self.assertEqual(result["status"], "analysis")

    def test_duplicate_metric_tool_calls_are_projected_once(self) -> None:
        collector = EvidenceCollector()
        payload = {
            "tool": "ask",
            "intent": "headcount",
            "metric": "在职员工人数",
            "title": "在职员工人数",
            "source": "employee.status",
            "rows": [{"统计口径": "在职员工", "在职人数": 148}],
            "table": {
                "title": "在职员工人数",
                "columns": ["统计口径", "在职人数"],
                "rows": [["在职员工", 148]],
            },
            "chart": None,
            "n": 1,
            "note": "测试",
        }
        collector.record("ask", {"q": "现在有多少在职员工"}, payload, 5, True)
        collector.record("ask", {"q": "现在有多少在职员工"}, payload, 6, True)
        result = answer_adapter.project(
            {"结论": "在职员工 148 人。", "依据": [], "没有的": ""},
            collector,
            "req-dup",
            "lc",
        )
        tables = [block for block in result["blocks"] if block["type"] == "table"]
        self.assertEqual(len(tables), 1)
        self.assertEqual(len([c for c in result["citations"] if c["kind"] == "metric"]), 1)


if __name__ == "__main__":
    unittest.main()

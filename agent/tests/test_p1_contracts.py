"""不启动真实模型也能跑的第一阶段契约测试：
角色映射、文档/图谱权限，以及 V4 答案到 AgentResult 的投影。
"""
from __future__ import annotations

import unittest

from agent import answer_adapter
from agent.collector import EvidenceCollector
from retrieval import policy


class RolePolicyTest(unittest.TestCase):
    def test_four_roles_only(self) -> None:
        self.assertEqual(set(policy.roles()), {"boss", "sales", "admin", "rd"})
        self.assertNotIn("pm", policy.load_roles())

    def test_document_permissions(self) -> None:
        self.assertFalse(policy.can_see_doc_permission("sales", "hr"))
        self.assertFalse(policy.can_see_doc_permission("rd", "hr"))
        self.assertTrue(policy.can_see_doc_permission("admin", "hr"))
        self.assertTrue(policy.can_see_doc_permission("boss", "hr"))
        self.assertTrue(policy.can_see_doc_permission("sales", None))

    def test_graph_label_permissions(self) -> None:
        self.assertTrue(policy.can_see_graph_label("sales", "customer"))
        self.assertFalse(policy.can_see_graph_label("sales", "employee"))
        self.assertFalse(policy.can_see_graph_label("admin", "hardware_failure"))
        self.assertTrue(policy.can_see_graph_label("boss", "anything"))

    def test_field_redaction(self) -> None:
        attrs = {"contract_id": "HT-0001", "total_amount": 2000000, "status": "执行中"}
        self.assertEqual(
            policy.redact_attributes("rd", "contract", attrs),
            {"contract_id": "HT-0001", "status": "执行中"},
        )
        self.assertEqual(
            policy.redact_attributes("boss", "contract", attrs),
            attrs,
        )


class AnswerAdapterTest(unittest.TestCase):
    def _search_collector(self) -> EvidenceCollector:
        collector = EvidenceCollector()
        collector.record(
            "search_docs",
            {"q": "HT-0001"},
            {
                "tool": "search_docs",
                "hits": [
                    {
                        "chunk_id": "contracts/HT-0001#s1",
                        "doc_id": "contracts/HT-0001",
                        "doc": "contracts/HT-0001",
                        "section": "第二条",
                        "text": "2.1 合同总金额：人民币 2,000,000.00 元（大写：贰佰万元整）。",
                        "source_file": "contracts/HT-0001.pdf",
                        "permission": None,
                    }
                ],
                "n": 1,
            },
            12,
            True,
        )
        return collector

    def test_answer_projection_and_real_evidence(self) -> None:
        collector = self._search_collector()
        collector.record(
            "ask_kg",
            {"name": "HT-0001"},
            {
                "tool": "ask_kg",
                "entity": {
                    "id": "HT-0001",
                    "type": "contract",
                    "label_cn": "合同",
                    "name": "字节跳动·框架合同·2025-01（HT-0001）",
                },
                "facts": [
                    {
                        "subject": "字节跳动·框架合同·2025-01（HT-0001）",
                        "rel": "total_amount",
                        "object": 2000000.0,
                        "source": "Kuzu:contract.total_amount",
                    }
                ],
                "n": 1,
                "note": "test",
                "graph": {
                    "center": {"id": "HT-0001", "label": "HT-0001", "type": "contract"},
                    "nodes": [],
                    "edges": [],
                    "stats": {"nodes": 0, "edges": 0},
                },
            },
            23,
            True,
        )
        answer = {
            "结论": "HT-0001 合同金额为 200 万元。",
            "倾向": "有，合同总金额与图谱一致。",
            "反向": "未见相反材料。",
            "依据": [
                {"文档": "contracts/HT-0001", "原文": "2.1 合同总金额：人民币 2,000,000.00 元（大写：贰佰万元整）。"}
            ],
            "没有的": "附件一服务清单原文未在可见文档中检索到。",
            "trace": [],
        }
        result = answer_adapter.project(answer, collector, "req-test", "lc")

        self.assertEqual(result["status"], "analysis")
        self.assertEqual(result["blocks"][0]["type"], "headline")
        self.assertEqual(result["blocks"][0]["text"], "HT-0001 合同金额为 200 万元。")
        self.assertIn("graph", result)
        self.assertEqual(result["graph"]["center"]["id"], "HT-0001")
        self.assertEqual(result["debug"]["mode"], "lc")
        self.assertEqual({c["kind"] for c in result["citations"]}, {"document", "graph"})
        evidence = [b["text"] for b in result["blocks"] if b["type"] == "paragraph"]
        self.assertTrue(any("2,000,000.00" in text and "[[" in text for text in evidence))
        self.assertTrue(any("边界与未覆盖" == b.get("title") for b in result["blocks"]))

    def test_unverified_model_evidence_is_not_made_a_citation(self) -> None:
        collector = self._search_collector()
        answer = {
            "结论": "测试结论",
            "依据": [{"文档": "模型自己编的文档", "原文": "不存在的引文"}],
            "没有的": "",
        }
        result = answer_adapter.project(answer, collector, "req-test", "hand")
        self.assertNotIn("模型自己编的文档", [c["title"] for c in result["citations"]])
        evidence = [b["text"] for b in result["blocks"] if b["type"] == "paragraph"]
        self.assertTrue(any("contracts/HT-0001" in text for text in evidence))

    def test_denied_status(self) -> None:
        collector = EvidenceCollector()
        collector.record(
            "ask_kg",
            {"name": "EMP-0001"},
            {"tool": "ask_kg", "error": "not_visible", "facts": [], "n": 0},
            5,
            True,
        )
        result = answer_adapter.project(
            {"结论": "这个实体不在我的可见范围。", "依据": [], "没有的": "角色权限限制"},
            collector,
            "req-test",
            "lc",
        )
        self.assertEqual(result["status"], "denied")
        self.assertEqual(result["citations"], [])


if __name__ == "__main__":
    unittest.main()

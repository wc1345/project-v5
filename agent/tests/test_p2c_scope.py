"""P2.2c-3b 销售图谱/文档范围的无数据库门禁测试。"""
from __future__ import annotations

import unittest

from retrieval import sales_scope


class SalesScopeGateTest(unittest.TestCase):
    def test_shared_labels_and_unbound_sales(self) -> None:
        self.assertTrue(sales_scope.graph_visible("boss", "contract", "HT-0001"))
        self.assertTrue(
            sales_scope.graph_visible("sales", "product_line", "PL-0001")
        )
        self.assertFalse(
            sales_scope.graph_visible("sales", "contract", "HT-0010")
        )

    def test_doc_scope_without_employee_is_empty(self) -> None:
        owner, names = sales_scope.doc_scope("")
        self.assertEqual(owner, "")
        self.assertEqual(names, [])


if __name__ == "__main__":
    unittest.main()

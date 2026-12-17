"""个人账号密码哈希测试（不需要数据库）。"""
from __future__ import annotations

import unittest

from agent.auth import hash_password, verify_password


class PasswordHashTest(unittest.TestCase):
    def test_pbkdf2_roundtrip_and_rejects_wrong_password(self) -> None:
        stored = hash_password("demo", iterations=1000)
        self.assertTrue(stored.startswith("pbkdf2_sha256$1000$"))
        self.assertTrue(verify_password("demo", stored))
        self.assertFalse(verify_password("wrong", stored))

    def test_same_password_gets_different_salt(self) -> None:
        self.assertNotEqual(
            hash_password("demo", iterations=1000),
            hash_password("demo", iterations=1000),
        )
        self.assertFalse(verify_password("demo", "not-a-hash"))


if __name__ == "__main__":
    unittest.main()

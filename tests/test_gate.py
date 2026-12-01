#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""人工确认闸门测试（Harness 版）。

验证：没有网页那一层带的 PAIBAN_HUMAN_CONFIRMED=1 时，智能体能跑的改班命令一律被挡住。
这 3 条不需要班表数据：闸门在读取数据之前就生效。
"""
import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GATE_TEXT = "只能由人在网页上点"


def run(args, confirmed):
    env = dict(os.environ)
    env.pop("PAIBAN_HUMAN_CONFIRMED", None)
    if confirmed:
        env["PAIBAN_HUMAN_CONFIRMED"] = "1"
    p = subprocess.run([sys.executable, str(ROOT / "paiban.py")] + args, cwd=ROOT,
                       capture_output=True, text=True, env=env)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


class GateTest(unittest.TestCase):
    def test_resolve_blocked_without_human(self):
        code, out = run(["resolve", "S01", "A0001", "r1"], confirmed=False)
        self.assertNotEqual(code, 0)
        self.assertIn(GATE_TEXT, out)

    def test_apply_blocked_without_human(self):
        code, out = run(["apply", "S01", "A"], confirmed=False)
        self.assertNotEqual(code, 0)
        self.assertIn(GATE_TEXT, out)

    def test_reply_blocked_without_human(self):
        code, out = run(["reply", "S01", "A0001", "1"], confirmed=False)
        self.assertNotEqual(code, 0)
        self.assertIn(GATE_TEXT, out)

    def test_confirmed_passes_the_gate(self):
        # 带了闸门变量就不该再报“只能由人在网页上点”；后面因为没数据失败是正常的
        code, out = run(["resolve", "S01", "A0001", "r1"], confirmed=True)
        self.assertNotIn(GATE_TEXT, out)


if __name__ == "__main__":
    unittest.main()

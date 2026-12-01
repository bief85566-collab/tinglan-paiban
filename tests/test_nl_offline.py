#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""nl_assistant.py 的离线单元测试（不调用大模型、不改任何结果文件）。"""

import os
import sys
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import nl_assistant as nl  # noqa: E402

META = nl.load_meta("S01")


def parse(text):
    return nl.parse_text(text, META, offline=True)


class RuleParseTests(unittest.TestCase):
    def test_leave_full_day(self):
        it, ok, source = parse("E01 周四全天请假")
        self.assertTrue(ok)
        self.assertEqual(source, "本地规则")
        self.assertEqual(it["action"], "leave")
        self.assertEqual(it["staff"], "E01")
        self.assertEqual(it["date"], "2026-09-17")
        self.assertEqual(it["part"], "全天")
        self.assertEqual(
            nl.build_event_args(it),
            ["event", "S01", "leave", "E01", "2026-09-17", "全天"],
        )

    def test_leave_afternoon(self):
        it, ok, _ = parse("E02 周三下午请假")
        self.assertTrue(ok)
        self.assertEqual(it["part"], "下午")
        self.assertEqual(it["date"], "2026-09-16")

    def test_add_with_time(self):
        it, ok, _ = parse("周三 14:00 新增复测")
        self.assertTrue(ok)
        self.assertEqual(it["action"], "add")
        self.assertEqual(it["time"], "14:00")
        self.assertEqual(it["project"], "复测")
        self.assertEqual(
            nl.build_event_args(it),
            ["event", "S01", "add", "2026-09-16", "14:00", "复测"],
        )

    def test_add_afternoon_chinese_time(self):
        it, ok, _ = parse("周五下午两点加一个听力评估")
        self.assertTrue(ok)
        self.assertEqual(it["date"], "2026-09-18")
        self.assertEqual(it["time"], "14:00")
        self.assertEqual(it["project"], "听力评估")

    def test_late(self):
        it, ok, _ = parse("A0037 迟到 20 分钟")
        self.assertTrue(ok)
        self.assertEqual(it["appointment"], "A0037")
        self.assertEqual(it["minutes"], 20)
        self.assertEqual(
            nl.build_event_args(it),
            ["event", "S01", "late", "A0037", "20"],
        )

    def test_overrun_chinese_minutes(self):
        it, ok, _ = parse("A0037 超时二十分钟")
        self.assertTrue(ok)
        self.assertEqual(it["action"], "overrun")
        self.assertEqual(it["minutes"], 20)

    def test_room_type_without_id(self):
        it, ok, _ = parse("测听室周三不可用")
        self.assertFalse(ok)
        self.assertEqual(it["action"], "room")
        self.assertIn("room", it["missing"])

    def test_room(self):
        it, ok, _ = parse("W01 周三不可用")
        self.assertTrue(ok)
        self.assertEqual(it["action"], "room")
        self.assertEqual(it["room"], "W01")
        self.assertEqual(
            nl.build_event_args(it),
            ["event", "S01", "room", "W01", "2026-09-16"],
        )


class ClarifyTests(unittest.TestCase):
    def test_missing_staff(self):
        it, ok, _ = parse("周四全天请假")
        self.assertFalse(ok)
        self.assertIn("staff", it["missing"])
        self.assertIn("E01", it["clarify"])

    def test_missing_part(self):
        it, ok, _ = parse("E01 周四请假")
        self.assertFalse(ok)
        self.assertIn("part", it["missing"])
        self.assertIn("全天", it["clarify"])

    def test_unknown_action(self):
        it, ok, _ = parse("今天天气不错")
        self.assertFalse(ok)
        self.assertEqual(it["action"], "unknown")
        self.assertIn("没听懂", it["clarify"])

    def test_next_week_not_guessed(self):
        it, ok, _ = parse("E01 下周三全天请假")
        self.assertFalse(ok)
        self.assertIsNone(it["date"])
        self.assertIn("date", it["missing"])

    def test_unknown_appointment(self):
        it, ok, _ = parse("A0099 迟到 20 分钟")
        self.assertFalse(ok)
        self.assertIn("A0099", it["clarify"])

    def test_unknown_staff(self):
        it, ok, _ = parse("E09 周四全天请假")
        self.assertFalse(ok)
        self.assertIn("E09", it["clarify"])


class ConfigTests(unittest.TestCase):
    def test_key_strips_smart_quotes(self):
        with mock.patch.dict(os.environ, {"PAIBAN_LLM_API_KEY": "‘sk-abc’"}, clear=False):
            cfg = nl.llm_config()
            self.assertEqual(cfg["key"], "sk-abc")


class JsonTests(unittest.TestCase):
    def test_extract_fenced_json(self):
        obj = nl.extract_json_object('```json\n{"action":"leave"}\n```')
        self.assertEqual(obj["action"], "leave")

    def test_cn2int(self):
        self.assertEqual(nl.cn2int("二十"), 20)
        self.assertEqual(nl.cn2int("三十五"), 35)
        self.assertEqual(nl.cn2int("十"), 10)
        self.assertIsNone(nl.cn2int("abc"))


if __name__ == "__main__":
    unittest.main(verbosity=2)

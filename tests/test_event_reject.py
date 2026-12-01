#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""临时变动：店长不采纳推荐方案，不能当作没发生（中期版本新增）。
不采纳 → 给成本第二低的方案 → 再不采纳 → 再下一个 → 都不要 → “这件事还没处理”（不能发布）→ 可以重新看方案，或标记取消。"""
import json, os, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]
SCENARIO = r'''
import json, os, subprocess, sys
sys.path.insert(0, os.getcwd())
def run(*a):
    env = dict(os.environ, PAIBAN_HUMAN_CONFIRMED="1")
    p = subprocess.run([sys.executable, "paiban.py"] + list(a), capture_output=True, text=True, env=env)
    assert p.returncode == 0, p.stdout + p.stderr
    return p.stdout
run("schedule", "S01")
for g in ("A0028", "A0039", "A0040", "A0042"):
    run("resolve", "S01", g, "skip")
run("publish", "S01", "--confirm")
import web.app as A, web.agent as AG
AG.setup(A)
week = A._dataset_week("S01")
data = AG.load("S01")
ctx = AG.Ctx("S01", week, "S01", {"id": "t", "steps": [], "mode": "测试"}, data)
r = AG.t_plan_change(ctx, type="leave", staff="E02", date="周四", part="全天")
plans = sorted((p["cost"], p["key"]) for p in r["plans"] if not p["bad"])
AG.t_propose(ctx, [{"action": "apply_plan", "plan": plans[0][1], "why": "成本最低"}])
AG.save("S01", data)
seen, msgs = [], []
for _ in range(len(plans) + 1):
    op = [p for p in AG.state("S01", week)["proposals"] if p["kind"] in ("apply", "event_open")]
    if not op: break
    p = op[0]
    seen.append(p["kind"] + ":" + p.get("plan", ""))
    if p["kind"] == "event_open":
        try:
            A.action_publish({"store": "S01", "confirm": True}, "manager"); blocked = ""
        except ValueError as e:
            blocked = str(e)
        pend_before = bool(A.read_state("S01").get("pending"))
        m = AG.decide("S01", week, p["id"], "accept")["message"]          # 重新看一遍方案
        again = [x.get("plan") for x in AG.state("S01", week)["proposals"] if x["kind"] == "apply"]
        q = [x for x in AG.state("S01", week)["proposals"] if x["kind"] == "apply"][0]
        AG.decide("S01", week, q["id"], "accept")                         # 这次采纳
        break
    msgs.append(AG.decide("S01", week, p["id"], "reject")["message"])
st = A.read_state("S01")
print("JSON:" + json.dumps({"plans": [k for _, k in plans], "seen": seen, "msgs": msgs, "blocked": blocked, "pendBefore": pend_before,
                            "again": again, "pendAfter": bool(st.get("pending")), "events": len(st.get("events", []))}, ensure_ascii=False))
'''


class EventReject(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = Path(tempfile.mkdtemp(prefix='tinglan_event_'))
        for name in ('paiban.py', 'ontology_tables.py', 'nl_assistant.py'):
            shutil.copy2(SRC / name, tmp / name)
        shutil.copytree(SRC / '数据', tmp / '数据', ignore=shutil.ignore_patterns('S0?-2*'))
        shutil.copytree(SRC / 'web', tmp / 'web', ignore=shutil.ignore_patterns('__pycache__'))
        for d in ('skills', 'skills_网页'):
            if (SRC / d).is_dir():
                shutil.copytree(SRC / d, tmp / d)
        (tmp / 'scenario.py').write_text(SCENARIO, encoding='utf-8')
        env = {k: v for k, v in os.environ.items() if k not in ('DEEPSEEK_API_KEY', 'DASHSCOPE_API_KEY', 'ARK_API_KEY', 'PAIBAN_LLM_API_KEY', 'PAIBAN_HUMAN_CONFIRMED')}
        env['PAIBAN_NOW'] = '2026-09-13 08:00'
        p = subprocess.run([sys.executable, 'scenario.py'], cwd=tmp, capture_output=True, text=True, env=env)
        line = next((l for l in p.stdout.splitlines() if l.startswith('JSON:')), None)
        assert line, p.stdout[-2000:] + p.stderr[-2000:]
        cls.R = json.loads(line[5:])

    def test_next_plan_after_reject(self):
        """每不采纳一个，就给下一个（成本从低到高），不重复"""
        R = self.R
        applied = [s.split(':')[1] for s in R['seen'] if s.startswith('apply:')]
        self.assertEqual(applied, R['plans'])
        self.assertTrue(all('放进“待你确认”' in m for m in R['msgs']))

    def test_all_rejected_still_open(self):
        """都不要：这件事还在，不能发布；可以重新看方案"""
        R = self.R
        self.assertEqual(R['seen'][-1], 'event_open:')
        self.assertTrue(R['pendBefore'])
        self.assertIn('还没定方案', R['blocked'])
        self.assertTrue(R['again'])
        self.assertFalse(R['pendAfter'])
        self.assertEqual(R['events'], 1)


if __name__ == '__main__':
    unittest.main()

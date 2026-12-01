#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""发布闸门：已经排进这一周、但客服还没告诉顾客确切时间的（上周顺延来的、加急插单），也挡发布（中期版本新增）。
告诉顾客 → 客服记下“顾客说可以” → 店长核对 → 才能发布。"""
import json, os, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]
SCENARIO = r'''
import json, os, subprocess, sys
sys.path.insert(0, os.getcwd())
def run(*a, ok=True):
    env = dict(os.environ, PAIBAN_HUMAN_CONFIRMED="1")
    p = subprocess.run([sys.executable, "paiban.py"] + list(a), capture_output=True, text=True, env=env)
    if ok: assert p.returncode == 0, p.stdout + p.stderr
    return p.returncode, p.stdout + p.stderr
run("schedule", "S01")
for g in ("A0028", "A0039", "A0040", "A0042"):
    run("resolve", "S01", g, "skip")
slots = json.loads(run("urgent", "S01", "复测", "C099", "--json")[1].strip().splitlines()[-1])["slots"]
d, t = slots[0]["d"], slots[0]["when"].split("|")[1].split("–")[0]
run("urgent", "S01", "复测", "C099", "--apply", d, t)
import web.app as A
k1 = A.overview("S01")["kpi"]
c1, o1 = run("publish", "S01", "--confirm", ok=False)
uid = next(r["id"] for r in A.read_state("S01")["rebook"] if r.get("kind") == "inform")
run("reply", "S01", uid, "1")
k2 = A.overview("S01")["kpi"]
try:
    A.action_publish({"store": "S01", "confirm": True}, "manager"); b2 = ""
except ValueError as e:
    b2 = str(e)
A.action_desk_ack({"store": "S01"}, "manager")
r3 = A.action_publish({"store": "S01", "confirm": True}, "manager")
print("JSON:" + json.dumps({"toInform1": k1["toInform"], "pub1": c1, "out1": o1[-300:], "toInform2": k2["toInform"], "b2": b2, "pub3": r3.get("ok")}, ensure_ascii=False))
'''


class InformGate(unittest.TestCase):
    def test_inform_blocks_publish(self):
        tmp = Path(tempfile.mkdtemp(prefix='tinglan_inform_'))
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
        self.assertTrue(line, p.stdout[-2000:] + p.stderr[-2000:])
        R = json.loads(line[5:])
        self.assertEqual(R['toInform1'], 1)
        self.assertNotEqual(R['pub1'], 0)                 # 还没告诉顾客：发布被挡
        self.assertIn('还没被告知', R['out1'])
        self.assertEqual(R['toInform2'], 0)
        self.assertIn('还没确认', R['b2'])                 # 客服记下了，店长还没核对：还挡
        self.assertTrue(R['pub3'])                       # 店长核对后：可以发布


if __name__ == '__main__':
    unittest.main()

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""“这单现在怎样”说法一致性测试（中期版本新增）。

背景：同一个状态在不同情况下意思不一样（比如“待顾客确认”可能是给了顾客几个时段，也可能一个时段都没给、只是问顾客哪些时间方便）。
以前查询工具把原来那个已经排不上的时间当成“time”交给大模型，大模型就说成“已经给顾客这个时间、等顾客确认”。
这里每种情况各造一单，检查：程序的统一说法（appt_state）、智能体查到的数据、程序写的状态行，三者不矛盾。
另外测：客服助手锁定“正在跟进”的顾客；客服记录要店长确认后才能发布。
在临时文件夹的子进程里跑，不碰真实数据，也不和其他测试互相影响。
"""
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
run("schedule", "S01")
run("resolve", "S01", "A0028", "r1")     # 给顾客 3 个时段，先留第 1 个
run("resolve", "S01", "A0039", "ask")    # 一个时段都不给，问顾客哪些时间方便
run("resolve", "S01", "A0040", "next")   # 建议顺延下周，在问顾客
run("resolve", "S01", "A0042", "r1")
run("reply", "S01", "A0042", "wait")     # 顾客都不方便，愿意候补原时间
import paiban as P
import web.app as A, web.agent as AG
AG.setup(A)
st = A.read_state("S01")
cur = {a["id"]: a for a in st["cur"]["a"]}
booked = next(a["id"] for a in st["cur"]["a"] if a["res"] == "已分配")
out = {"booked": booked, "state": {}, "q": {}, "day": None}
for i in [booked, "A0028", "A0039", "A0040", "A0042"]:
    out["state"][i] = P.appt_state(st, cur[i])
ctx = AG.Ctx("S01", A._dataset_week("S01"), "S01", {"steps": []}, AG.load("S01"))
for i in [booked, "A0028", "A0039", "A0040", "A0042"]:
    out["q"][i] = AG.q_appointment(ctx, i)
out["day"] = AG.q_day(ctx, cur["A0028"]["date"])
out["block"] = AG.status_block("S01", "A0039 和 A0028 都要看一下")
# 没接大模型时的固定回答也走同一套说法，不能报错
out["fixed"] = [AG.answer_fixed(ctx, q) for q in ("A0039 现在什么情况？", "A0028 现在什么情况？", "E02 这周排了什么？", "%s 有哪些预约？" % cur["A0028"]["date"][5:])]
# 客服：先说 A0039，后面不说编号
r1 = AG.desk_chat("S01", "A0039 联系上了")
f1 = (AG.desk_state("S01")["focus"] or {}).get("id")
r2 = AG.desk_chat("S01", "顾客说都可以，你们看着办")
out["focus"] = {"after_named": f1, "second_answer": r2["answer"], "second_staged": [x["id"] for x in r2["staged"]]}
# 客服记下 A0028 选第 1 个 → 店长没确认就发布要被挡
run("reply", "S01", "A0028", "1")
recs = A.desk_records(A.read_state("S01"), "S01")
try:
    A.action_publish({"store": "S01", "confirm": True}, "manager"); blocked = ""
except ValueError as e:
    blocked = str(e)
# 店长在“待你确认”里逐件处理：A0042（候补）驳回 → 回到缺口、程序重新出建议；A0028 同意
week = A._dataset_week("S01")
reviews = [p for p in AG.state("S01", week)["proposals"] if p["kind"] == "review"]
rv = {p["appointment"]: p["id"] for p in reviews}
try:
    AG.decide("S01", week, rv["A0042"], "reject"); noreason = ""
except ValueError as e:
    noreason = str(e)
AG.decide("S01", week, rv["A0042"], "reject", reason="那个时间要留给老顾客")
st2 = A.read_state("S01"); a42 = next(x for x in st2["cur"]["a"] if x["id"] == "A0042")
props = AG.state("S01", week)["proposals"]
out["review"] = {"ids": sorted(rv), "noreason": noreason, "a42": a42["res"], "a42say": P.appt_state(st2, a42)["say"], "a42rebook": any(x["id"] == "A0042" for x in st2["rebook"]),
                 "a42resolve": any(p["kind"] == "resolve" and p["appointment"] == "A0042" for p in props),
                 "openReviews": sorted(p["appointment"] for p in props if p["kind"] == "review")}
AG.decide("S01", week, rv["A0028"], "accept")
# 驳回后：还没处理完、不能发布；客服重新记下顾客的回复 → 又回到店长“待你确认”；店长同意后才可以发布
k1 = A.overview("S01")["kpi"]
props1 = AG.state("S01", week)["proposals"]
run("reply", "S01", "A0042", "1")
props2 = AG.state("S01", week)["proposals"]
rv2 = next((p["id"] for p in props2 if p["kind"] == "review" and p["appointment"] == "A0042"), None)
if rv2:
    AG.decide("S01", week, rv2, "accept")
props3 = AG.state("S01", week)["proposals"]
out["loop"] = {"pendingAfterReject": k1["pending"], "publishAfterReject": any(p["kind"] == "publish" for p in props1),
               "reviewBack": bool(rv2), "unackedEnd": [r["id"] for r in A.unacked_records("S01")],
               "kindsEnd": sorted({p["kind"] for p in props3})}
ack = {"acked": [i for i in ("A0028",) if not any(r["id"] == i for r in A.unacked_records("S01"))]}
try:
    A.action_publish({"store": "S01", "confirm": True}, "manager"); after = ""
except ValueError as e:
    after = str(e)
out["ack"] = {"records": [(r["id"], r["acked"]) for r in recs], "blocked": blocked, "acked": ack["acked"], "after": after,
              "left": [r["id"] for r in A.unacked_records("S01")]}
print("JSON:" + json.dumps(out, ensure_ascii=False))
'''


class StatusMeaning(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = Path(tempfile.mkdtemp(prefix='tinglan_status_'))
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

    def test_codes(self):
        s = self.R['state']
        self.assertEqual(s[self.R['booked']]['code'], 'booked')
        self.assertEqual(s['A0028']['code'], 'offered')
        self.assertEqual(s['A0039']['code'], 'ask')
        self.assertEqual(s['A0040']['code'], 'next_ask')
        self.assertEqual(s['A0042']['code'], 'waitlist')

    def test_ask_gives_no_slot(self):
        """问顾客哪些时间方便：没有给顾客任何时段，不能出现“上门时间 / 留着的时段”"""
        s, q = self.R['state']['A0039'], self.R['q']['A0039']
        self.assertIn('没有给顾客任何时段', s['say'])
        self.assertEqual((s['visit'], s['held'], s['offered']), ('', '', []))
        self.assertNotIn('time', q)
        self.assertEqual((q['visitTime'], q['heldSlot'], q['offeredSlots']), ('', '', []))
        self.assertTrue(all(h['offered'] == [] for h in q['noticeHistory']))

    def test_only_booked_has_visit_time(self):
        for i, s in self.R['state'].items():
            self.assertEqual(bool(s['visit']), s['code'] == 'booked', i)
            self.assertEqual(self.R['q'][i]['status'], s['say'], i)

    def test_offered_is_not_final(self):
        s = self.R['state']['A0028']
        self.assertEqual(len(s['offered']), 3)
        self.assertTrue(s['held'])
        self.assertIn('还没选', s['say'])
        day = self.R['day']
        row = next(x for e in day['staff'] for x in e['appointments'] if x['id'] == 'A0028')
        self.assertNotIn('time', row)
        self.assertIn('还没选', row['now'])

    def test_not_settled_words(self):
        for i in ('A0039', 'A0040', 'A0042'):
            self.assertNotIn('已排上', self.R['state'][i]['say'], i)
        self.assertIn('还没定', self.R['state']['A0040']['say'])

    def test_fixed_answers(self):
        """没接大模型时：问某一单 / 某个员工 / 某一天，都能答，不报错，说法和程序一致"""
        f = self.R['fixed']
        self.assertTrue(all(x and '出错' not in x for x in f), f)
        self.assertIn('没有给顾客任何时段', f[0])
        self.assertIn('还没选', f[1])

    def test_status_block(self):
        b = self.R['block']
        self.assertIn('以这里为准', b)
        self.assertIn('A0039', b)
        self.assertIn('A0028', b)

    def test_desk_focus(self):
        f = self.R['focus']
        self.assertEqual(f['after_named'], 'A0039')
        self.assertNotIn('你没说是哪一位', f['second_answer'])
        self.assertTrue(set(f['second_staged']) <= {'A0039'})

    def test_review_in_todo(self):
        """客服记下的处理出现在“待你确认”：驳回要写理由；驳回后没处理完、直接退回给客服"""
        v = self.R['review']
        self.assertEqual(v['ids'], ['A0028', 'A0042'])
        self.assertIn('理由', v['noreason'])
        self.assertEqual(v['a42'], '待顾客确认')        # 没处理完：退回给客服重新联系顾客
        self.assertTrue(v['a42rebook'])
        self.assertFalse(v['a42resolve'])                # 不用店长再采纳一次缺口建议
        self.assertIn('店长驳回过', v['a42say'])
        self.assertEqual(v['openReviews'], ['A0028'])

    def test_reject_loop(self):
        """驳回 → 没处理完、不能发布 → 客服重新记下 → 又回到店长“待你确认” → 同意"""
        L = self.R['loop']
        self.assertGreaterEqual(L['pendingAfterReject'], 1)
        self.assertFalse(L['publishAfterReject'])
        self.assertTrue(L['reviewBack'])
        self.assertEqual(L['unackedEnd'], [])
        self.assertNotIn('review', L['kindsEnd'])

    def test_manager_ack_before_publish(self):
        a = self.R['ack']
        self.assertIn(('A0028', False), [tuple(x) for x in a['records']])
        self.assertIn('还没确认', a['blocked'])
        self.assertIn('A0028', a['acked'])
        self.assertNotIn('还没确认', a['after'])
        self.assertEqual(a['left'], [])


if __name__ == '__main__':
    unittest.main()

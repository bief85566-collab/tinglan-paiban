#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""经营看板测试（2026-11-26 新增）。

检查：
1. 成本单价按人力部公式和文献数字算得对（时薪 = 12 × 月薪 ÷ (52 × 44)）；
2. 指标口径：满足率 = 按原时间排上 ÷ 本周预约；顺延、取消、改约分开数；变动成本 = 次数 × 现有权重；
3. 看板只读：算一遍指标，state.json 一个字节都不变；
4. 网页接口 metrics() 和 paiban.dashboard() 给的是同一份数。
在临时文件夹的子进程里跑，不碰真实数据。
"""
import json, os, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]

SCENARIO = r'''
import hashlib, json, os, subprocess, sys
sys.path.insert(0, os.getcwd())
def run(*a):
    env = dict(os.environ, PAIBAN_HUMAN_CONFIRMED="1")
    p = subprocess.run([sys.executable, "paiban.py"] + list(a), capture_output=True, text=True, env=env)
    assert p.returncode == 0, p.stdout + p.stderr
    return p.stdout
import paiban as P
out = {"prices": P.unit_prices(), "pricesHi": P.unit_prices({"aud_wage": 6000}), "pricesRefill": P.unit_prices({"refill": 1}), "pricesRecall1": P.unit_prices({"recall_days": 1}), "pricesHigh": P.unit_prices({k: v for k, v in P.COST_SCENARIOS["high"].items() if k != "name"}), "pricesLow": P.unit_prices({k: v for k, v in P.COST_SCENARIOS["low"].items() if k != "name"})}
run("schedule", "S01")
st = P.load_state("S01")
gaps = [a["id"] for a in st["cur"]["a"] if a["res"] == "缺口"]
m0 = P.week_metrics("S01")
h0 = hashlib.md5(open(os.path.join("结果", "S01", "state.json"), "rb").read()).hexdigest()
P.dashboard("S01"); run("metrics", "S01")
h1 = hashlib.md5(open(os.path.join("结果", "S01", "state.json"), "rb").read()).hexdigest()
out.update({"gaps": gaps, "m0": m0, "readonly": h0 == h1, "total": len(st["cur"]["a"])})
run("resolve", "S01", gaps[0], "next")      # 顺延到下周
run("resolve", "S01", gaps[1], "skip")      # 顾客取消
out["m1"] = P.week_metrics("S01")
import web.app as A
out["api"] = A.metrics("S01")["weeks"][-1]["cost"] == P.dashboard("S01")["weeks"][-1]["cost"]
# 一键采纳：剩下的缺口建议一次采纳，算 1 次操作、N 件
import web.agent as AG
AG.setup(A)
week = A._dataset_week("S01")
AG.state("S01", week)
g0 = P.week_metrics("S01")["manager"]
r = AG.decide_all("S01", week)
A._log_manager_op("S01", week, "一键采纳推荐", r["accepted"], "")
A._log_manager_op("S01", week, "逐件确认", 1, "accept")
g1 = P.week_metrics("S01")["manager"]
out["gate"] = {"accepted": r["accepted"], "before": g0, "after": g1}
# 先改约、后来又换人：造一个“发布版本”快照，里面某张已排上的单由另一个人做、时间相同 → 现在换了人，要多算一次换人
import copy
st = P.load_state("S01")
a = next(x for x in st["cur"]["a"] if x["res"] == "已分配" and not x.get("orig"))
other = next(e for e in st["cur"]["s"][a["date"]] if e != a["p"])
snap = copy.deepcopy(st["cur"]); next(x for x in snap["a"] if x["id"] == a["id"])["p"] = other
st["VERS"] = {"1": {"cur": snap, "t": "", "notes": []}}
json.dump(st, open(os.path.join("结果", "S01", "state.json"), "w", encoding="utf-8"), ensure_ascii=False)
m2 = P.week_metrics("S01")
out["chain"] = {"id": a["id"], "move": m2["cost"]["ids"]["move"], "moveBefore": out["m1"]["cost"]["ids"]["move"]}
print("JSON:" + json.dumps(out, ensure_ascii=False))
'''


class Metrics(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = Path(tempfile.mkdtemp(prefix='tinglan_metrics_'))
        for name in ('paiban.py', 'ontology_tables.py', 'nl_assistant.py'):
            shutil.copy2(SRC / name, tmp / name)
        shutil.copytree(SRC / '数据', tmp / '数据', ignore=shutil.ignore_patterns('S0?-2*'))
        shutil.copytree(SRC / 'web', tmp / 'web', ignore=shutil.ignore_patterns('__pycache__'))
        (tmp / 'scenario.py').write_text(SCENARIO, encoding='utf-8')
        env = {k: v for k, v in os.environ.items() if k not in ('DEEPSEEK_API_KEY', 'DASHSCOPE_API_KEY', 'ARK_API_KEY', 'PAIBAN_LLM_API_KEY', 'PAIBAN_HUMAN_CONFIRMED')}
        env['PAIBAN_NOW'] = '2026-09-13 08:00'
        p = subprocess.run([sys.executable, 'scenario.py'], cwd=tmp, capture_output=True, text=True, env=env)
        line = next((l for l in p.stdout.splitlines() if l.startswith('JSON:')), None)
        assert line, p.stdout[-2000:] + p.stderr[-2000:]
        cls.R = json.loads(line[5:])

    def test_hourly_formula(self):
        """人力部公式：时薪 = 12 × 月薪 ÷ (52 × 44)；改班只算店长协调（加班默认 0），离职替换成本已经去掉"""
        hourly = 12 * 5522 / (52 * 44)
        t = {x['label']: x for x in self.R['prices']['shift']['terms']}
        self.assertEqual(set(t), {'店长协调（听力师时薪代理）', '加班费'})
        self.assertAlmostEqual(t['店长协调（听力师时薪代理）']['value'], round(hourly / 4, 2), places=2)
        self.assertEqual(t['加班费']['value'], 0)
        self.assertTrue(all(x['layer'] == 'base' for x in t.values()))

    def test_recall_extra_pay(self):
        """叫回额外出勤工资待企业确认：默认 0 不计入；填 1 天时 = 日薪 12 × 月薪 ÷ (52 × 5)"""
        t = {x['label']: x['value'] for x in self.R['prices']['recall']['terms']}
        self.assertEqual(t['额外出勤工资（待企业确认）'], 0)
        t1 = {x['label']: x['value'] for x in self.R['pricesRecall1']['recall']['terms']}
        self.assertAlmostEqual(t1['额外出勤工资（待企业确认）'], round(12 * 5522 / (52 * 5), 2), places=2)

    def test_two_layers(self):
        """基础成本只有工资时间；爽约、时段空置、流失都在风险估算里"""
        P = self.R['prices']
        for k, v in P.items():
            self.assertAlmostEqual(v['total'], round(v['base'] + v['risk'], 2), places=2)
        for k in ('shift', 'recall', 'move'):
            self.assertEqual(P[k]['risk'], 0)
        t = {x['label']: x for x in P['rebook']['terms']}
        self.assertEqual(t['客服沟通']['layer'], 'base')
        self.assertAlmostEqual(t['爽约造成的时段损失']['value'], round(0.062 * 90, 2), places=2)
        self.assertAlmostEqual(t['顾客流失风险']['value'], round(0.02 * 450 * 1.30, 2), places=2)
        self.assertEqual(P['cancel']['base'], 0)

    def test_scenarios_and_refill(self):
        """低风险情景不算流失；高风险情景取消单价 = S$90 + 30% × 450 × 1.3 = S$265.5；时段总能补上时，时段损失为 0"""
        self.assertAlmostEqual(self.R['pricesHigh']['cancel']['total'], 265.5, places=2)
        self.assertAlmostEqual(self.R['pricesLow']['cancel']['total'], 90, places=2)
        self.assertAlmostEqual(self.R['prices']['cancel']['total'], 90 + 0.10 * 450 * 1.3, places=2)
        rf = {x['label']: x['value'] for x in self.R['pricesRefill']['rebook']['terms']}
        self.assertEqual(rf['爽约造成的时段损失'], 0)
        self.assertEqual(self.R['pricesRefill']['cancel']['terms'][0]['value'], 0)
        P = self.R['prices']
        self.assertLess(P['rebook']['total'], P['carry']['total'])
        self.assertLess(P['carry']['total'], P['cancel']['total'])

    def test_params_adjustable(self):
        self.assertGreater(self.R['pricesHi']['shift']['total'], self.R['prices']['shift']['total'])
        self.assertEqual(self.R['pricesHi']['rebook']['total'], self.R['prices']['rebook']['total'])

    def test_fresh_schedule(self):
        m, n = self.R['m0'], self.R['total']
        c = m['customer']
        self.assertEqual(c['total'], n)
        self.assertEqual(c['atOrig'] + c['open'], n)               # 刚排完：要么按原时间排上，要么还是缺口
        self.assertAlmostEqual(c['satisfy'], round(c['atOrig'] / n, 4))
        self.assertEqual(c['open'], len(self.R['gaps']))
        self.assertEqual(m['beforeAfter'], {'before': len(self.R['gaps']), 'after': len(self.R['gaps'])})
        self.assertEqual(m['cost']['weighted'], 0)
        self.assertEqual(m['cost']['amount'], 0)
        self.assertEqual(sum(m['reasons'].values()), len(self.R['gaps']))
        b = m['baseline']                                        # 初始排班草稿：刚排完时和现在一样
        self.assertEqual((b['total'], b['open'], b['booked']), (n, len(self.R['gaps']), n - len(self.R['gaps'])))
        self.assertAlmostEqual(b['util'], m['labor']['util'], places=3)
        self.assertEqual(b['laterEvents'], 0)

    def test_readonly(self):
        self.assertTrue(self.R['readonly'])

    def test_after_handling(self):
        m, g = self.R['m1'], self.R['gaps']
        k = m['cost']
        self.assertEqual(k['ids']['carry'], [g[0]])
        self.assertEqual(k['ids']['cancel'], [g[1]])
        self.assertEqual(m['customer']['open'], len(g) - 2)
        self.assertEqual(m['beforeAfter']['after'], len(g) - 2)
        w = k['weights']
        expect = (k['counts']['shift'] + k['counts']['recall']) * w['shift'] + k['counts']['move'] * w['move'] + (k['counts']['rebook'] + k['counts']['carry'] + k['counts']['cancel']) * w['rebook']
        self.assertEqual(k['weighted'], expect)
        P = self.R['prices']
        self.assertAlmostEqual(k['base'], round(sum(k['counts'][x] * P[x]['base'] for x in k['counts']), 2), places=1)
        self.assertAlmostEqual(k['risk'], round(sum(k['counts'][x] * P[x]['risk'] for x in k['counts']), 2), places=1)
        self.assertAlmostEqual(k['amount'], round(k['base'] + k['risk'], 2), places=2)
        sc = k['scenarios']
        self.assertEqual(sc['default']['amount'], k['amount'])
        self.assertLessEqual(sc['low']['risk'], sc['default']['risk'])
        self.assertLessEqual(sc['default']['risk'], sc['high']['risk'])
        self.assertEqual(sc['low']['base'], k['base'])               # 情景只动风险，不动基础成本
        self.assertEqual(m['handling'].get('顺延到以后'), 1)
        b, c = m['baseline'], m['customer']                      # 处理后：初始草稿不变，AI 优化后少了缺口
        self.assertEqual(b['open'], len(g))
        self.assertEqual(c['arranged'], c['booked'] + k['counts']['carry'])
        self.assertEqual(c['booked'], c['atOrig'] + len(set(k['ids']['rebook'])))
        self.assertEqual(m['handling'].get('顾客取消'), 1)

    def test_rebook_then_move_counts_both(self):
        """同一单先在一个版本里排好，后来换了人（时间不变）：要算一次换人，不能被吞掉"""
        c = self.R['chain']
        self.assertNotIn(c['id'], c['moveBefore'])
        self.assertIn(c['id'], c['move'])

    def test_gate_one_click(self):
        """一键采纳 N 件：件数 +N，操作次数只 +1；有操作记录后就按记录算"""
        g = self.R['gate']
        self.assertFalse(g['before']['gateLogged'])
        self.assertTrue(g['after']['gateLogged'])
        self.assertEqual(g['after']['gateItems'], g['accepted'] + 1)
        self.assertEqual(g['after']['gateClicks'], 2)
        self.assertNotIn('avgWaitMin', g['after'])

    def test_api_same_numbers(self):
        self.assertTrue(self.R['api'])


if __name__ == '__main__':
    unittest.main()

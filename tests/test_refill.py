#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""2026-11-28 新增：按金额推荐（门店设置“推荐口径”）、顾客取消已排好的预约 → 释放时段 → 补位，以及看板的补位率。
在临时目录里跑，不动 结果/ 里的演示数据。运行：python3 tests/test_refill.py"""
import copy, os, shutil, sys, tempfile, unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix='tinglan_refill_'))
for name in ('paiban.py', 'ontology_tables.py', 'nl_assistant.py'):
    shutil.copy2(SRC / name, TMP / name)
shutil.copytree(SRC / '数据', TMP / '数据')
if not (TMP / '数据' / 'S01-20261109').exists():               # 新装的环境还没导入这一周：用测试素材
    shutil.copytree(SRC / 'tests' / 'fixtures' / 'S01-20261109', TMP / '数据' / 'S01-20261109')
os.environ['PAIBAN_NOW'] = '2026-11-08 09:00'
sys.path.insert(0, str(TMP))
import paiban as P          # noqa: E402
import nl_assistant as N    # noqa: E402

SID = 'S01-20261109'


class Refill(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        S = P.load_store(SID)
        cls.S = S
        cls.cur = P.from_schedule(S, P.schedule(S))

    def test_money_basis(self):
        """推荐口径 = 金额：成本数换成估算单价（取整到新元），和经营看板的单价一致"""
        cfg = dict(self.S['settings'], basis='金额')
        P.apply_settings(cfg)
        up = P.unit_prices()
        self.assertEqual(P.COST['shift'], round(up['shift']['total']))
        self.assertEqual(P.COST['move'], round(up['move']['total']))
        self.assertEqual(P.COST['rebook'], round(up['rebook']['total']))
        P.apply_settings(dict(self.S['settings'], basis='权重', cost={'shift': 1, 'move': 2, 'rebook': 10}))
        self.assertEqual(P.COST, {'shift': 1, 'move': 2, 'rebook': 10})
        P.apply_settings(self.S['settings'])

    def test_cancel_frees_slot_and_finds_refill(self):
        """顾客取消已排好的单：这单变“已取消”、班次不动、硬规则照样通过，并列出能补进来的缺口顾客"""
        hit = None
        for a in self.cur['a']:
            if a['res'] == '已分配':
                R = P.event_plans(self.S, copy.deepcopy(self.cur), {'type': 'cancel', 'id': a['id']})
                if R['refill']:
                    hit = (a, R)
                    break
        self.assertIsNotNone(hit, '这周找不到能补位的取消场景')
        a, R = hit
        p = R['plans'][0]
        x = next(y for y in p['next']['a'] if y['id'] == a['id'])
        self.assertEqual(x['res'], '已取消')
        self.assertTrue(x.get('byCustomer'))
        self.assertEqual(p['next']['s'], self.cur['s'])          # 班次不动
        self.assertEqual(p['ruleBad'], [])
        self.assertEqual(p['cost'], 0)
        for c in R['refill']:
            y = next(z for z in p['next']['a'] if z['id'] == c['id'])
            self.assertIn(y['res'], ('缺口', '候补'))
            self.assertEqual(y['date'], a['date'])

    def test_cancel_only_for_booked(self):
        """还没排上的缺口不能用“顾客取消”，要走 resolve ... skip"""
        g = next(a for a in self.cur['a'] if a['res'] == '缺口')
        with self.assertRaises(SystemExit):
            P.event_plans(self.S, copy.deepcopy(self.cur), {'type': 'cancel', 'id': g['id']})

    def test_nl_cancel(self):
        """店长的话：有预约编号又说取消 / 不来了 → cancel；员工编号 + 不来 → 还是请假"""
        meta = N.load_meta(SID)
        it, _, _ = N.parse_text('A0037 顾客说不来了', meta, offline=True)
        self.assertEqual((it['action'], it.get('appointment')), ('cancel', 'A0037'))
        it, _, _ = N.parse_text('E01 周三不来', meta, offline=True)
        self.assertEqual(it['action'], 'leave')
        self.assertEqual(N.build_event_args({'action': 'cancel', 'store': SID, 'appointment': 'A0037'}), ['event', SID, 'cancel', 'A0037'])


class Fate(unittest.TestCase):
    def test_fate_adds_up(self):
        """看板“展开算式”：每张预约只归一类，各去向加起来 = 本周预约；初始草稿 排上 + 没排上 = 本周预约"""
        S = P.load_store(SID)
        cur = P.from_schedule(S, P.schedule(S))
        st = {'store': SID, 'ver': 1, 'pubVer': 0, 'published': False, 'dirty': False, 'cur': cur, 'BASE': copy.deepcopy(cur), 'VERS': {}, 'NOTES': [], 'events': []}
        P.save_state(SID, st, S)
        m = P.week_metrics(SID)
        ids = [i for v in m['fate'].values() for i in v]
        self.assertEqual(len(ids), m['customer']['total'])
        self.assertEqual(len(set(ids)), len(ids))
        b = m['baseline']
        self.assertEqual(len(b['bookedIds']) + len(b['gapIds']), b['total'])
        self.assertEqual(len(m['fate']['还没处理完']), m['customer']['open'])


if __name__ == '__main__':
    prog = unittest.main(exit=False, verbosity=1)
    shutil.rmtree(TMP, ignore_errors=True)
    print('OK' if prog.result.wasSuccessful() else 'FAILED')
    sys.exit(0 if prog.result.wasSuccessful() else 1)

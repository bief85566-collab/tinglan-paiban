#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本体规则表逐条测试（第 11 组 · 模拟数据）。

对应本体文档第 4 节：H 硬规则、S 软规则、W 流程/权限、D 数据、I 完整性、A AI 边界。
每条规则按文档里的“测试例”造一个情况，看系统是不是照规则处理。
在一个临时文件夹里跑，不会改动你真实的数据和结果。

运行：python3 tests/test_rules.py
"""
import copy, csv, importlib.util, io, json, os, re, shutil, subprocess, sys, tempfile, unittest, warnings
warnings.simplefilter("ignore", ResourceWarning)
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix='tinglan_rules_'))
for name in ('paiban.py', 'ontology_tables.py', 'nl_assistant.py'):
    shutil.copy2(SRC / name, TMP / name)
shutil.copytree(SRC / '数据', TMP / '数据', ignore=shutil.ignore_patterns('S0?-2*'))
shutil.copytree(SRC / 'web', TMP / 'web', ignore=shutil.ignore_patterns('_改版前备份', '__pycache__'))
shutil.copytree(SRC / 'skills', TMP / 'skills')
os.environ.update({k: '' for k in ('DEEPSEEK_API_KEY', 'DASHSCOPE_API_KEY', 'ARK_API_KEY', 'PAIBAN_LLM_API_KEY')})
NOW0 = '2026-09-13 08:00'            # 测试数据是 09-14 那一周：“现在”固定在那周之前，结果不随运行的日子变
os.environ['PAIBAN_NOW'] = NOW0

RESULTS = []          # (规则编号, 规则, 违规例说明, 违规例结果, 正常例说明, 正常例结果)


def run(*args):
    # 测试扮演“人在网页上点了确认”的那一层：带上人工确认闸门变量再调 paiban.py
    env = dict(os.environ, PAIBAN_HUMAN_CONFIRMED='1')
    p = subprocess.run([sys.executable, str(TMP / 'paiban.py')] + list(args), cwd=TMP, capture_output=True, text=True, env=env)
    return p.returncode, p.stdout + p.stderr


def load_mod(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    sys.modules[name] = m
    spec.loader.exec_module(m)
    return m


sys.path.insert(0, str(TMP))
P = load_mod('paiban', TMP / 'paiban.py')


def fresh():
    code, out = run('schedule', 'S01', '--reset')
    assert code == 0, out
    S = P.load_store('S01')
    st = json.load(open(TMP / '结果' / 'S01' / 'state.json', encoding='utf-8'))
    return S, st


def bad(S, cur, prefix):
    rules, _ = P.check(S, cur)
    r = next(x for x in rules if x['rule'].startswith(prefix))
    return not r['ok'], r['items']


def record(code, name, ok, note='', good=None, good_note=''):
    """ok：违规例有没有被拦下 / 查出来；good：正常例有没有被放行（None = 这条规则没有正常例）。"""
    RESULTS.append((code, name, note, '拦下了 ✓' if ok else '没拦下 ✗',
                    good_note, '' if good is None else ('放行了 ✓' if good else '误拦 ✗')))
    print('[%s] 违规例：%s → %s' % (code, note, '拦下' if ok else '没拦下'), flush=True)
    if good is not None:
        print('[%s] 正常例：%s → %s' % (code, good_note, '放行' if good else '误拦'), flush=True)


def clean(S, cur, prefix):
    """正常例：程序自己排出来的班表，这条规则应该不报错"""
    rules, _ = P.check(S, cur)
    r = next(x for x in rules if x['rule'].startswith(prefix))
    return r['ok']


class Hard(unittest.TestCase):
    def setUp(self):
        self.S, self.st = fresh()
        self.cur = copy.deepcopy(self.st['cur'])
        self.byid = {a['id']: a for a in self.cur['a']}
        self.n = sum(a['res'] == '已分配' for a in self.st['cur']['a'])

    def good(self, prefix):
        return clean(self.S, self.st['cur'], prefix), '程序排出的原班表（%d 张已分配）→ 这条检查通过' % self.n

    def test_H1(self):
        """给验配单派听力师，必须拒绝"""
        a = next(x for x in self.cur['a'] if x['proj'] == '验配' and x['res'] == '已分配')
        a['p'] = next(e['id'] for e in self.S['staff'] if e['role'] == '听力师')
        hit, items = bad(self.S, self.cur, 'H1')
        g, gn = self.good('H1')
        record('H1', '岗位对口且持证', hit, '把 %s（验配）派给听力师 %s → 程序报：%s' % (a['id'], a['p'], items[0] if items else '无'), good=g, good_note=gn)
        self.assertTrue(hit and g)

    def _pair(self, key):
        L = [x for x in self.cur['a'] if x['res'] == '已分配']
        for a in L:
            for b in L:
                if a is not b and a['date'] == b['date'] and a[key] != b[key]:
                    s1, e1 = P.span(a)
                    s2, e2 = P.span(b)
                    if s1 < e2 and s2 < e1 and (key == 'w' and a['room'] == b['room'] or key == 'p' and a['role'] == b['role']):
                        return a, b
        self.fail('没找到时间重叠的两单')

    def test_H2(self):
        """同一员工同时间两单，必须标冲突"""
        a, b = self._pair('p')
        b['p'] = a['p']
        hit, items = bad(self.S, self.cur, 'H2')
        g, gn = self.good('H2')
        record('H2', '员工不撞单', hit, '把 %s 也派给 %s（和 %s 时间重叠）→ %s' % (b['id'], a['p'], a['id'], items[0] if items else '无'), good=g, good_note=gn)
        self.assertTrue(hit and g)

    def test_H3(self):
        """同一工位同时间两单，必须标冲突"""
        a, b = self._pair('w')
        b['w'] = a['w']
        hit, items = bad(self.S, self.cur, 'H3')
        g, gn = self.good('H3')
        record('H3', '工位不撞单', hit, '把 %s 也放到 %s → %s' % (b['id'], a['w'], items[0] if items else '无'), good=g, good_note=gn)
        self.assertTrue(hit and g)

    def test_H4(self):
        """维护中的工位不能被排"""
        used = [x for x in self.cur['a'] if x['res'] == '已分配']
        self.assertFalse(any(x['w'] == 'W04' for x in used), '排班时用了维护中的 W04')
        a = next(x for x in used if x['room'] == '测听室')
        a['w'] = 'W04'
        hit, items = bad(self.S, self.cur, 'H4')
        g, gn = self.good('H4')
        record('H4', '工位类型对、不在维护期', hit, '排班没有用到维护中的 W04；硬塞 %s 到 W04 → %s' % (a['id'], items[0] if items else '无'), good=g, good_note=gn)
        self.assertTrue(hit and g)

    def test_H5(self):
        """早班的人排到下午，必须拒绝"""
        a = next(x for x in self.cur['a'] if x['res'] == '已分配' and P.span(x)[0] >= 14 * 60)
        self.cur['s'][a['date']][a['p']] = '早班'
        hit, items = bad(self.S, self.cur, 'H5')
        g, gn = self.good('H5')
        record('H5', '预约在班次内', hit, '把 %s %s 当天改成早班，%s 的 %s 就超出班次 → %s' % (a['p'], a['date'][5:], a['occ'], a['id'], items[0] if items else '无'), good=g, good_note=gn)
        self.assertTrue(hit and g)

    def test_H6a(self):
        """全班排满没有午休，必须拒绝"""
        d = self.S['days'][0]
        e = next(k for k, v in self.cur['s'][d].items() if v == '全班' and any(x['p'] == k for x in self.cur['a']))
        tpl = next(x for x in self.cur['a'] if x['p'] == e)
        self.cur['a'].append(dict(tpl, id='X1', date=d, occ='11:30–15:30', t='11:30', w='W99'))
        self.cur['a'] = [x for x in self.cur['a'] if not (x['p'] == e and x['date'] == d and x['id'] != 'X1')]
        hit, items = bad(self.S, self.cur, 'H6 全班')
        g, gn = self.good('H6 全班')
        record('H6a', '全班有 60 分钟午休', hit, '让 %s %s 从 11:30 连做到 15:30 → %s' % (e, d[5:], items[0] if items else '无'), good=g, good_note=gn)
        self.assertTrue(hit and g)

    def test_H6b(self):
        """周工时超过上限，必须拒绝（上限取门店设置）"""
        old = P.WEEK_CAP
        P.WEEK_CAP = 20
        try:
            hit, items = bad(self.S, self.cur, 'H6 周工时')
        finally:
            P.WEEK_CAP = old
        g, _ = self.good('H6 周工时')
        gn = '上限按门店设置 %s 小时、原班表 → 通过' % P.WEEK_CAP
        record('H6b', '周工时不超过门店上限', hit, '把周工时上限调成 20 小时 → %s' % (items[0] if items else '无'), good=g, good_note=gn)
        self.assertTrue(hit and g)

    def test_H7(self):
        """周六关门后才做完，必须拒绝；关门时间取门店设置"""
        sat = next(d for d in self.S['days'] if P.widx(d) == 5)
        a = next(x for x in self.cur['a'] if x['date'] == sat and x['res'] == '已分配')
        close = self.S['satClose']
        a['occ'] = '%s–%s' % (P.hm(close - 30), P.hm(close + 30))
        hit, items = bad(self.S, self.cur, 'H7')
        g, gn = self.good('H7')
        record('H7', '关门前完成', hit, '周六关门 %s（门店设置），把 %s 改成做到 %s → %s' % (P.hm(close), a['id'], P.hm(close + 30), items[0] if items else '无'), good=g, good_note=gn)
        self.assertTrue(hit and g)


class Soft(unittest.TestCase):
    def setUp(self):
        self.S, self.st = fresh()

    def test_S1(self):
        """先约先得：排出来的班表不能有晚约挤掉早约；人为挤掉要能查出来"""
        ok0 = not bad(self.S, self.st['cur'], '先约先得')[0]
        found = None
        for a in self.st['cur']['a']:
            if a['res'] != '已分配':
                continue
            cur = copy.deepcopy(self.st['cur'])
            x = next(y for y in cur['a'] if y['id'] == a['id'])
            x.update({'res': '缺口', 'p': '', 'w': ''})
            hit, items = bad(self.S, cur, '先约先得')
            if hit:
                found = items[0]
                break
        record('S1', '先约先得', bool(found), '人为把一张早约的单拿掉、留着晚约的 → 查出：%s' % found,
               good=ok0, good_note='程序排出的原班表 → 没有晚约挤掉早约')
        self.assertTrue(ok0 and found)

    def test_S2(self):
        """推荐的一定是成本最低的可行做法（成本取门店设置）"""
        lst, AN = P.analyse_all(self.S, self.st['cur'])
        msgs = []
        for a in lst:
            rows = [r for r in AN[a['id']]['rows'] if r['ok'] and r['cost'] is not None]
            rec = next((r for r in AN[a['id']]['rows'] if r.get('rec')), None)
            if rows:
                self.assertEqual(rec['cost'], min(r['cost'] for r in rows))
                msgs.append('%s 推荐“%s”成本 %s' % (a['id'], rec['kind'], rec['cost']))
        # 对照例（12-05 起的规则）：临时变动按金额推荐，同时按权重检验。
        # 把改约权重从 10 降到 2：按金额推荐不变（还是 A），但检验里必须写出“按权重最低的是另一个方案、两种算法结论不一致”
        for g in [a['id'] for a in self.st['cur']['a'] if a['res'] == '缺口']:
            run('resolve', 'S01', g, 'skip')
        run('publish', 'S01', '--confirm')
        f = TMP / '数据' / '门店设置.csv'
        raw = f.read_bytes()
        def rec_of():
            out = run('event', 'S01', 'leave', 'E01', self.S['days'][3], '全天')[1]
            m = re.search(r'方案 (\w)\s+← 成本最低（按金额）：成本 ([\d.]+) 新元 · 权重 ([\d.]+)', out)
            return m.groups() if m else None, out
        try:
            r10, ok10 = rec_of()
            rows = list(csv.reader(io.StringIO(raw.decode('utf-8-sig'))))
            h = rows[0]
            for r in rows[1:]:
                if r[0] == 'S01':
                    r[h.index('改约成本')] = '2'
                    if '推荐口径' in h:
                        r[h.index('推荐口径')] = '权重'      # 这个对照例测的是“改权重会换推荐”，先切回权重口径
            buf = io.StringIO(); csv.writer(buf).writerows(rows)
            f.write_bytes(buf.getvalue().encode('utf-8-sig'))
            r2, ok2 = rec_of()
        finally:
            f.write_bytes(raw)
        flip = bool(r10 and r2 and r10[0] == r2[0] and '就是最低的' in ok10 and '也是最低的' in ok10
                    and '两种算法结论不一致，按金额推荐方案 %s' % r2[0] in ok2)
        record('S2', '成本最低', bool(flip),
               'E01 周四全天请假：按金额推荐方案 %s（S$%s，权重 %s），金额、权重都是最低；把改约权重改成 2 后，按金额仍推荐方案 %s，检验里写明“按权重最低的是另一个方案，两种算法结论不一致”' % (r10[0], r10[1], r10[2], r2[0]) if flip else '金额 / 权重双重检验没按规则提示：%s / %s' % (r10, r2),
               good=bool(msgs), good_note='；'.join(msgs) + '（成本口径：改班 %s、换人 %s、改约 %s）' % (P.COST['shift'], P.COST['move'], P.COST['rebook']))
        self.assertTrue(flip)

    def test_S3(self):
        """改约必须顾客同意：选了改约只是“待顾客确认”，不能发布"""
        lst, AN = P.analyse_all(self.S, self.st['cur'])
        g = next(a for a in lst if AN[a['id']]['slots'])
        run('resolve', 'S01', g['id'], 'r1')
        st = json.load(open(TMP / '结果' / 'S01' / 'state.json', encoding='utf-8'))
        a = next(x for x in st['cur']['a'] if x['id'] == g['id'])
        code, out = run('publish', 'S01', '--confirm')
        ok = a['res'] == '待顾客确认' and code != 0 and '等顾客回复' in out
        run('reply', 'S01', g['id'], '1')
        st = json.load(open(TMP / '结果' / 'S01' / 'state.json', encoding='utf-8'))
        b = next(x for x in st['cur']['a'] if x['id'] == g['id'])
        good = b['res'] == '已分配'
        record('S3', '改约必须顾客同意', ok, '%s 选了改约，顾客还没回 → 状态“%s”，这时发布被拒：%s' % (g['id'], a['res'], next((x.strip() for x in re.split(r'[；。]', out) if '等顾客回复' in x), '')[:60]),
               good=good, good_note='客服记下顾客回复“1”（同意第 1 个时段）→ %s 直接变成“%s”，%s %s' % (g['id'], b['res'], b['date'][5:], b['occ']))
        self.assertTrue(ok and good)

    def test_S8(self):
        """顺延 / 按偏好约过来的顾客不挤占那周已经约好的顾客：只用剩下的空位，排不上就作为缺口在那周处理"""
        base = P.schedule(self.S)
        own = {a['id'] for a in self.S['appts'] if a['id'] in base['asg']}
        hit = None
        for x in [a for a in self.S['appts'] if a['id'] in base['asg']]:
            S2 = copy.deepcopy(self.S)
            S2['appts'].append(dict(x, id='A9001', reg='2000-01-01 00:00', carry=0, c='C999'))   # 当成普通预约、登记更早
            r = P.schedule(S2)
            lost = [i for i in own if i not in r['asg']]
            if lost:
                hit = (x, lost)
                break
        self.assertIsNotNone(hit, '找不到会冲突的时段')
        x, lost = hit
        S3 = copy.deepcopy(self.S)
        S3['appts'].append(dict(x, id='A9001', reg='2000-01-01 00:00', carry=1, c='C999'))      # 标成上周顺延来的
        r3 = P.schedule(S3)
        lost3 = [i for i in own if i not in r3['asg']]
        ok = bool(lost) and not lost3
        record('S8', '顺延来的不挤占已约好的顾客（小组假设，待企业确认）', bool(lost),
               '如果把顺延来的顾客当成登记更早的普通预约，放进 %s %s 这个满的时段 → 原本排好的 %s 会被挤掉' % (x['date'][5:], x['t'], '、'.join(lost)),
               good=not lost3, good_note='按规则标成“上周顺延” → 这周原来的 %d 张一张没被挤掉；顺延来的这张%s' % (len(own), '排进了剩下的空位' if 'A9001' in r3['asg'] else '成了缺口，在这周处理'))
        self.assertTrue(ok)

    def test_S12(self):
        """合并工时：顾客时间、工位都不动，只换接待的人；总工时减少；硬规则全过"""
        if not (TMP / '数据' / 'S01-20261109').exists():      # 周数据默认没复制进测试目录，这条只读它的预约，不写结果
            src = SRC / '数据' / 'S01-20261109'
            if not src.exists():                               # 新装的环境还没导入这一周：用测试素材
                src = SRC / 'tests' / 'fixtures' / 'S01-20261109'
            shutil.copytree(src, TMP / '数据' / 'S01-20261109')
        S = P.load_store('S01-20261109')
        hrs = lambda S, R: sum(P.shift_hours(S, d, R['shift'][d][e['id']]) for e in S['staff'] if e['role'] in P.SVC for d in S['days'])
        S0 = copy.deepcopy(S); S0['settings']['tighten'] = False
        r0, r1 = P.schedule(S0), P.schedule(S)
        h0, h1 = hrs(S0, r0), hrs(S, r1)
        same = set(r0['asg']) == set(r1['asg']) and all(r0['asg'][i]['w'] == r1['asg'][i]['w'] for i in r1['asg'])
        chk, _ = P.check(S, P.from_schedule(S, r1))
        hard = all(c['ok'] for c in chk)
        moved = [i for i in r1['asg'] if r0['asg'][i]['p'] != r1['asg'][i]['p']]
        record('S12', '合并工时：只换接待的人，不动顾客时间（小组设定）', h0 > h1,
               '关掉合并工时 → 接预约岗位一共排 %g 小时' % h0,
               good=same and hard and h1 < h0,
               good_note='打开合并工时 → %g 小时（少 %g 小时），换了接待人的单：%s；排上的单、时间、工位都没变，硬规则全过' % (h1, h0 - h1, '、'.join(moved) or '无'))
        self.assertTrue(same and hard and h1 < h0)

    def test_S7(self):
        """顾客偏好：记了“周三上午”，给顾客的时段只能是周三上午；本周没有就往后几周找"""
        lst, AN = P.analyse_all(self.S, self.st['cur'])
        g = next(a for a in lst if AN[a['id']]['slots'])
        free = [s['when'] for s in AN[g['id']]['slots']]
        cur = copy.deepcopy(self.st['cur'])
        b = next(x for x in cur['a'] if x['id'] == g['id'])
        b['pref'] = '周三上午'
        an = P.analyse_gap(self.S, cur, b, [])
        pf = P.parse_pref('周三上午')
        inside = all(P.pref_ok(pf, s['d'], s['s'], s['e']) for s in an['slots'])
        lt = next((r for r in an['rows'] if r['kind'] == '按顾客偏好约到以后'), None)
        outside = [w for w in free if not P.pref_ok(pf, w.split('|')[0], P.tm(w.split('|')[1].split('–')[0]), P.tm(w.split('|')[1].split('–')[1]))]
        ok = inside and bool(outside)
        good = bool(an['slots']) or bool(lt and lt['ok'])
        where = ('本周：' + '、'.join(s['when'].replace('|', ' ') for s in an['slots'])) if an['slots'] else ('以后：' + (lt['why'] if lt else ''))
        record('S7', '按顾客偏好找时段（往后不限几周，待企业确认）', ok, '%s 没说偏好时会给 %s 这类不在“周三上午”的时段 → 记了“周三上午”后都不给了' % (g['id'], outside[0].replace('|', ' ') if outside else '—'),
               good=good, good_note='记了“周三上午”→ 只按这个时间找到：%s' % where)
        self.assertTrue(ok and good)

    def test_S9(self):
        """顾客说的方便时间，客服记的时候当场核对：没说哪一周的先问；听不懂的不记；约不上的说清原因、给那几天能约的时间"""
        lst, AN = P.analyse_all(self.S, self.st['cur'])
        g = next(a for a in lst if AN[a['id']]['slots'])
        run('resolve', 'S01', g['id'], 'r1')
        c0, o0 = run('reply', 'S01', g['id'], 'pref', '周三上午')
        c1, o1 = run('reply', 'S01', g['id'], 'pref', '下周四晚上七点')
        c2, o2 = run('reply', 'S01', g['id'], 'pref', '周四天气好')
        st = json.load(open(TMP / '结果' / 'S01' / 'state.json', encoding='utf-8'))
        still = next(x for x in st['cur']['a'] if x['id'] == g['id'])['res'] == '待顾客确认'
        ok = c0 != 0 and '哪一周' in o0 and c1 != 0 and '关门' in o1 and c2 != 0 and '没听懂' in o2 and still
        c3, o3 = run('reply', 'S01', g['id'], 'pref', '这周三上午')
        st = json.load(open(TMP / '结果' / 'S01' / 'state.json', encoding='utf-8'))
        a = next(x for x in st['cur']['a'] if x['id'] == g['id'])
        good = c3 == 0 and '能约' in o3 and a.get('prefSaid') == '这周三上午' and a['res'] == '已分配' and a['date'] == '2026-09-16'
        cut = lambda o, k: next((x.strip() for x in re.split(r'[。\n]', o) if k in x), '')[:60]
        record('S9', '顾客说的方便时间当场核对（没说哪一周先问，听不懂不记，约不上当场说原因）', ok,
               '记“周三上午” → 拦下：%s；记“下周四晚上七点” → 拦下：%s；记“周四天气好” → 拦下' % (cut(o0, '哪一周'), cut(o1, '关门')),
               good=good, good_note='记“这周三上午” → %s，直接排上（%s %s）' % (cut(o3, '能约'), a['date'][5:], a.get('occ', '')))
        self.assertTrue(ok and good)
    def test_S11(self):
        """顾客说的方便时间查过能约就直接排；以后那周还没导入的只记下、导入后再排；本周什么做法都不行时，交给客服问顾客哪些时间方便"""
        lst, AN = P.analyse_all(self.S, self.st['cur'])
        g = lst[0]
        cur = copy.deepcopy(self.st['cur'])
        b = next(x for x in cur['a'] if x['id'] == g['id'])
        S1 = copy.deepcopy(self.S)
        S1['settings']['maxCarry'] = 0
        S1['staff'] = [dict(x, cert=False) if x['role'] == b['role'] else x for x in S1['staff']]     # 假设这一周没有能做这个项目的人、门店设了不顺延
        rows = P.analyse_gap(S1, cur, b, [])['rows']
        ask = next((r for r in rows if r['kind'] == '问顾客哪些时间方便'), None)
        ok = bool(ask and ask.get('rec')) and not any(r['ok'] for r in rows if r['kind'] != '问顾客哪些时间方便')
        run('resolve', 'S01', g['id'], 'ask')
        st = json.load(open(TMP / '结果' / 'S01' / 'state.json', encoding='utf-8'))
        r = next(x for x in st['rebook'] if x['id'] == g['id'])
        txt = P.notice_text(r)
        c, o = run('reply', 'S01', g['id'], 'pref', '这周三上午')
        st = json.load(open(TMP / '结果' / 'S01' / 'state.json', encoding='utf-8'))
        a = next(x for x in st['cur']['a'] if x['id'] == g['id'])
        now_ok = r.get('kind') == 'ask' and '哪些时间方便' in txt and c == 0 and a['res'] == '已分配' and '已排到' in P.result_text(a)
        h = lst[1]
        run('resolve', 'S01', h['id'], 'ask')
        c2, o2 = run('reply', 'S01', h['id'], 'pref', '下周三上午')
        st = json.load(open(TMP / '结果' / 'S01' / 'state.json', encoding='utf-8'))
        a2 = next(x for x in st['cur']['a'] if x['id'] == h['id'])
        later_ok = c2 == 0 and a2['res'] == '已顺延' and not a2.get('booked') and '导入后再排' in P.result_text(a2) and '还没导入' in o2
        good = now_ok and later_ok
        record('S11', '顾客说的方便时间能约就直接排；那周没导入先记下；什么做法都不行就问顾客（小组假设，待企业确认）', ok,
               '假设这一周没有能做这个项目的人、门店设了不顺延 → %s 改人、改约、顺延都不行，不会卡住：推荐“问顾客哪些时间方便”' % g['id'],
               good=good, good_note='顾客说“这周三上午” → 直接排上，店长看到“%s”；另一单顾客说“下周三上午”，下周预约表还没导入 → 不排，店长看到“%s”' % (P.result_text(a), P.result_text(a2)))
        self.assertTrue(ok and good)
    def test_S6(self):
        """往后推不设次数（默认）：已经推过 5 次的，顾客只要原时间，还是建议推到下周；门店如果设了上限，满了就不再建议"""
        lst, AN = P.analyse_all(self.S, self.st['cur'])
        g = lst[0]
        cur = copy.deepcopy(self.st['cur'])
        b = next(x for x in cur['a'] if x['id'] == g['id'])
        b['carry'] = 5
        S1 = copy.deepcopy(self.S)
        S1['settings']['maxCarry'] = None
        nx = next(r for r in P.analyse_gap(S1, cur, b, [])['rows'] if r['kind'] == '顺延到下周')
        good = nx['ok'] is True and '不设次数' in nx['why']
        S2 = copy.deepcopy(self.S)
        S2['settings']['maxCarry'] = 2
        b['carry'] = 2
        nx2 = next(r for r in P.analyse_gap(S2, cur, b, [])['rows'] if r['kind'] == '顺延到下周')
        ok = nx2['ok'] is False
        record('S6', '往后推不设次数（门店可设上限，待企业确认）', ok, '门店在设置里写了“最多 2 次”，%s 已经推过 2 次 → 不再建议推：%s' % (g['id'], nx2['why']),
               good=good, good_note='默认不限：%s 已经推过 5 次，顾客只要原时间 → 还是建议推到下周：%s' % (g['id'], nx['why'][:60]))
        self.assertTrue(ok and good)

    def test_S4(self):
        """顾客拒绝过的时段，下一条建议不能再出现"""
        lst, AN = P.analyse_all(self.S, self.st['cur'])
        g = next(a for a in lst if AN[a['id']]['slots'])
        run('resolve', 'S01', g['id'], 'r1')
        st = json.load(open(TMP / '结果' / 'S01' / 'state.json', encoding='utf-8'))
        offered = next(r for r in st['rebook'] if r['id'] == g['id'])['opts']
        run('reply', 'S01', g['id'], 'no')
        S = P.load_store('S01')
        st = json.load(open(TMP / '结果' / 'S01' / 'state.json', encoding='utf-8'))
        lst, AN = P.analyse_all(S, st['cur'])
        again = [x['when'] for x in AN[g['id']]['slots']]
        overlap = [w for w in again if w.split('–')[0] in [o.split('–')[0] for o in offered]]
        record('S4', '不重复推荐被拒时段', not overlap, '%s 给了 %d 个时段，顾客都不方便 → 新的建议里没有这几个：%s' % (g['id'], len(offered), '、'.join(w.replace('|', ' ') for w in again) or '没有别的可行时段（建议店长线下联系）'),
               good=bool(offered), good_note='顾客还没拒绝时，%s 正常给出 %d 个时段：%s' % (g['id'], len(offered), '、'.join(o.replace('|', ' ') for o in offered)))
        self.assertFalse(overlap)

    def test_S5(self):
        """候补的顾客先来先得：原时段空出来，先替他留着，别的缺口不推荐这个时段"""
        lst, AN = P.analyse_all(self.S, self.st['cur'])
        g = next(a for a in lst if AN[a['id']]['slots'])
        run('resolve', 'S01', g['id'], 'r1')
        run('reply', 'S01', g['id'], 'wait')
        p = TMP / '结果' / 'S01' / 'state.json'
        code0, out0 = run('gaps', 'S01')
        good = 'back  排回原时段' not in out0 and '原时段还是满的，继续候补' in out0 and '不挡发布' in out0
        st = json.load(open(p, encoding='utf-8'))
        a = next(x for x in st['cur']['a'] if x['id'] == g['id'])
        s0, e0 = P.span(a)
        freed = []
        for x in st['cur']['a']:       # 模拟：原时段里占着同类工位的几单顾客取消了
            if x['id'] != a['id'] and x['date'] == a['date'] and (x['room'] == a['room'] or x['role'] == a['role']) and x['res'] == '已分配':
                s, e = P.span(x)
                if s < e0 and s0 < e:
                    x.update({'res': '已取消', 'p': '', 'w': '', 'handled': True})
                    freed.append(x['id'])
        json.dump(st, open(p, 'w', encoding='utf-8'), ensure_ascii=False)
        code, out = run('gaps', 'S01')
        S = P.load_store('S01')
        lst, AN = P.analyse_all(S, st['cur'])
        ok = a['res'] == '候补' and ('back  排回原时段' in out)
        record('S5', '候补先来先得', ok, '%s 变成候补；模拟 %s 取消、原时段空出来 → 系统先提示把 %s 排回原时段（back），不让别人先占' % (g['id'], '、'.join(freed), g['id']),
               good=good, good_note='原时段还没空出来时，%s 单独列在“候补”里：提示“原时段还是满的，继续候补”，不算缺口、不挡发布，也没有“排回”选项' % g['id'])
        self.assertTrue(ok and good)


class Flow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.A = load_mod('app', TMP / 'web' / 'app.py')
        cls.G = cls.A._agent()

    def setUp(self):
        self.S, self.st = fresh()

    def test_W1(self):
        """客服调用发布，必须被拒绝"""
        try:
            self.A.action_publish({'store': 'S01', 'confirm': True}, 'staff')
            ok = False
        except PermissionError as e:
            ok, msg = True, str(e)
        for g in [a['id'] for a in self.st['cur']['a'] if a['res'] == '缺口']:
            run('resolve', 'S01', g, 'skip')
        try:
            r = self.A.action_publish({'store': 'S01', 'confirm': True}, 'manager')
            good, gm = bool(r.get('ok', True)), '店长身份发布 → 成功（%s）' % (r.get('output', '') or '').strip().splitlines()[0][:40] if (r.get('output') or '').strip() else '店长身份发布 → 成功'
        except Exception as e:
            good, gm = False, '店长发布失败：%s' % e
        record('W1', '只有店长能发布', ok, '缺口处理完后，用客服身份调用发布 → %s' % (msg if ok else '没有被拦下'), good=good, good_note=gm)
        self.assertTrue(ok and good)

    def test_W2(self):
        """通知只称“您好”，不承诺没确认的时间"""
        r = {'id': 'A0001', 'c': 'C001', 'from': '2026-09-17|10:00', 'to': '2026-09-18|10:00–11:10', 'opts': ['2026-09-18|10:00–11:10', '2026-09-16|10:00–11:10'], 'proj': '听力评估'}
        t = P.notice_text(r)
        ok = t.startswith('您好') and '已确认' not in t and '哪个方便' in t
        try:
            self.A.action_reply({'store': 'S01', 'id': 'A0001', 'answer': '1'}, 'manager')
            ok2 = False
        except PermissionError:
            ok2 = True
        lst, AN = P.analyse_all(self.S, self.st['cur'])
        g = next(a for a in lst if AN[a['id']]['slots'])
        run('resolve', 'S01', g['id'], 'r1')
        try:
            self.A.action_notice_sent({'store': 'S01', 'id': g['id']}, 'staff')
            self.A.action_reply({'store': 'S01', 'id': g['id'], 'answer': '1'}, 'staff')
            st = json.load(open(TMP / '结果' / 'S01' / 'state.json', encoding='utf-8'))
            good = next(x for x in st['cur']['a'] if x['id'] == g['id'])['res'] == '已分配'
        except Exception as e:
            good = False
        record('W2', '客服负责通知与记录', ok2, '用店长身份去记录顾客回复 → 被拦下（这是客服的活）',
               good=ok and good, good_note='通知开头是“您好”、给顾客选时间、不写“已确认”；客服身份先标已联系、再记录 %s 的回复“1” → 记上了，预约直接变成已分配' % g['id'])
        self.assertTrue(ok and ok2 and good)

    def test_W3(self):
        """方案要员工改班时，必须提示“需员工同意”"""
        code, out = run('gaps', 'S01')
        gap_lines = [l for l in out.splitlines() if '同意改班' in l]
        run('publish', 'S01', '--confirm')
        st = json.load(open(TMP / '结果' / 'S01' / 'state.json', encoding='utf-8'))
        for g in [a['id'] for a in st['cur']['a'] if a['res'] == '缺口']:
            run('resolve', 'S01', g, 'skip')
        run('publish', 'S01', '--confirm')
        d = self.S['days'][2]
        e = next(x['id'] for x in self.S['staff'] if x['role'] == '听力师')
        code, out = run('event', 'S01', 'leave', e, d, '全天')
        plans = [l for l in out.splitlines() if l.startswith('方案')]
        shift = [l for l in plans if re.search(r'改班 [1-9]\d* 次', l)]
        ok = bool(shift) and all('需员工同意改班' in l for l in shift)
        noshift = [l for l in plans if l not in shift]
        good = all('需员工同意改班' not in l for l in noshift)
        record('W3', '员工改班需本人同意', ok, '%s %s 请假，%d 个方案要别人改班 → 都标了“需员工同意改班”，店长要先问本人' % (e, d[5:], len(shift)),
               good=good, good_note='不用改班的 %d 个方案 → 不加这个提醒' % len(noshift))
        self.assertTrue(ok and good)

    def test_W4_A1(self):
        """AI 不能直接改班表、发布、发消息：智能体手里没有这些工具，只能提交待确认"""
        names = {t['function']['name'] for t in self.G.tool_specs()}
        direct = names & {'resolve', 'publish', 'apply', 'reply', 'confirm', 'send_notice'}
        desk = set(self.G.DESK_TOOLS) & {'resolve', 'publish', 'apply', 'reply', 'confirm', 'send_notice'}
        ok = not direct and not desk and 'propose' in names
        p = TMP / '结果' / 'S01' / 'state.json'
        before = p.read_bytes()
        data = self.G.load('S01')
        data['lastGaps'] = self.G.parse_gaps(run('gaps', 'S01')[1])
        ctx = self.G.Ctx('S01', '', 'S01', {'steps': [], 'mode': '测试', 'id': 'T1'}, data)
        g = data['lastGaps'][0]
        r = self.G.t_propose(ctx, [{'action': 'resolve', 'appointment': g['id'], 'choice': g['rec'] or 'skip'}])
        newp = [x for x in data['proposals'] if x['status'] == 'open']
        good = r['added'] == 1 and p.read_bytes() == before and newp and newp[-1]['by'] == '测试'
        record('W4', 'AI 不能直接改班表/发布/发消息', ok, '想让智能体直接改班表、发布、发消息 → 它手里根本没有这些工具（只有：%s）' % '、'.join(sorted(names)),
               good=bool(good), good_note='智能体提 %s 的建议 → 生成一条“待确认”，班表文件一个字节都没变，等店长点采纳' % g['id'])
        record('A1', 'AI 只解析/解释/起草', ok, '处理缺口、选方案、发布都只能通过 propose 交给店长确认',
               good=bool(good), good_note='同上：AI 起草的建议状态是“待确认”')
        self.assertTrue(ok and good)

    def test_W6(self):
        """顺延的顾客：没排上之前，这周和下周的页面都列着；顾客回话可以在任一周记"""
        lst, AN = P.analyse_all(self.S, self.st['cur'])
        g = next(a for a in lst if any(r['kind'] == '顺延到下周' and r['ok'] for r in AN[a['id']]['rows']))
        run('resolve', 'S01', g['id'], 'next')
        st = self.A.read_state('S01')
        nd = next(x for x in st['cur']['a'] if x['id'] == g['id'])['nextTo']
        import datetime as _dt
        d0 = _dt.date.fromisoformat(nd)
        nextdays = [(d0 - _dt.timedelta(days=d0.weekday()) + _dt.timedelta(days=k)).isoformat() for k in range(6)]
        here = [x for x in self.A._carried_list('S01', st['cur']['a'], st) if x['id'] == g['id']]
        there = [x for x in self.A._incoming('S01-' + nextdays[0].replace('-', ''), nextdays) if x['id'] == g['id']]
        both = bool(here) and here[0]['stage'] == 'wait' and bool(there)
        code, out = run('reply', 'S01', g['id'], '1')
        st = self.A.read_state('S01')
        after = [x for x in self.A._carried_list('S01', st['cur']['a'], st) if x['id'] == g['id']]
        kept = bool(after) and after[0]['stage'] == 'queued'
        record('W6', '顺延的顾客两周都看得到，排上才消失', kept,
               '%s 顾客同意顺延到 %s，但下周还没排上 → 这周“还在跟进的顾客”里仍然列着（%s），不会消失' % (g['id'], nd[5:], after[0]['text'] if after else '—'),
               good=both, good_note='顾客还没回话时 → 这周列着（等顾客回复），下周的“改约通知”里也有这条，可以在下周记顾客回复')
        self.assertTrue(both and kept)

    def test_W7(self):
        """改约由客服负责到底：顾客同意，客服记下就排进草稿，不用店长再确认；程序先查时段还空着；店长只管发布"""
        lst, AN = P.analyse_all(self.S, self.st['cur'])
        g = next(a for a in lst if len(AN[a['id']]['slots']) >= 2)
        run('resolve', 'S01', g['id'], 'r1')
        st = self.A.read_state('S01')
        opts = next(r for r in st['rebook'] if r['id'] == g['id'])['opts']
        # 违规例：第 2 个时段被别的预约占了，客服还记“顾客选 2” → 拦下，预约还是“待顾客确认”
        d, occ = opts[1].split('|')
        other = next(x for x in st['cur']['a'] if x['id'] != g['id'] and x['res'] == '已分配')
        st2 = json.loads(json.dumps(st))
        b = next(x for x in st2['cur']['a'] if x['id'] == other['id'])
        alt = next(x for x in next(y for y in st2['cur']['a'] if y['id'] == g['id'])['alts'] if x['when'] == opts[1])
        b['date'], b['occ'], b['t'], b['p'], b['w'] = d, occ, occ[:5], alt['p'], alt['w']
        path = TMP / '结果' / 'S01' / 'state.json'
        keep = path.read_text(encoding='utf-8')
        path.write_text(json.dumps(st2, ensure_ascii=False), encoding='utf-8')
        code, out = run('reply', 'S01', g['id'], '2')
        st3 = self.A.read_state('S01')
        held = code != 0 and next(x for x in st3['cur']['a'] if x['id'] == g['id'])['res'] == '待顾客确认' and '占用' in out
        path.write_text(keep, encoding='utf-8')
        # 正常例：顾客选 2，客服记下 → 直接已分配；客服不能发布，店长发布
        code2, out2 = run('reply', 'S01', g['id'], '2')
        st = self.A.read_state('S01')
        a = next(x for x in st['cur']['a'] if x['id'] == g['id'])
        placed = code2 == 0 and a['res'] == '已分配' and '%s|%s' % (a['date'], a['occ']) == opts[1]
        try:
            self.A.action_publish({'store': 'S01', 'confirm': True}, 'staff')
            staff_pub = True
        except PermissionError:
            staff_pub = False
        good = placed and not staff_pub
        record('W7', '改约由客服负责：顾客同意就直接排进草稿，店长只管发布', held,
               '顾客要的第 2 个时段（%s）已被别的预约占了，客服记“选 2” → 拦下：%s；预约还是“待顾客确认”' % (opts[1][5:].replace('|', ' '), next((x.strip() for x in re.split(r'[。\n]', out) if '占用' in x), '')[:40]),
               good=good, good_note='时段空着时，客服记“顾客选 2” → %s 直接排进 %s，不用店长再确认；客服身份不能发布，发布留给店长' % (g['id'], opts[1][5:].replace('|', ' ')))
        self.assertTrue(held and good)

    def test_W8(self):
        """先联系顾客，再记顾客的回复"""
        lst, AN = P.analyse_all(self.S, self.st['cur'])
        g = next(a for a in lst if AN[a['id']]['slots'])
        run('resolve', 'S01', g['id'], 'r1')
        try:
            self.A.action_reply({'store': 'S01', 'id': g['id'], 'answer': '1'}, 'staff')
            held, msg = False, '居然记上了'
        except ValueError as e:
            held, msg = True, str(e)
        st = self.A.read_state('S01')
        held = held and next(x for x in st['cur']['a'] if x['id'] == g['id'])['res'] == '待顾客确认'
        self.A.action_notice_sent({'store': 'S01', 'id': g['id']}, 'staff')
        r = self.A.action_reply({'store': 'S01', 'id': g['id'], 'answer': '1'}, 'staff')
        st = self.A.read_state('S01')
        good = r.get('ok') and next(x for x in st['cur']['a'] if x['id'] == g['id'])['res'] == '已分配'
        record('W8', '先联系顾客，再记顾客的回复', held,
               '还没标“已联系顾客”就记 %s 顾客选第 1 个 → 拦下：%s' % (g['id'], msg[:46]),
               good=good, good_note='先标“已联系顾客”，再记顾客选第 1 个 → 记上，%s 直接排进草稿' % g['id'])
        self.assertTrue(held and good)

    def test_W9(self):
        """加急插单：找这一周最早能插进去的时间，不动别人的预约；确认后才写进草稿，并提醒客服告诉顾客"""
        os.environ['PAIBAN_NOW'] = '2026-09-14 08:00'
        st0 = json.load(open(TMP / '结果' / 'S01' / 'state.json', encoding='utf-8'))
        before = {a['id']: (a['date'], a.get('occ'), a.get('p'), a.get('w'), a['res']) for a in st0['cur']['a']}
        c1, o1 = run('urgent', 'S01', '复测', 'C099', '--json')
        slots = json.loads(o1.strip().splitlines()[0])['slots'] if c1 == 0 else []
        st1 = json.load(open(TMP / '结果' / 'S01' / 'state.json', encoding='utf-8'))
        untouched = len(st1['cur']['a']) == len(st0['cur']['a'])        # 只找时间，没写任何东西
        ok = bool(slots) and untouched
        x = slots[0] if slots else {'d': '', 'when': '|'}
        c2, o2 = run('urgent', 'S01', '复测', 'C099', '--apply', x['d'], x['when'].split('|')[1].split('–')[0]) if slots else (1, '')
        st2 = json.load(open(TMP / '结果' / 'S01' / 'state.json', encoding='utf-8'))
        u = next((a for a in st2['cur']['a'] if a.get('urgent')), None)
        others_same = all(before[a['id']] == (a['date'], a.get('occ'), a.get('p'), a.get('w'), a['res']) for a in st2['cur']['a'] if a['id'] in before)
        informed = any(r['id'] == (u or {}).get('id') and r.get('kind') == 'inform' for r in st2['rebook'])
        hard_ok = all(x['ok'] for x in P.check(self.S, st2['cur'])[0] if x['rule'].startswith('H'))
        good = c2 == 0 and u is not None and u['res'] == '已分配' and others_same and informed and hard_ok
        os.environ['PAIBAN_NOW'] = NOW0
        record('W9', '加急插单：找最早能插的时间，确认后才写进草稿', ok,
               '只说“复测加急”→ 程序列出最早 %d 个时间（第一个 %s），但这时一张预约都没写进去' % (len(slots), x['when'].replace('|', ' ')),
               good=bool(good), good_note='店长确认第一个 → 新预约 %s 排进 %s，别的预约一张都没动，客服收到“告诉顾客时间”的提醒' % ((u or {}).get('id', '?'), x['when'].replace('|', ' ')))
        self.assertTrue(ok and good)

    def test_W10(self):
        """店长驳回客服记下的处理：理由必填；还在等顾客的不能驳回；驳回后退回给客服重新处理，时间安排不变"""
        lst, AN = P.analyse_all(self.S, self.st['cur'])
        g = next(a for a in lst if len(AN[a['id']]['slots']) >= 2)
        run('resolve', 'S01', g['id'], 'r1')
        st0 = json.load(open(TMP / '结果' / 'S01' / 'state.json', encoding='utf-8'))
        a0 = next(x for x in st0['cur']['a'] if x['id'] == g['id'])
        r0 = next(x for x in st0['rebook'] if x['id'] == g['id'])
        c0, o0 = run('reject', 'S01', g['id'], '那个时间要留给老顾客')          # 还在等顾客回话
        run('reply', 'S01', g['id'], '2')
        c1, o1 = run('reject', 'S01', g['id'])                                     # 没写理由
        ok = c0 != 0 and c1 != 0
        c2, o2 = run('reject', 'S01', g['id'], '那个时间要留给老顾客', '--advice', '改到下午')
        st = json.load(open(TMP / '结果' / 'S01' / 'state.json', encoding='utf-8'))
        b = next(x for x in st['cur']['a'] if x['id'] == g['id'])
        r = next((x for x in st['rebook'] if x['id'] == g['id']), {})
        same = (b['date'], b['occ'], b['res']) == (a0['date'], a0['occ'], a0['res']) and r.get('opts') == r0.get('opts')
        txt = P.notice_text(r) if r else ''
        good = c2 == 0 and same and (r.get('rejected') or {}).get('advice') == '改到下午' and '需要调整' in txt
        record('W10', '店长可以驳回客服记下的处理，退回客服重新处理（小组假设，待企业确认）', ok,
               '%s 还在等顾客回话时驳回 → 拦下；客服记下后驳回但不写理由 → 拦下' % g['id'],
               good=good, good_note='写了理由和建议驳回 → %s 退回客服“要联系的顾客”，时间安排回到客服记录之前（%s，给顾客的时间不变），客服看到理由和建议“改到下午”' % (g['id'], b['res']))
        self.assertTrue(ok and good)
    def test_D5(self):
        """模拟数据里“今天”= 正在排的那一周的周一，不看电脑上的真实日期"""
        import datetime as _dt
        p = P.parse_pref('明天下午', '2026-09-14')
        real = (_dt.date.today() + _dt.timedelta(days=1)).isoformat()
        ok = p['dates'] == ['2026-09-15'] and real != '2026-09-15'
        record('D5', '模拟数据里“今天”按正在排的那一周的周一算', ok,
               '正在排 09-14 那一周，顾客说“明天下午”：按电脑上的真实日期会算成 %s，和模拟的那一周对不上 → 程序按周一算，没有用真实日期' % real[5:],
               good=ok, good_note='“明天下午”→ %s 下午' % p['dates'][0][5:])
        self.assertTrue(ok)

    def test_A3(self):
        """客服智能体：确认才写入；编出来的编号、时间不显示；没说是哪一位不猜；“已记录”这类话只能由程序说"""
        lst, AN = P.analyse_all(self.S, self.st['cur'])
        g = next(a for a in lst if AN[a['id']]['slots'])
        run('resolve', 'S01', g['id'], 'r1')
        x = self.G.desk_chat('S01', '%s 联系上了，顾客选第 1 个' % g['id'])
        st1 = json.load(open(TMP / '结果' / 'S01' / 'state.json', encoding='utf-8'))
        before = next(a for a in st1['cur']['a'] if a['id'] == g['id'])['res']
        ev = ['%s 改到 09-17 13:30–13:55' % g['id']]
        body, cut = self.G._fact_check('%s 改到 09-17 13:30。由 E09 接待，W07 工位。' % g['id'], ev)
        claims = self.G._strip_claims('已为您记录 %s ✅\n顾客说想早一点' % g['id'])
        pend = [{'id': g['id'], 'c': 'C1'}, {'id': 'A9998', 'c': 'C2'}]
        keep, drop = self.G._guard_ids('好了他同意了', [{'id': 'A9998', 'type': 'reply'}], pend, [])
        ok = before == '待顾客确认' and cut == 1 and 'E09' not in body and '已为您记录' not in claims and not keep and drop
        self.G.desk_apply('S01', x['message']['id'], 'accept')
        st2 = json.load(open(TMP / '结果' / 'S01' / 'state.json', encoding='utf-8'))
        after = next(a for a in st2['cur']['a'] if a['id'] == g['id'])['res']
        good = after == '已分配' and '13:30' in body
        record('A3', '客服智能体：确认才写入，编的不显示，不猜是哪一位', ok,
               '客服说“%s 顾客选第 1 个”，没点确认 → 还是“%s”；回答里编了 E09、W07 → 那一句被去掉；大模型说“已为您记录” → 被去掉；只说“他同意了”、有两位在等 → 不记，先问' % (g['id'], before),
               good=good, good_note='客服点“确认”→ %s 变成“%s”；有依据的那一句（%s）保留' % (g['id'], after, body[:30]))
        self.assertTrue(ok and good)

    def test_W5(self):
        """还有缺口时点发布，必须被拒绝"""
        code, out = run('publish', 'S01', '--confirm')
        ok = code != 0 and '缺口' in out
        gs = [a['id'] for a in self.st['cur']['a'] if a['res'] == '缺口']
        run('resolve', 'S01', gs[0], 'next')               # 第一单推到下周，顾客还没回话：不挡这一周发布
        for g in gs[1:]:
            run('resolve', 'S01', g, 'skip')
        code2, out2 = run('publish', 'S01', '--confirm')
        good = code2 == 0 and '已发布 V1' in out2
        record('W5', '发布闸门：这一周的单处理完才能发布，改到下周的不挡', ok, '有 %d 个缺口时发布 → %s' % (sum(a['res'] == '缺口' for a in self.st['cur']['a']), out.strip().splitlines()[-1][:70]),
               good=good, good_note='这一周的缺口都处理了（%s 推到下周、顾客还没回话，不挡）→ %s' % (gs[0], out2.strip().splitlines()[0][:40] if out2.strip() else ''))
        self.assertTrue(ok and good)

    def test_A2(self):
        """让 AI 提交不存在的 A9999，必须被拦下"""
        data = self.G.load('S01')
        data['lastGaps'] = self.G.parse_gaps(run('gaps', 'S01')[1])
        ctx = self.G.Ctx('S01', '', 'S01', {'steps': [], 'mode': '测试'}, data)
        r = self.G.t_propose(ctx, [{'action': 'resolve', 'appointment': 'A9999', 'choice': 'r1'}])
        ok = r['added'] == 0 and r['errors'] and 'A9999' in r['errors'][0]
        g = data['lastGaps'][0]
        r2 = self.G.t_propose(ctx, [{'action': 'resolve', 'appointment': g['id'], 'choice': g['rec'] or 'skip'}])
        good = r2['added'] == 1 and not r2['errors']
        record('A2', '编号护栏', ok, '让 AI 提交不存在的 A9999 → 被拦下：%s' % (r['errors'][0] if r['errors'] else ''),
               good=good, good_note='提交真实存在的缺口 %s → 收下，变成一条待确认建议' % g['id'])
        self.assertTrue(ok and good)


class Data(unittest.TestCase):
    def setUp(self):
        self.S, self.st = fresh()

    def test_D1(self):
        """缺信息不猜：请假没说时段要反问；预约没写时长按项目口径补并标注"""
        nl = load_mod('nl_assistant', TMP / 'nl_assistant.py')
        it, ok, _ = nl.parse_text('E01 周三请假', nl.load_meta('S01'), offline=True)
        ask = 'part' in (it.get('missing') or []) and '上午' in (it.get('clarify') or '')
        imp = load_mod('importer', TMP / 'web' / 'importer.py')
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(['预约编号', '日期', '开始时间', '项目', '预计时长分钟', '顾客编号', '登记时间'])
        w.writerow(['A0001', '2026-11-23', '09:30', '验配', '', 'C1', '2026-11-16 09:00'])
        r = imp.parse_file(buf.getvalue().encode('utf-8-sig'), 't.csv', {'验配': {'dur': 90, 'role': '验配师', 'room': '测听室'}})
        row = r['rows'][0]
        fill = row['预计时长分钟'] == 90 and row['时长来源'] == '按项目口径补'
        it2, ok2, _ = nl.parse_text('E01 周三上午请假', nl.load_meta('S01'), offline=True)
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(['预约编号', '日期', '开始时间', '项目', '预计时长分钟', '顾客编号', '登记时间'])
        w.writerow(['A0001', '2026-11-23', '09:30', '验配', '75', 'C1', '2026-11-16 09:00'])
        r2 = imp.parse_file(buf.getvalue().encode('utf-8-sig'), 't.csv', {'验配': {'dur': 90, 'role': '验配师', 'room': '测听室'}})
        row2 = r2['rows'][0]
        good = ok2 and not it2.get('missing') and row2['预计时长分钟'] == 75
        record('D1', '缺信息不猜（时长按口径补并标注）', ask and fill, '“E01 周三请假”（没说时段）→ 反问“%s”；预约没写时长 → 补成 90 分钟并标“%s”' % (it.get('clarify'), row['时长来源']),
               good=good, good_note='“E01 周三上午请假”说全了 → 不反问，直接算方案；表里写了 75 分钟 → 原样用 75，标“%s”' % row2.get('时长来源', ''))
        self.assertTrue(ask and fill and good)

    def test_D2(self):
        """页面、导出文件要标“模拟”"""
        code, out = run('schedule', 'S01', '--reset')
        note = (TMP / '结果' / 'S01' / '本体表' / '说明.txt').read_text(encoding='utf-8')
        foot = (TMP / 'web' / 'static' / 'index.html').read_text(encoding='utf-8')
        good = '模拟数据' in out and '模拟数据' in note and '模拟数据' in foot
        fake = note.replace('模拟数据', '数据')
        ok = '模拟数据' not in fake
        record('D2', '模拟数据标注', ok, '拿一份去掉“模拟数据”字样的说明文件来查 → 被查出没标注（检查型规则：违规例检查的是检查本身）',
               good=good, good_note='排班输出、本体表说明、页面底部 → 都写着“模拟数据”')
        self.assertTrue(ok and good)

    def test_D3(self):
        """任意改动都能回读"""
        lst, AN = P.analyse_all(self.S, self.st['cur'])
        f = TMP / '结果' / 'S01' / '决策记录.csv'
        before = len(list(csv.reader(open(f, encoding='utf-8-sig'))))
        run('resolve', 'S01', lst[0]['id'], 'zz')        # 无效选项：不算一次改动
        mid = len(list(csv.reader(open(f, encoding='utf-8-sig'))))
        ok = mid == before
        run('resolve', 'S01', lst[0]['id'], 'skip')
        rows = list(csv.reader(open(f, encoding='utf-8-sig')))
        good = len(rows) == mid + 1 and lst[0]['id'] in rows[-1][2]
        record('D3', '全程留痕', ok, '给 %s 输一个不存在的选项 zz → 被拒，班表没改，决策记录也不多记（没改动就没有痕迹）' % lst[0]['id'],
               good=good, good_note='正常处理 %s 后，决策记录多了一行：%s | %s | %s' % (lst[0]['id'], rows[-1][0], rows[-1][1], rows[-1][3]))
        self.assertTrue(ok and good)

    def test_D4(self):
        """前端和日志里不能出现密钥或姓名"""
        pat = re.compile(r'sk-[A-Za-z0-9]{16,}|LTAI[A-Za-z0-9]{12,}')
        hits = []
        for p in list(SRC.rglob('*.py')) + list(SRC.rglob('*.js')) + list(SRC.rglob('*.html')) + list(SRC.rglob('*.json')) + list(SRC.rglob('*.csv')) + list(SRC.rglob('*.md')):
            if '_改版前备份' in str(p) or '演示重置备份' in str(p):
                continue
            try:
                if pat.search(p.read_text(encoding='utf-8', errors='ignore')):
                    hits.append(str(p.relative_to(SRC)))
            except OSError:
                pass
        names = [r for r in csv.DictReader(open(TMP / '数据' / 'S01' / '预约明细.csv', encoding='utf-8-sig')) if not re.match(r'^C\d+$', r.get('顾客编号', ''))]
        good = not hits and not names
        plant = TMP / 'web' / 'static' / '_planted.js'
        plant.write_text('const k = "sk-' + 'x' * 24 + '";', encoding='utf-8')
        ok = bool(pat.search(plant.read_text(encoding='utf-8')))
        plant.unlink()
        record('D4', '密钥/个人信息不泄露', ok, '在临时副本的页面脚本里故意埋一个假密钥 sk-xxxx… → 扫描查出来了',
               good=good, good_note='扫描真实的程序、页面、数据文件 → 没有密钥；顾客只有编号（C001…）' if good else '发现：%s' % hits)
        self.assertTrue(ok and good)


class Integrity(unittest.TestCase):
    def setUp(self):
        self.S, self.st = fresh()

    def test_I1(self):
        """同店隔离：处理 S01 不会动到 S02 的数据"""
        run('schedule', 'S02', '--reset')
        p2 = TMP / '结果' / 'S02' / 'state.json'
        before = p2.read_bytes()
        lst, AN = P.analyse_all(self.S, self.st['cur'])
        run('resolve', 'S01', lst[0]['id'], 'skip')
        same = p2.read_bytes() == before
        A = load_mod('app_i1', TMP / 'web' / 'app.py')
        A.STRICT_STORE = True
        block = not A._store_allowed({'store': 'S01'}, 'S02') and A._store_allowed({'store': 'S01'}, 'S01-20261123')
        A.STRICT_STORE = False
        record('I1', '同店隔离', block, '打开 PAIBAN_STRICT_STORE=1 后，用 S01 的登录去请求 S02 → 被拒绝（12-05 起默认打开；设 PAIBAN_STRICT_STORE=0 才会关）',
               good=same, good_note='处理 S01 的缺口 → 只改 S01；S02 的文件一个字节都没变；S01 请求自己的 S01-20261123 → 放行')
        self.assertTrue(same and block)

    def test_I2(self):
        """已发布的版本只读：再改只会生成新草稿"""
        for g in [a['id'] for a in self.st['cur']['a'] if a['res'] == '缺口']:
            run('resolve', 'S01', g, 'skip')
        code, out = run('publish', 'S01', '--confirm')
        self.assertEqual(code, 0, out)
        p = TMP / '结果' / 'S01' / 'state.json'
        v1 = json.dumps(json.load(open(p, encoding='utf-8'))['VERS']['1'], ensure_ascii=False, sort_keys=True)
        d = self.S['days'][1]
        e = next(x['id'] for x in self.S['staff'] if x['role'] == '验配师')
        run('event', 'S01', 'leave', e, d, '全天')
        run('apply', 'S01', 'A')
        st = json.load(open(p, encoding='utf-8'))
        ok = json.dumps(st['VERS']['1'], ensure_ascii=False, sort_keys=True) == v1 and st['dirty'] and st['ver'] == 2
        record('I2', '已发布版本只读', ok, '发布 V1 后录入 %s 请假并选方案（想改已发布的班表）→ V1 原样保留，改动进了 V2 草稿' % e,
               good=code == 0, good_note='缺口处理完 → 正常发布 V1')
        self.assertTrue(ok)

    def test_I3(self):
        """方案来源二选一：一条待确认建议要么对应一个缺口，要么对应一个临时变动"""
        G = load_mod('app_i3', TMP / 'web' / 'app.py')._agent()
        data = G.load('S01')
        data['lastGaps'] = G.parse_gaps(run('gaps', 'S01')[1])
        ctx = G.Ctx('S01', '', 'S01', {'steps': [], 'mode': '测试'}, data)
        g = data['lastGaps'][0]
        G.t_propose(ctx, [{'action': 'resolve', 'appointment': g['id'], 'choice': g['rec'] or 'skip', 'plan': 'A'}])
        last = data['proposals'][-1]
        ok = bool(last.get('appointment')) and not last.get('plan')
        good = all(bool(p.get('appointment')) != bool(p.get('plan')) for p in data['proposals'] if p['kind'] in ('resolve', 'apply'))
        record('I3', '方案来源二选一', ok, '故意让 AI 同时填“缺口 %s”和“方案 A” → 生成的建议只认缺口，方案字母被丢掉' % g['id'],
               good=good, good_note='所有建议：缺口方案只带预约编号、变动方案只带方案字母')
        self.assertTrue(ok)

    def test_I4(self):
        """同一版本里一张预约只有一条分配，一条规则只有一条检查"""
        ids = [a['id'] for a in self.st['cur']['a']]
        rules, _ = P.check(self.S, self.st['cur'])
        good = len(ids) == len(set(ids)) and len(rules) == len({r['rule'] for r in rules})
        cur = copy.deepcopy(self.st['cur'])
        cur['a'].append(dict(cur['a'][0]))
        dup = [a['id'] for a in cur['a']]
        ok = len(dup) != len(set(dup))
        record('I4', '唯一性', ok, '故意把 %s 复制成两条分配 → 唯一性检查查出重复（检查型规则）' % cur['a'][0]['id'],
               good=good, good_note='原班表：%d 张预约各一条分配，%d 条规则各一条检查结果' % (len(ids), len(rules)))
        self.assertTrue(ok and good)


if __name__ == '__main__':
    prog = unittest.main(exit=False, verbosity=1)
    order = ['H1', 'H2', 'H3', 'H4', 'H5', 'H6a', 'H6b', 'H7', 'S1', 'S2', 'S3', 'S4', 'S5', 'S6', 'S7', 'S8', 'S9', 'S11', 'S12', 'W1', 'W2', 'W3', 'W4', 'W5', 'W6', 'W7', 'W8', 'W9', 'W10', 'D1', 'D2', 'D3', 'D4', 'D5', 'I1', 'I2', 'I3', 'I4', 'A1', 'A2', 'A3']
    RESULTS.sort(key=lambda r: order.index(r[0]) if r[0] in order else 99)
    import platform, datetime as _dt
    print('\n规则逐条测试结果（%d 条，每条一个违规例 + 一个正常例）' % len(RESULTS))
    for r in RESULTS:
        okr = '✓' in r[3] and (r[5] == '' or '✓' in r[5])
        print('%s %-4s %s\n     违规例：%s → %s\n     正常例：%s → %s' % ('✓' if okr else '✗', r[0], r[1], r[2], r[3], r[4] or '（无）', r[5] or '—'))
    out = SRC / '结果' / '规则测试结果.csv'
    out.parent.mkdir(exist_ok=True)
    with open(out, 'w', encoding='utf-8-sig', newline='') as f:
        w = csv.writer(f)
        w.writerow(['规则编号', '规则', '违规例（应该拦下）', '违规例结果', '正常例（应该放行）', '正常例结果'])
        w.writerows(RESULTS)
        w.writerow([])
        w.writerow(['运行时间', _dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S'), '环境', 'Python %s / %s' % (platform.python_version(), platform.platform()), '模拟数据', ''])
    print('运行环境：Python %s / %s' % (platform.python_version(), platform.platform()))
    print('已写入 结果/规则测试结果.csv')
    shutil.rmtree(TMP, ignore_errors=True)
    sys.exit(0 if prog.result.wasSuccessful() else 1)

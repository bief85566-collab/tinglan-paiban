#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本体文档第 6 节的四个场景，在系统上实际跑一遍（第 11 组 · 模拟数据）。

在临时文件夹里跑，不改你真实的数据。结果写到 结果/场景走查结果.txt。
运行：python3 tests/场景走查.py
"""
import csv, importlib.util, io, json, os, re, shutil, subprocess, sys, tempfile
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix='tinglan_walk_'))
for name in ('paiban.py', 'ontology_tables.py', 'nl_assistant.py'):
    shutil.copy2(SRC / name, TMP / name)
shutil.copytree(SRC / '数据', TMP / '数据', ignore=shutil.ignore_patterns('S0?-2*'))
shutil.copytree(SRC / 'web', TMP / 'web', ignore=shutil.ignore_patterns('_改版前备份', '__pycache__'))
LINES = []


def say(t=''):
    LINES.append(t)
    print(t)


def run(*args):
    # 测试扮演“人在网页上点了确认”的那一层：带上人工确认闸门变量再调 paiban.py
    env = dict(os.environ, PAIBAN_HUMAN_CONFIRMED='1')
    p = subprocess.run([sys.executable, str(TMP / 'paiban.py')] + list(args), cwd=TMP, capture_output=True, text=True, env=env)
    return p.returncode, p.stdout + p.stderr


def state():
    return json.load(open(TMP / '结果' / 'S01' / 'state.json', encoding='utf-8'))


def kpi():
    return [l for l in run('status', 'S01')[1].splitlines() if l.startswith('预约')][0]


def first(out, pat):
    return next((l.strip() for l in out.splitlines() if re.search(pat, l)), '')


def load_mod(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


sys.path.insert(0, str(TMP))
P = load_mod('paiban', TMP / 'paiban.py')
ok_all = []

# ---------------------------------------------------------------- 场景 1
say('场景 1：正常排一周（S01 内置示例周）')
code, out = run('schedule', 'S01', '--reset')
say('  输入：' + first(out, '已排出'))
gaps = [l.strip() for l in out.splitlines() if re.match(r'\s+A\d{4} ', l)]
say('  缺口：' + ('；'.join(gaps) or '无'))
say('  规则检查：' + first(out, '程序检查'))
tables = sorted(p.name for p in (TMP / '结果' / 'S01' / '本体表').glob('O*.csv'))
say('  本体表：自动导出 %d 张（%s … %s）' % (len(tables), tables[0], tables[-1]))
r1 = '9 项全部通过' in out and len(tables) == 19
ok_all.append(r1)
say('  结论：%s' % ('走通。V1 草稿、排班明细、缺口及原因、规则检查都有，并已落表。' if r1 else '没走通'))

# ---------------------------------------------------------------- 场景 2（先把缺口处理完、发布 V1）
say('\n场景 2：周四有员工全天请假')
for g in [a['id'] for a in state()['cur']['a'] if a['res'] == '缺口']:
    run('resolve', 'S01', g, 'r1')
for r in list(state()['rebook']):
    run('reply', 'S01', r['id'], '1')        # 客服记下顾客同意，直接排进草稿（W7）
code, out = run('publish', 'S01', '--confirm')
say('  准备：缺口都按推荐改约、顾客都同意后发布 → ' + (out.strip().splitlines()[0] if out.strip() else ''))
thu = next(d for d in P.load_store('S01')['days'] if P.widx(d) == 3)
cnt = {}
for x in state()['cur']['a']:
    if x['date'] == thu and x['p']:
        cnt[x['p']] = cnt.get(x['p'], 0) + 1
who = max(cnt, key=cnt.get)
say('  输入：%s 周四 %s 全天请假（当天有 %d 张预约）' % (who, thu[5:], cnt[who]))
code, out = run('event', 'S01', 'leave', who, thu, '全天')
say('  受影响：' + first(out, '受影响的预约'))
for l in out.splitlines():
    if l.startswith('方案'):
        say('  ' + l[:120] + ('…' if len(l) > 120 else ''))
say('  ' + first(out, '【检验】')[:150])
rec = re.search(r'方案 ([A-Z])\s+← 成本最低', out)
code, out2 = run('apply', 'S01', rec.group(1) if rec else 'A')
say('  店长采纳：' + out2.strip().splitlines()[0])
code, chk = run('check', 'S01')
st = state()
r2 = st['dirty'] and st['ver'] == 2 and '1' in st['VERS'] and '9 项全部通过' in chk
ok_all.append(r2)
say('  结果：%s；V1 原样保留，改动在 V2 草稿；%s' % (kpi(), first(chk, '程序检查')))
say('  结论：%s' % ('走通。找出受影响的预约，给出带成本的方案，并检验推荐的是最优；要员工改班的方案标了“需员工同意”；采纳后进入新版本并留痕。' if r2 else '没走通'))

# ---------------------------------------------------------------- 场景 3
say('\n场景 3：缺信息 / 工位维护')
nl = load_mod('nl_assistant', TMP / 'nl_assistant.py')
it, ok, _ = nl.parse_text('E01 周三请假', nl.load_meta('S01'), offline=True)
say('  输入 A1：店长说“E01 周三请假” → 程序没猜，反问：%s' % it.get('clarify'))
imp = load_mod('importer', TMP / 'web' / 'importer.py')
buf = io.StringIO()
w = csv.writer(buf)
w.writerow(['预约编号', '日期', '开始时间', '项目', '预计时长分钟', '顾客编号', '登记时间'])
w.writerow(['A0001', '2026-11-23', '09:30', '验配', '', 'C001', '2026-11-16 09:00'])
res = imp.parse_file(buf.getvalue().encode('utf-8-sig'), '模拟.csv', {'验配': {'dur': 90, 'role': '验配师', 'room': '测听室'}})
row = res['rows'][0]
say('  输入 A2：导入的预约表里 A0001 验配没写时长 → 补成 %s 分钟，标“%s”' % (row['预计时长分钟'], row['时长来源']))
used = [a for a in state()['cur']['a'] if a['w'] == 'W04' and a['res'] != '缺口']
say('  输入 B：W04 调试台 09-01～09-30 维护 → 这一周没有任何预约排到 W04（%d 张）' % len(used))
r3 = 'part' in (it.get('missing') or []) and row['时长来源'] == '按项目口径补' and not used
ok_all.append(r3)
say('  结论：%s' % ('走通。该反问的反问，时长按口径补并标注，维护工位不被占用。' if r3 else '没走通'))

# ---------------------------------------------------------------- 场景 4
say('\n场景 4：顾客不同意改约（多时段 + 候补）')
run('schedule', 'S01', '--reset')
S = P.load_store('S01')
lst, AN = P.analyse_all(S, state()['cur'])
g = next(a for a in lst if len(AN[a['id']]['slots']) >= 2)
code, out = run('resolve', 'S01', g['id'], 'r1')
say('  第 1 步 店长采纳改约：' + out.strip().splitlines()[0])
offered = next(r for r in state()['rebook'] if r['id'] == g['id'])['opts']
code, out = run('reply', 'S01', g['id'], 'no')
say('  第 2 步 客服记录：' + out.strip().splitlines()[0])
S = P.load_store('S01')
lst, AN = P.analyse_all(S, state()['cur'])
again = [x['when'] for x in AN[g['id']]['slots']]
clash = [x for x in again if x.split('–')[0] in [o.split('–')[0] for o in offered]]
say('  第 3 步 智能体的新建议：%s；%s' % ('、'.join(P.slot_txt(x) for x in again) or '没有别的可行时段（建议店长打电话）', '没有重复被拒的时段' if not clash else '出现了被拒的时段！'))
code, out = run('resolve', 'S01', g['id'], 'r1')
code, out = run('reply', 'S01', g['id'], 'wait')
say('  第 4 步 顾客还是都不方便，愿意候补 → ' + out.strip().splitlines()[0])
for x in [b['id'] for b in state()['cur']['a'] if b['res'] == '缺口']:
    run('resolve', 'S01', x, 'r1')
for r in list(state()['rebook']):
    run('reply', 'S01', r['id'], '1')        # 客服记下顾客同意，直接排进草稿（W7）
code, out = run('publish', 'S01', '--confirm')
published = code == 0
say('  第 5 步 其他缺口处理完后发布（%s 还在候补）：%s' % (g['id'], out.strip().splitlines()[0][:80]))
st = state()
a = next(x for x in st['cur']['a'] if x['id'] == g['id'])
s0, e0 = P.span(a)
gone = []
for x in st['cur']['a']:
    if x['id'] != a['id'] and x['date'] == a['date'] and (x['role'] == a['role'] or x['room'] == a['room']) and x['res'] == '已分配':
        s, e = P.span(x)
        if s < e0 and s0 < e:
            x.update({'res': '已取消', 'p': '', 'w': '', 'handled': True})
            gone.append(x['id'])
json.dump(st, open(TMP / '结果' / 'S01' / 'state.json', 'w', encoding='utf-8'), ensure_ascii=False)
code, out = run('gaps', 'S01')
say('  第 6 步 模拟 %s 的顾客取消 → %s' % ('、'.join(gone), first(out, '原时段现在空出来了')))
code, out = run('resolve', 'S01', g['id'], 'back')
code, out = run('reply', 'S01', g['id'], '1')
say('  第 7 步 店长排回、客服问过顾客记下 → ' + out.strip().splitlines()[0])
log = [r for r in csv.DictReader(open(TMP / '结果' / 'S01' / '决策记录.csv', encoding='utf-8-sig')) if g['id'] in r['内容']]
notes = list(csv.DictReader(open(TMP / '结果' / 'S01' / '本体表' / 'O17_改约通知.csv', encoding='utf-8-sig')))
say('  留痕：决策记录里 %s 有 %d 条；本体表“改约通知”里有 %d 条通知（含回复）' % (g['id'], len(log), len([n for n in notes if n['预约编号'] == g['id']])))
r4 = (not clash) and published and next(x for x in state()['cur']['a'] if x['id'] == g['id'])['res'] == '已分配'
ok_all.append(bool(r4))
say('  结论：%s' % ('走通。一次给多个时段、被拒的时段不再推荐、候补不挡发布、原时段空出来后候补的顾客优先排回，每一步都有留痕。' if r4 else '没走通'))

say('\n四个场景：%d / 4 走通' % sum(1 for x in ok_all if x))
out = SRC / '结果' / '场景走查结果.txt'
out.parent.mkdir(exist_ok=True)
out.write_text('本体文档第 6 节 · 四个场景在系统上实际跑的结果（模拟数据）\n\n' + '\n'.join(LINES) + '\n', encoding='utf-8')
shutil.rmtree(TMP, ignore_errors=True)

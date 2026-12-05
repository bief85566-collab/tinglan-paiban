#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""门店排班工具（第 11 组 · 模拟数据）
给 DeepSeek Harness 调用的计算脚本：排班、规则检查、缺口方案比较、临时变动方案、发布版本。
只用 Python 自带的库，不用另外安装任何东西。

用法（在本文件夹里运行）：
  python3 paiban.py status   S01                 查看当前版本、缺口、待发通知
  python3 paiban.py schedule S01 [--reset]       按“先约先得”排出 V1 草稿
  python3 paiban.py check    S01                 逐条检查硬规则
  python3 paiban.py show     S01 [--day 日期] [--staff 员工]   查看班表 / 某天 / 某人
  python3 paiban.py gaps     S01                 比较每个缺口的处理方式，给出推荐
  python3 paiban.py resolve  S01 A0028 keep|r1|r2|r3|later|next|ask|skip|back   【店长确认后】处理一个缺口（ask：交给客服问顾客哪些时间方便；back：候补的单排回原时段）
  python3 paiban.py event    S01 leave E02 2026-09-17 全天|上午|下午   请假
  python3 paiban.py event    S01 add 2026-09-17 14:00 复测              新增预约
  python3 paiban.py event    S01 late A0037 20 / overrun A0037 20      迟到 / 超时（分钟）
  python3 paiban.py event    S01 room W01 2026-09-17                    工位不可用
  python3 paiban.py apply    S01 A|B|C|none      【店长确认后】采用上一次 event 算出的方案
  python3 paiban.py notices  S01                 待发送的改约通知草稿
  python3 paiban.py reply    S01 A0028 1|2|3|no|wait|pref "周三上午"   【客服】记录顾客的回复：选了第几个时段（直接排进草稿）/ 都不行 / 愿意候补 / 说了方便的时间
  python3 paiban.py reject   S01 A0028 理由      【店长】驳回客服记下的处理：这单回到缺口，重新出建议
  python3 paiban.py publish  S01 --confirm       【店长确认后】发布新版本（程序检查不通过会拒绝；还没排好的单照样发布，写进发布说明）
  python3 paiban.py log      S01                 决策记录
"""
import csv, json, os, sys, copy, datetime
import re

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, '数据')
OUT = os.path.join(ROOT, '结果')
WD = ['周一', '周二', '周三', '周四', '周五', '周六', '周日']
LUNCH_FROM, LUNCH_TO, LUNCH_LEN, WEEK_CAP = 690, 930, 60, 44
COST = {'shift': 1, 'move': 2, 'rebook': 10}
COST_WEIGHT = dict(COST)                          # 门店设置里的三个权重（改班 / 换人 / 改约），不随“推荐口径”换成金额；临时变动检验时和金额一起比
COST_BASIS = '权重'                                 # 门店设置“推荐口径”填“金额”时，COST 换成估算单价（新元）     # 改班、换人、改约的成本；按门店在 数据/门店设置.csv 里设
SETTINGS_FILE = os.path.join(DATA, '门店设置.csv')
HOLIDAY_FILE = os.path.join(DATA, '公众假期.csv')
SVC = ('听力师', '验配师')


def tm(x):
    x = str(x)
    return int(x[:2]) * 60 + int(x[3:5])


def hm(x):
    return '%02d:%02d' % (x // 60, x % 60)


def widx(d):
    return datetime.date(int(d[:4]), int(d[5:7]), int(d[8:10])).weekday()


def wd_of(d):
    return WD[widx(d)]


def now_sg():
    """门店在新加坡（UTC+8）的现在时间；测试或演示可以用环境变量 PAIBAN_NOW="2026-11-12 09:00" 指定"""
    if os.environ.get('PAIBAN_NOW'):
        return datetime.datetime.strptime(os.environ['PAIBAN_NOW'], '%Y-%m-%d %H:%M')
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None) + datetime.timedelta(hours=8)


def first_start(d):
    """加急插单用（W9）：这一天最早还能插几点（分钟）。已经过去的日子返回 None；今天至少留半小时给顾客赶过来；以后的日子不限。
    改约、顺延这些建议不看真实日期（演示用的是模拟数据），只有加急插单看“现在”"""
    n = now_sg()
    today = n.date().isoformat()
    if d < today:
        return None
    if d > today:
        return 0
    return ((n.hour * 60 + n.minute + 30) // 10 + 1) * 10


def parse_avail(txt):
    m = '一二三四五六日'
    if not txt:
        return set(range(6))
    if '至' in txt:
        a, b = txt.split('至')[:2]
        i, j = m.find(a.strip()[-1]), m.find(b.strip()[-1])
        if i >= 0 and j >= 0:
            return set(range(i, j + 1))
    s = set(m.find(c) for c in txt if c in m)
    return s or set(range(6))


def yes(v):
    return str(v).strip() not in ('否', 'no', 'No', 'N', 'false', 'False', '0')


# ---------------------------------------------------------------- 读数据
def read_csv(path):
    if not os.path.exists(path):
        return []
    for enc in ('utf-8-sig', 'gbk'):
        try:
            with open(path, encoding=enc, newline='') as f:
                return [{k.strip(): (v or '').strip() for k, v in r.items() if k} for r in csv.DictReader(f)]
        except UnicodeDecodeError:
            continue
    return []


def pick(r, *names):
    for n in names:
        if n in r and r[n] != '':
            return r[n]
    return ''


def store_settings(sid):
    """一套本体、一套业务逻辑；每家门店只是设置不同：营业时间、周六关门、周工时上限、成本口径。
    按门店编号前三位找（S01-20261123 这样的周数据用 S01 的设置）。表里没有的门店用默认值。"""
    base = (sid or '')[:3]
    row = next((r for r in read_csv(SETTINGS_FILE) if pick(r, '门店编号') == base), {})
    def t(name, dflt):
        v = pick(row, name)
        return tm(v) if v else dflt
    def n(name, dflt):
        v = pick(row, name)
        try:
            return float(v) if v else dflt
        except ValueError:
            return dflt
    return {'base': base, 'name': pick(row, '门店名称') or base, 'area': pick(row, '地区'),
            'open': t('平日开门', 570), 'close': t('平日关门', 1050), 'satClose': t('周六关门', 750),
            'holiday': '照常营业' if pick(row, '公众假期') == '照常营业' else '闭店',
            'maxCarry': None if (pick(row, '最多顺延次数') in ('', '不限')) else int(n('最多顺延次数', 0)),   # 默认不限：顾客死守原时间就一直往后推，直到排上或顾客取消
            'tighten': pick(row, '合并工时') != '否',
            'basis': '金额' if pick(row, '推荐口径') == '金额' else '权重',   # 推荐方案按什么比：金额 = 估算单价（新元，同经营看板）；权重 = 下面三个成本数      # 规则 S12：初排后合并零散工时（默认做；填“否”关掉）
            'weekCap': n('周工时上限', 44), 'cost': {'shift': n('改班成本', 1), 'move': n('换人成本', 2), 'rebook': n('改约成本', 10)}}


def apply_settings(cfg):
    global WEEK_CAP, COST_BASIS
    WEEK_CAP = cfg['weekCap']
    COST.update({k: int(v) if float(v).is_integer() else v for k, v in cfg['cost'].items()})
    COST_WEIGHT.clear()
    COST_WEIGHT.update(COST)
    COST_BASIS = cfg.get('basis', '权重')
    if COST_BASIS == '金额':
        # 按钱选方案：改班、换人、改约（缺口最后多半要改约）各取一次的估算单价（默认情景：基础 + 风险），取整到新元。
        # 叫回额外工资待企业确认、目前不计，所以叫回和改班同价；顺延、取消更贵，但缺口的处理顺序（先改约、再顺延、最后不接）不变
        up = unit_prices()
        COST.update({k: int(round(up[k]['total'])) for k in ('shift', 'move', 'rebook')})


def load_store(sid):
    d = os.path.join(DATA, sid)
    if not os.path.isdir(d):
        die('找不到门店 %s 的数据文件夹：数据/%s。现有门店：%s' % (sid, sid, '、'.join(stores()) or '无'))
    shifts = [{'name': pick(r, '班次'), 'start': pick(r, '开始', '开始时间'), 'end': pick(r, '结束', '结束时间'), 'hours': float(pick(r, '工时', '工时小时') or 0)} for r in read_csv(os.path.join(d, '班次定义.csv'))]
    projects = [{'name': pick(r, '项目'), 'dur': int(float(pick(r, '标准时长分钟', '标准时长') or 0)), 'prep': int(float(pick(r, '准备时间分钟', '准备时间') or 10)), 'role': pick(r, '所需岗位'), 'room': pick(r, '所需工位')} for r in read_csv(os.path.join(d, '项目口径.csv'))]
    staff = [{'id': pick(r, '员工编号'), 'role': pick(r, '岗位'), 'cert': yes(pick(r, '可独立执业') or '是'), 'avail': pick(r, '可上班日'), 'on': yes(pick(r, '下周上班') or '是')} for r in read_csv(os.path.join(d, '员工.csv'))]
    rooms = [{'id': pick(r, '工位编号'), 'type': pick(r, '类型'), 'status': pick(r, '状态') or '可用', 'mStart': pick(r, '维护开始'), 'mEnd': pick(r, '维护结束')} for r in read_csv(os.path.join(d, '工位.csv'))]
    appts = [{'id': pick(r, '预约编号'), 'date': pick(r, '日期'), 't': pick(r, '开始时间', '时段'), 'proj': pick(r, '项目'), 'dur': pick(r, '预计时长分钟'), 'role': pick(r, '所需岗位'), 'room': pick(r, '所需工位'), 'reg': pick(r, '登记时间'), 'c': pick(r, '顾客编号'), 'durSrc': pick(r, '时长来源'), 'carry': pick(r, '顺延次数'), 'orig': pick(r, '原预约编号'), 'origAt': pick(r, '原预约时间'), 'pref': pick(r, '顾客偏好'), 'carryWhy': pick(r, '顺延原因')} for r in read_csv(os.path.join(d, '预约明细.csv'))]
    if not appts or not staff or not rooms:
        die('门店 %s 的数据不全：需要 预约明细.csv、员工.csv、工位.csv' % sid)
    S = normalize({'id': sid, 'shifts': shifts, 'projects': projects, 'staff': staff, 'rooms': rooms, 'appts': appts})
    cfg = store_settings(sid)
    apply_settings(cfg)
    S.update({'open': cfg['open'], 'close': cfg['close'], 'satClose': cfg['satClose'], 'settings': cfg})
    hol = {pick(r, '日期'): pick(r, '名称') for r in read_csv(HOLIDAY_FILE) if not pick(r, '日期').startswith('#')} if os.path.exists(HOLIDAY_FILE) else {}
    S['holidays'] = {d: hol[d] for d in S['days'] if d in hol}
    S['closed'] = dict(S['holidays']) if cfg['holiday'] == '闭店' else {}
    for d in S['closed']:            # 闭店那天谁都不上班：排班、换人、改约都不会再用这一天
        for e in S['staff']:
            e['avail'] = [x for x in e['avail'] if x != widx(d)]
    return S


def holiday_lines(S, cur):
    """公众假期提示：闭店 → 当天的预约要改约；照常营业 → 当天上班的人按人力部规定要多给一天基本工资或补休"""
    out = []
    for d, name in S.get('holidays', {}).items():
        if d in S.get('closed', {}):
            n = sum(a['date'] == d for a in cur['a'])
            out.append('%s %s 是公众假期（%s），门店设置为闭店：当天 %d 张预约排不进，要和顾客改约。' % (d[5:], wd_of(d), name, n))
        else:
            ppl = [e for e, k in cur['s'].get(d, {}).items() if k not in ('休息', '请假')]
            out.append('%s %s 是公众假期（%s），门店照常营业：当天上班的 %s 按人力部规定要多给一天基本工资，或另给一天补休。' % (d[5:], wd_of(d), name, '、'.join(ppl) or '（暂无人）'))
    return out


def normalize(raw):
    sh = {r['name']: {'s': tm(r['start']), 'e': tm(r['end']), 'h': float(r['hours'])} for r in raw.get('shifts', []) if r['name']}
    if '早班' not in sh:
        sh.update({'早班': {'s': 570, 'e': 810, 'h': 4}, '中班': {'s': 810, 'e': 1050, 'h': 4}, '全班': {'s': 570, 'e': 1050, 'h': 7}})
    proj = {p['name']: {'dur': int(p['dur']), 'prep': int(p.get('prep', 10)), 'role': p['role'], 'room': p['room']} for p in raw.get('projects', []) if p['name']}
    if not proj:
        proj = {'听力评估': {'dur': 60, 'prep': 10, 'role': '听力师', 'room': '测听室'}, '复测': {'dur': 30, 'prep': 10, 'role': '听力师', 'room': '测听室'}, '验配': {'dur': 90, 'prep': 10, 'role': '验配师', 'room': '测听室'}, '维修': {'dur': 15, 'prep': 10, 'role': '验配师', 'room': '验配台'}}
    staff = [{'id': e['id'], 'role': e['role'], 'cert': e['cert'] is not False, 'avail': parse_avail(e['avail']), 'on': e['on'] is not False} for e in raw['staff'] if e['id']]
    rooms = [{'id': w['id'], 'type': w['type'], 'ok': (w['status'] or '可用') == '可用', 'mS': w['mStart'] or '', 'mE': w['mEnd'] or ''} for w in raw['rooms'] if w['id']]
    appts = []
    for a in raw['appts']:
        if not a['id']:
            continue
        p = proj.get(a['proj'], {})
        dur = int(float(a.get('dur') or p.get('dur') or 0))
        appts.append({'id': a['id'], 'date': a['date'], 't': a['t'], 'proj': a['proj'], 'dur': dur, 'occ': dur + p.get('prep', 10), 'role': a.get('role') or p.get('role', ''), 'room': a.get('room') or p.get('room', ''), 'reg': a.get('reg', ''), 'c': a.get('c', ''), 'carry': int(float(a.get('carry') or 0)), 'orig': a.get('orig', ''), 'origAt': a.get('origAt', ''), 'pref': a.get('pref', ''), 'carryWhy': a.get('carryWhy', ''), 'durGiven': bool(a.get('dur')) and a.get('durSrc') != '按项目口径补'})
    days = sorted(set(a['date'] for a in appts))
    return {'id': raw['id'], 'staff': staff, 'rooms': rooms, 'proj': proj, 'shifts': sh, 'days': days, 'appts': appts, 'satClose': 750, 'close': 1050, 'open': 570}


# ---------------------------------------------------------------- 排班引擎（与网页版 engine.js 同一套逻辑）
def close_of(S, d):
    return S['satClose'] if widx(d) == 5 else S['close']


def shift_range(S, d, k):
    if not k or k in ('休息', '请假') or k not in S['shifts']:
        return None
    if widx(d) == 5:
        return [S['shifts'][k]['s'], S['satClose']] if k == '早班' else None
    return [S['shifts'][k]['s'], S['shifts'][k]['e']]


def shift_hours(S, d, k):
    if not k or k in ('休息', '请假'):
        return 0
    if widx(d) == 5 and k == '早班':
        return (S['satClose'] - S['shifts']['早班']['s']) / 60
    return S['shifts'][k]['h']


def min_shift(S, d, a, b):
    E, M = S['shifts']['早班'], S['shifts']['中班']
    if widx(d) == 5:
        return '早班' if b <= S['satClose'] and a >= E['s'] else None
    if a >= E['s'] and b <= E['e']:
        return '早班'
    if a >= M['s'] and b <= M['e']:
        return '中班'
    if a >= E['s'] and b <= S['shifts']['全班']['e']:
        return '全班'
    return None


def overlap(L, s, e):
    return any(x[0] < e and s < x[1] for x in L)


def lunch_slot(L):
    t = LUNCH_FROM
    while t + LUNCH_LEN <= LUNCH_TO:
        if not overlap(L, t, t + LUNCH_LEN):
            return t
        t += 10
    return None


def room_ok(w, d):
    return w['ok'] and not (w['mS'] and w['mS'] <= d <= w['mE'])


def schedule(S):
    st = {e['id']: {d: {'L': [], 'k': '休息'} for d in S['days']} for e in S['staff']}
    rm = {w['id']: {d: [] for d in S['days']} for w in S['rooms']}
    asg, gaps = {}, {}
    byid = {a['id']: a for a in S['appts']}
    P_ = {e['id']: e for e in S['staff']}

    def hours_of(e):
        return sum(shift_hours(S, d, st[e][d]['k']) for d in S['days'])

    def span(a):
        s = tm(a['t'])
        return s, s + a['occ']

    def can_take(e, a, d, s, en):
        P, slot = P_.get(e), st[e][d]
        if not P or P['role'] != a['role'] or not P['cert'] or not P['on'] or widx(d) not in P['avail']:
            return None
        if slot['k'] == '请假' or overlap(slot['L'], s, en):
            return None
        L = slot['L'] + [[s, en]]
        k = min_shift(S, d, min(x[0] for x in L), max(x[1] for x in L))
        if not k:
            return None
        cur = slot['k']
        if cur == '全班' and k != '全班':
            k = '全班'
        if cur == '早班' and k == '中班':
            k = '全班'
        if cur == '中班' and k == '早班':
            k = '全班'
        if k == '全班' and lunch_slot(L) is None:
            return None
        add = shift_hours(S, d, k) - shift_hours(S, d, cur)
        if hours_of(e) + add > WEEK_CAP:
            return None
        return {'k': k, 'add': add}

    def free_room(a, d, s, en):
        for w in S['rooms']:
            if w['type'] == a['room'] and room_ok(w, d) and not overlap(rm[w['id']][d], s, en):
                return w
        return None

    def place(a, e, w, k):
        d = a['date']
        s, en = span(a)
        st[e][d]['L'].append([s, en, a['id']])
        st[e][d]['k'] = k
        rm[w['id']][d].append([s, en, a['id']])
        asg[a['id']] = {'p': e, 'w': w['id']}

    def unplace(i):
        a, g = byid[i], asg.get(i)
        if not g:
            return
        d = a['date']
        st[g['p']][d]['L'] = [x for x in st[g['p']][d]['L'] if x[2] != i]
        rm[g['w']][d] = [x for x in rm[g['w']][d] if x[2] != i]
        del asg[i]
        L = st[g['p']][d]['L']
        st[g['p']][d]['k'] = (min_shift(S, d, min(x[0] for x in L), max(x[1] for x in L)) or st[g['p']][d]['k']) if L else '休息'

    def try_place(a):
        d = a['date']
        s, en = span(a)
        if d in S.get('closed', {}):
            return '公众假期闭店'
        if en > close_of(S, d):
            return '超过关门时间'
        w = free_room(a, d, s, en)
        cands = [(e['id'], can_take(e['id'], a, d, s, en)) for e in S['staff']]
        cands = [x for x in cands if x[1]]
        if not w:
            return '同类工位已被占满'
        if not cands:
            return '没有合格且有空的人员'
        cands.sort(key=lambda x: (x[1]['add'], len(st[x[0]][d]['L']), x[0]))
        place(a, cands[0][0], w, cands[0][1]['k'])
        return None

    # ---- 合并工时（规则 S12）：顾客的日期、时间、工位都不动，只换由谁接待。
    # 先约先得是一张一张往里放的，放前面的单时还不知道后面有什么单，容易出现“为一单开一个班”“上午一单下午一单变全班”。
    # 排完以后再看一遍：把零散的单交给当天已经上班、同岗位、有空的人，省下的班改成休息或从全班缩成半班。
    # 只有接预约岗位的总排班工时确实减少才换；硬规则（资质、不撞单、午休、周工时上限、周六只开早班）照样由 can_take 把关。
    def day_k(e, d):
        L = st[e][d]['L']
        return min_shift(S, d, min(x[0] for x in L), max(x[1] for x in L)) if L else '休息'

    def svc_hours():
        return sum(hours_of(e['id']) for e in S['staff'] if e['role'] in SVC)

    def try_move(e, d, ids):
        saved = {x: copy.deepcopy(st[x][d]) for x in st}
        saved_p = {i: asg[i]['p'] for i in ids}
        before = svc_hours()
        st[e][d]['L'] = [x for x in st[e][d]['L'] if x[2] not in ids]
        nk = day_k(e, d)
        ok = nk is not None
        if ok:
            st[e][d]['k'] = nk
            for i in sorted(ids, key=lambda i: (tm(byid[i]['t']), i)):
                a = byid[i]
                s, en = span(a)
                cands = [(x['id'], can_take(x['id'], a, d, s, en)) for x in S['staff'] if x['id'] != e]
                cands = [c for c in cands if c[1]]
                if not cands:
                    ok = False
                    break
                cands.sort(key=lambda c: (c[1]['add'], -len(st[c[0]][d]['L']), c[0]))
                p, r = cands[0]
                st[p][d]['L'].append([s, en, i])
                st[p][d]['k'] = r['k']
                asg[i]['p'] = p
        if ok and svc_hours() < before - 1e-9:
            return True
        for x in saved:
            st[x][d] = saved[x]
        for i, p in saved_p.items():
            asg[i]['p'] = p
        return False

    def tighten():
        am_end, pm_start = S['shifts']['早班']['e'], S['shifts']['中班']['s']
        for _ in range(20):
            changed = False
            slots = sorted((sum(x[1] - x[0] for x in st[e['id']][d]['L']), e['id'], d)
                           for e in S['staff'] if e['role'] in SVC for d in S['days'] if st[e['id']][d]['L'])
            for _, e, d in slots:
                L = st[e][d]['L']
                if not L:
                    continue
                every = [x[2] for x in L]
                opts = [every]                                   # 整天交出去 → 这天休息
                if st[e][d]['k'] == '全班':                      # 交出上午或下午的单 → 缩成中班 / 早班
                    am = {x[2] for x in L if x[1] <= am_end}
                    pm = {x[2] for x in L if x[0] >= pm_start}
                    opts += [[i for i in every if i not in pm], [i for i in every if i not in am]]
                for ids in opts:
                    if ids and try_move(e, d, ids):
                        changed = True
                        break
            if not changed:
                break

    # 先约先得：这周自己的预约按登记先后排；上周顺延 / 按偏好约过来的排在它们后面，只用剩下的空位（规则 S8，小组假设）
    order = sorted(S['appts'], key=lambda a: (1 if a.get('carry') else 0, a['reg'] or '', a['id']))
    for a in order:
        why = try_place(a)
        if why == '没有合格且有空的人员' and a['date'] not in S.get('closed', {}):      # 修补：把一张已排的单换给别人，腾出人手（不动顾客时间）
            d = a['date']
            s, en = span(a)
            blockers = [x[2] for e in S['staff'] if e['role'] == a['role'] for x in st[e['id']][d]['L'] if x[0] < en and s < x[1]]
            for bid in blockers:
                keep = asg[bid]
                unplace(bid)
                r1 = try_place(a)
                if not r1:
                    r2 = try_place(byid[bid])
                    if not r2:
                        why = None
                        break
                    unplace(a['id'])
                b = byid[bid]
                w0 = next(x for x in S['rooms'] if x['id'] == keep['w'])
                c0 = can_take(keep['p'], b, d, *span(b))
                place(b, keep['p'], w0, c0['k'] if c0 else st[keep['p']][d]['k'])
        if why:
            gaps[a['id']] = why
    if S.get('settings', {}).get('tighten', True):
        tighten()
    lunch, shift = {}, {}
    for e in S['staff']:
        for d in S['days']:
            if st[e['id']][d]['k'] == '全班':
                lunch[d + e['id']] = lunch_slot(st[e['id']][d]['L'])
    for d in S['days']:
        shift[d] = {}
        for e in S['staff']:
            shift[d][e['id']] = st[e['id']][d]['k'] if e['role'] in SVC else (('早班' if widx(d) == 5 else '全班') if widx(d) in e['avail'] else '休息')
    return {'shift': shift, 'asg': asg, 'gaps': gaps, 'lunch': lunch}


# ---------------------------------------------------------------- 工作版本 cur 上的操作（与网页版 ops.js 同一套逻辑）
def span(a):
    x, y = a['occ'].split('–')
    return tm(x), tm(y)


def from_schedule(S, R):
    a = []
    for x in S['appts']:
        s, g = tm(x['t']), R['asg'].get(x['id'])
        a.append({'id': x['id'], 'date': x['date'], 'wd': wd_of(x['date']), 't': x['t'], 'proj': x['proj'], 'role': x['role'], 'room': x['room'], 'occMin': x['occ'], 'occ': '%s–%s' % (x['t'], hm(s + x['occ'])), 'c': x['c'], 'reg': x['reg'], 'carry': x.get('carry', 0), 'orig': x.get('orig', ''), 'origAt': x.get('origAt', ''), 'pref': x.get('pref', ''), 'carryWhy': x.get('carryWhy', ''), 'p': g['p'] if g else '', 'w': g['w'] if g else '', 'res': '已分配' if g else '缺口', 'why': '' if g else R['gaps'].get(x['id'], '')})
    return {'a': a, 's': copy.deepcopy(R['shift']), 'lunch': copy.deepcopy(R['lunch']), 'uw': {}, 'rw': {}}


def busy(cur, d, key, val, skip=None, resv=None):
    L = [list(span(a)) + [a['id']] for a in cur['a'] if a['date'] == d and a['res'] != '缺口' and a[key] == val and a['id'] != skip]
    extra = cur['uw'].get(d + val) if key == 'p' else cur['rw'].get(d + val)
    L += [list(x) for x in (extra or [])]
    L += [[r['s'], r['e'], '推荐给 %s 的时段' % r['id']] for r in (resv or []) if r['d'] == d and r[key] == val]
    return L


def clash(L, s, e):
    return [x for x in L if x[0] < e and s < x[1]]


def leave_part(cur, d, e):
    """半天请假记在 uw 里（班次本身不变）：返回“上午请假”/“下午请假”，没有就返回空"""
    lv = [x for x in cur.get('uw', {}).get(d + e, []) if len(x) > 2 and x[2] == '请假']
    if not lv:
        return ''
    return '上午请假' if lv[0][0] < 810 else '下午请假'


def day_hours(S, cur, d, e):
    k = cur['s'].get(d, {}).get(e)
    h = shift_hours(S, d, k)
    lv = [x for x in cur.get('uw', {}).get(d + e, []) if len(x) > 2 and x[2] == '请假']
    if not lv or not h:
        return h
    sh = S['shifts'][k]
    s0, e0 = sh['s'], (S['satClose'] if widx(d) == 5 and k == '早班' else sh['e'])
    off = sum(max(0, min(e0, b) - max(s0, a)) for a, b, *_ in lv)
    return max(0, (e0 - s0 - off) / 60)   # 请了半天就不排午休，剩下的整段都算工时


def hours_cur(S, cur, e):
    return sum(day_hours(S, cur, d, e) for d in S['days'])


def lunch_of(cur, d, e):
    return lunch_slot([[x[0], x[1]] for x in busy(cur, d, 'p', e)])


def need_shift(S, cur, P, a, d, s, e, allow, resv=None):
    # resv：前面几张缺口已推荐、预留给它们的时段。算撞单、午休、班次时都要算上，推荐才不会落空
    k = cur['s'].get(d, {}).get(P['id']) or '休息'
    if not P['cert'] or P['role'] != a['role'] or widx(d) not in P['avail'] or k == '请假':
        return None
    L = busy(cur, d, 'p', P['id'], a['id'], resv)
    if clash(L, s, e):
        return None
    R = shift_range(S, d, k)
    if R and R[0] <= s and e <= R[1]:
        if k == '全班' and lunch_slot([[x[0], x[1]] for x in L] + [[s, e]]) is None:
            return None
        return {'k': k, 'change': False}
    if not allow:
        return None
    own = [list(span(x)) for x in cur['a'] if x['date'] == d and x['p'] == P['id'] and x['res'] != '缺口' and x['id'] != a['id']] + [[r['s'], r['e']] for r in (resv or []) if r['d'] == d and r['p'] == P['id']] + [[s, e]]
    nk = min_shift(S, d, min(x[0] for x in own), max(x[1] for x in own))
    if not nk:
        return None
    if (k == '早班' and nk == '中班') or (k == '中班' and nk == '早班'):
        nk = '全班'
    if nk == '全班' and lunch_slot([[x[0], x[1]] for x in L] + [[s, e]]) is None:
        return None
    if hours_cur(S, cur, P['id']) - shift_hours(S, d, k) + shift_hours(S, d, nk) > WEEK_CAP:
        return None
    return {'k': nk, 'change': nk != k, 'from': k}


def free_room_cur(S, cur, a, d, s, e, resv):
    for w in S['rooms']:
        if w['type'] == a['room'] and room_ok(w, d) and not clash(busy(cur, d, 'w', w['id'], a['id'], resv), s, e):
            return w
    return None


def fit(S, cur, a, d, s, e, allow, resv):
    if e > close_of(S, d):
        return None
    w = free_room_cur(S, cur, a, d, s, e, resv)
    if not w:
        return None
    best = None
    for P in S['staff']:
        if resv and clash([[r['s'], r['e']] for r in resv if r['d'] == d and r['p'] == P['id']], s, e):
            continue
        n = need_shift(S, cur, P, a, d, s, e, allow, resv)
        if not n:
            continue
        load = len([x for x in cur['a'] if x['date'] == d and x['p'] == P['id'] and x['res'] != '缺口'])
        score = (100 if n['change'] else 0) + load
        if not best or score < best['score']:
            best = {'p': P['id'], 'w': w['id'], 'k': n['k'], 'change': n['change'], 'from': n.get('from'), 'score': score}
    return best


def analyse_gap(S, cur, a, resv):
    s0, e0 = span(a)
    d0, close = a['date'], close_of(S, a['date'])
    ppl = [P for P in S['staff'] if P['role'] == a['role'] and P['cert']]
    rooms = [w for w in S['rooms'] if w['type'] == a['room']]
    pinfo = []
    for P in ppl:
        k = cur['s'].get(d0, {}).get(P['id']) or '休息'
        if widx(d0) not in P['avail']:
            pinfo.append('%s 当天不上班' % P['id'])
        elif k == '请假':
            pinfo.append('%s 请假' % P['id'])
        else:
            c = clash(busy(cur, d0, 'p', P['id'], a['id'], resv), s0, e0)
            pinfo.append('%s 当时在做 %s' % (P['id'], '、'.join(str(x[2]) for x in c)) if c else ('%s 休息，可叫回' % P['id'] if k == '休息' else '%s 有空' % P['id']))
    free_r = [w for w in rooms if room_ok(w, d0) and not clash(busy(cur, d0, 'w', w['id'], a['id'], resv), s0, e0)]
    rinfo = ('空工位 ' + '、'.join(w['id'] for w in free_r)) if free_r else ('工位全满（%s）' % '；'.join('%s: %s' % (w['id'], '、'.join(str(x[2]) for x in clash(busy(cur, d0, 'w', w['id'], a['id'], resv), s0, e0)) or '—') for w in rooms))
    over = e0 > close
    rows = []
    f0 = None if over else fit(S, cur, a, d0, s0, e0, True, resv)
    basis = '；'.join(pinfo + [rinfo] + (['做完 %s，关门 %s' % (hm(e0), hm(close))] if over else []))
    rows.append({'kind': '改人 / 叫回休息的人', 'ok': bool(f0), 'why': basis, 'cost': (COST['move'] + (COST['shift'] if f0['change'] else 0)) if f0 else None, 'calc': ('改派 %s + 改班 %s' % (COST['move'], COST['shift']) if f0['change'] else '改派 %s' % COST['move']) if f0 else '', 'fit': f0})
    if over:
        pf = [P for P in ppl if widx(d0) in P['avail'] and cur['s'].get(d0, {}).get(P['id']) != '请假' and not clash(busy(cur, d0, 'p', P['id'], a['id'], resv), s0, e0)]
        rows.append({'kind': '延时营业', 'ok': bool(pf and free_r), 'why': '要做到 %s，超出 %d 分钟；%s' % (hm(e0), e0 - close, basis), 'cost': None, 'calc': '延时成本需企业给权重' if pf and free_r else ''})
    else:
        rows.append({'kind': '延时营业', 'ok': False, 'why': '在营业时间内，不需要延时', 'cost': None, 'calc': ''})
    if d0 in S.get('closed', {}):
        rows.append({'kind': '向别店借人', 'ok': False, 'why': '这天是公众假期，门店闭店，借人也开不了门', 'cost': None, 'calc': ''})
    else:
        rows.append({'kind': '向别店借人', 'ok': None if free_r else False, 'why': '工位有空，但借人流程和成本要问企业' if free_r else '瓶颈是工位：%s，借人也没用' % rinfo, 'cost': None, 'calc': ''})
    slots, dur = [], e0 - s0

    dec = {}                                 # 顾客拒绝过的时段：和它重叠的时间都不再推荐
    for x in a.get('declined') or []:
        dd, tt = x.split('|')
        dec.setdefault(dd, []).append(tm(tt))

    pref = pref_of(a)

    def near(d, avoid=()):
        best, s = None, S['open']
        while s + dur <= close_of(S, d):
            f = None if (any(abs(s - x) < dur for x in dec.get(d, []) + list(avoid)) or not pref_ok(pref, d, s, s + dur)) else fit(S, cur, a, d, s, s + dur, False, resv)
            if f and (s != s0 or d != d0) and (not best or abs(s - s0) < abs(best['s'] - s0)):
                best = dict(f, d=d, s=s, e=s + dur)
            s += 10
        return best
    same = near(d0)
    if same:
        slots.append(dict(same, kind='sameDay', shift=same['s'] - s0))
    di = S['days'].index(d0) if d0 in S['days'] else 0
    others = sorted([d for d in S['days'] if d != d0], key=lambda x: (abs(S['days'].index(x) - di), x))
    for x in [near(d) for d in others]:
        if x and len([y for y in slots if y['kind'] == 'otherDay']) < 2:
            slots.append(dict(x, kind='otherDay', shift=None))
    # 一共给顾客 3 个时段可挑：当天没位置（比如公众假期闭店）或者别的日子不够，就在已有的日子里再找不重叠的时间补满
    for d in [d0] + others:
        while len(slots) < 3:
            x = near(d, [y['s'] for y in slots if y['d'] == d])
            if not x:
                break
            slots.append(dict(x, kind='sameDay' if d == d0 else 'otherDay', shift=(x['s'] - s0) if d == d0 else None))
        if len(slots) >= 3:
            break
    for x in slots:
        x['when'] = '%s|%s–%s' % (x['d'], hm(x['s']), hm(x['e']))
        x['cost'] = COST['rebook']
    ptxt = ('（按顾客说的方便时间：%s）' % pref['text']) if pref else ''
    if slots:
        slots[0]['rec'] = True
        rows.append({'kind': '和顾客改约', 'ok': True, 'why': '最近可约%s：%s，%s / %s%s' % (ptxt, slot_txt(slots[0]['when']), slots[0]['p'], slots[0]['w'], shift_txt(slots[0]['shift'])), 'cost': COST['rebook'], 'calc': '改约 %s' % COST['rebook']})
    else:
        rows.append({'kind': '和顾客改约', 'ok': False, 'why': '%s 至 %s 都找不到合适的时段%s' % (S['days'][0][5:], S['days'][-1][5:], ptxt), 'cost': None, 'calc': ''})
    nd = next_week_day(a['date'])
    n = int(a.get('carry') or 0)
    mx = (S.get('settings') or {}).get('maxCarry')
    if pref and not slots:
        lat = find_later(S, a, pref)
        if lat:
            when = '%s|%s–%s' % (lat['d'], hm(lat['s']), hm(lat['e']))
            rows.append({'kind': '按顾客偏好约到以后', 'ok': True, 'cost': COST['rebook'], 'calc': '改约 %s' % COST['rebook'], 'later': dict(lat, when=when),
                         'why': '顾客说%s方便，本周没有；%s %s%s' % (pref['text'], slot_txt(when),
                                ('那周已经排了班，程序查过这个时间有空位（%s / %s）' % (lat['p'], lat['w'])) if lat['checked'] else '那周的预约表还没导入，导入时这个时间没被那周的顾客约走就排进去',
                                '' if lat['checked'] else '（排不进会再提醒）')})
        else:
            rows.append({'kind': '按顾客偏好约到以后', 'ok': False, 'cost': None, 'calc': '', 'why': '往后已经排了班的几周里都找不到“%s”的空位' % pref['text']})
    can_next = (mx is None or n < mx) and not a.get('nextDeclined') and not pref
    rows.append({'kind': '顺延到下周', 'ok': can_next, 'cost': COST['rebook'] if can_next else None, 'calc': '改约 %s' % COST['rebook'] if can_next else '', 'next': nd,
                 'why': ('下周%s %s 同一时间 %s；下周导入时不挤占那周已经约好的顾客，在剩下的空位里先排（这单已顺延 %d 次%s）' % (wd_of(nd), nd[5:], a['occ'], n, '，门店设置最多 %d 次' % mx if mx is not None else '；不设次数，顾客只要这个时间就一直往后推，直到排上或顾客取消')) if can_next else
                        ('顾客已经说了方便的时间，按偏好处理' if pref else ('店长驳回过推到下周同一时间' if a.get('rejected') else '顾客不想顺延到下周') if a.get('nextDeclined') else ('门店设置不顺延（最多 0 次）' if mx == 0 else '已经顺延过 %d 次（门店设置的上限），还是排不上' % n))})
    feas = [r for r in rows if r['ok'] and r['cost'] is not None]
    if not feas:
        # 上面的做法都不行：交给客服问顾客哪些时间方便；顾客说了，客服记下，程序查过能约就直接排
        rows.append({'kind': '问顾客哪些时间方便', 'ok': True, 'cost': COST['rebook'], 'calc': '改约 %s' % COST['rebook'],
                     'why': '上面的做法都不行：客服问顾客哪些时间方便，记下后程序马上查，能约就直接排（这一周，或以后已经导入预约表的那周）'})
        feas = rows[-1:]
    if feas:
        m = feas[0]
        for r in feas:
            if r['cost'] < m['cost']:
                m = r
        m['rec'] = True
    return {'rows': rows, 'slots': slots}


PREF_WEEKS = 52     # 按顾客偏好往后找：不设几周的限制（还没导入的周按营业时间先定，导入时再查）；顾客说了具体日期就按那天找
PREF_WD = {'一': 0, '二': 1, '三': 2, '四': 3, '五': 4, '六': 5}


CN_NUM = {'一': 1, '二': 2, '两': 2, '三': 3, '四': 4, '五': 5, '六': 6, '七': 7, '八': 8, '九': 9, '十': 10, '十一': 11, '十二': 12}
HOUR_RE = r'(上午|早上|中午|下午|晚上)?\s*(\d{1,2}|十[一二]?|[一二两三四五六七八九])\s*(?:点|时|[:：](?=\d))\s*(半|\d{1,2}\s*分?|[一二三四五]十\s*分?)?\s*(以后|之后|以前|之前|左右|后|前)?'
PREF_FILLER = r'哪天都行|几点都行|只要|就要|一定要|非得|死守|那个|这个|顾客|客户|客人|他说|她说|说|觉得|比较|方便|有空|有时间|时间|时候|可以|能来|来|的|都|吧|呢|啊|哦|嗯|就|那天|那|偏好|想要|想|希望|只能|只有|要|在|你们|你去|帮忙|帮他|帮她|安排|一下|行|好|改到|换到|约到|约|或者|或|和|及|也|还|再|是|最好|了|他|她|这个|那个|开始|过来|到店|门店|呀|吗|么|[，,。、/;；!！?？\s]'


def _cn_int(x):
    if x.isdigit():
        return int(x)
    if '十' in x:
        a_, _, b_ = x.partition('十')
        return (CN_NUM.get(a_, 1) if a_ else 1) * 10 + (CN_NUM.get(b_, 0) if b_ else 0)
    return CN_NUM.get(x, 0)


def _hour(m, t):
    per, h, mn, suf = m.group(1) or '', m.group(2), m.group(3) or '', m.group(4) or ''
    h = int(h) if h.isdigit() else CN_NUM.get(h, 0)
    if mn.startswith('半'):
        mins = 30
    elif re.match(r'\d', mn):
        mins = int(re.match(r'\d+', mn).group(0))
    elif mn:
        mins = CN_NUM.get(mn[0], 0) * 10
    else:
        mins = 0
    if per in ('下午', '晚上') or (not per and not re.search('上午|早上', t) and 1 <= h <= 7) or (not per and '下午' in t and h < 12):
        h = h + 12 if h < 12 else h
    if per == '中午' and h < 6:
        h += 12
    return h * 60 + mins, suf


def parse_pref(text, base=None):
    """把客服记下的“顾客方便的时间”变成规则：哪几天（或哪几个日期）、几点开始 / 几点以后 / 上午下午。
    听得懂：周三上午、周二或周四下午、周六、周三 10 点以后、下周四四点、下下周二下午三点半、11-19 下午。
    “下周 / 下下周”按 base（这单所在那周的周一）换成具体日期。听不懂的字放在 unknown 里，不瞎猜。"""
    t = str(text or '').strip()
    if not t:
        return None
    rest = re.sub(r'[AC]\d{3,4}', ' ', t.upper())
    wk = None
    m = re.search(r'(下下|下|这|本)(?:个)?(?=周|星期|礼拜)', t)
    if m:
        wk = {'下下': 2, '下': 1, '这': 0, '本': 0}[m.group(1)]
        rest = rest.replace(m.group(0), ' ', 1)
    rel = []
    today = datetime.date.fromisoformat(base) if base else datetime.date.today()      # D5：模拟数据里“今天”= 正在排的那一周的周一
    for w_, k_ in (('大后天', 3), ('后天', 2), ('明天', 1), ('今天', 0)):
        if w_ in rest:
            rel.append((today + datetime.timedelta(days=k_)).isoformat())
            rest = rest.replace(w_, ' ')
    days = set()
    for g in re.findall(r'(?:周|星期|礼拜)([一二三四五六日天](?:\s*[、,，或和及/]\s*(?:周|星期|礼拜)?[一二三四五六日天])*)', t):
        days |= {PREF_WD.get(c, 6) for c in re.findall(r'[一二三四五六日天]', g)}
    rest = re.sub(r'(?:周|星期|礼拜)[一二三四五六日天](?:\s*[、,，或和及/]\s*(?:周|星期|礼拜)?[一二三四五六日天])*', ' ', rest)
    rest = re.sub(r'周|星期|礼拜', ' ', rest)
    if '工作日' in t or '平日' in t:
        days |= {0, 1, 2, 3, 4}
        rest = rest.replace('工作日', ' ').replace('平日', ' ')
    dates = list(rel)
    for mm, dd in re.findall(r'(\d{1,2})\s*[-月/]\s*(\d{1,2})\s*[号日]?', rest):
        y = int(base[:4]) if base else datetime.date.today().year
        try:
            dates.append(datetime.date(y, int(mm), int(dd)).isoformat())
        except ValueError:
            pass
    rest = re.sub(r'\d{1,2}\s*[-月/]\s*\d{1,2}\s*[号日]?', ' ', rest)
    # “下个月 12 号”“这个月 20 号”“15 号”：按这单所在那周（base）推算具体日期；只说几号、已经过了的，算下个月
    b0 = datetime.date.fromisoformat(base) if base else datetime.date.today()
    mo = re.search(r'(下下个月|下个月|这个月|本月)', rest)
    madd = {'下下个月': 2, '下个月': 1, '这个月': 0, '本月': 0}[mo.group(1)] if mo else None
    if mo:
        rest = rest.replace(mo.group(1), ' ')
    for dd in re.findall(r'(\d{1,2}|[一二三]?十[一二三四五六七八九]?|[一二三四五六七八九])\s*[号日]', rest):
        n_ = int(dd) if dd.isdigit() else _cn_int(dd)
        y_, m_ = b0.year, b0.month + (madd or 0)
        if madd is None and n_ < b0.day:
            m_ += 1
        y_ += (m_ - 1) // 12
        m_ = (m_ - 1) % 12 + 1
        try:
            dates.append(datetime.date(y_, m_, n_).isoformat())
        except ValueError:
            pass
    rest = re.sub(r'(\d{1,2}|[一二三]?十[一二三四五六七八九]?|[一二三四五六七八九])\s*[号日]', ' ', rest)
    lo, hi, at, tol = None, None, None, 0
    for m in re.finditer(HOUR_RE, t):
        v, suf = _hour(m, t)
        if suf in ('以后', '之后', '后'):
            lo = v
        elif suf in ('以前', '之前', '前'):
            hi = v
        else:
            at, tol = v, (30 if suf == '左右' else 0)
    rest = re.sub(HOUR_RE, ' ', rest)
    if re.search(r'上午|早上', t):
        lo, hi = (lo if lo is not None else 0), (hi if hi is not None else 13 * 60)
    if re.search(r'下午|晚上', t) and at is None and lo is None:
        lo, hi = 13 * 60, (hi if hi is not None else 24 * 60)
    rest = re.sub(r'上午|早上|中午|下午|晚上', ' ', rest)
    unknown = re.sub(PREF_FILLER, '', rest)
    if 6 in days:
        unknown += '周日（门店周日不营业）'
        days.discard(6)
    if not days and not dates and lo is None and hi is None and at is None and wk is None:
        return None
    if base and wk is not None:
        mon = datetime.date.fromisoformat(base) + datetime.timedelta(days=7 * wk)
        dates += [(mon + datetime.timedelta(days=k)).isoformat() for k in (sorted(days) or [0, 1, 2, 3, 4, 5])]
    return {'text': t, 'days': sorted(days) or [0, 1, 2, 3, 4, 5], 'dates': sorted(set(dates)), 'week': wk,
            'lo': lo or 0, 'hi': hi or 24 * 60, 'at': at, 'tol': tol, 'unknown': unknown}


def pref_desc(p):
    """把听懂的偏好写成一句标准的话（存档用，也给客服核对）"""
    WDN = '一二三四五六'
    if p.get('dates'):
        when = '、'.join('%s 周%s' % (d[5:], WDN[widx(d)]) for d in p['dates'])
    else:
        when = ('周' + '或周'.join(WDN[x] for x in p['days'])) if p['days'] != [0, 1, 2, 3, 4, 5] else '哪天都行'
    if p.get('at') is not None:
        tm_ = '%s %s' % (hm(p['at']), '左右' if p.get('tol') else '开始')
    elif p['lo'] == 0 and p['hi'] == 13 * 60:
        tm_ = '上午'
    elif p['lo'] == 13 * 60 and p['hi'] == 24 * 60:
        tm_ = '下午'
    elif p['lo'] or p['hi'] < 24 * 60:
        tm_ = ' '.join(x for x in (('%s 以后' % hm(p['lo'])) if p['lo'] else '', ('%s 以前' % hm(p['hi'])) if p['hi'] < 24 * 60 else '') if x)
    else:
        tm_ = '几点都行'
    return '%s %s' % (when, tm_)


def pref_ok(pref, d, s, e):
    if not pref:
        return True
    if pref.get('dates'):
        if d not in pref['dates']:
            return False
    elif widx(d) not in pref['days']:
        return False
    if pref.get('at') is not None:
        return abs(s - pref['at']) <= pref.get('tol', 0)
    return s >= pref['lo'] and e <= pref['hi']


def pref_of(a):
    return parse_pref(a.get('pref')) if isinstance(a.get('pref'), str) else a.get('pref')


def week_mon(d):
    x = datetime.date.fromisoformat(d)
    return (x - datetime.timedelta(days=x.weekday())).isoformat()


def _pref_days(pref, wk_mon):
    """偏好在这一周对应哪几天"""
    import datetime as _dt
    m = _dt.date.fromisoformat(wk_mon) if isinstance(wk_mon, str) else wk_mon
    ds = [(m + _dt.timedelta(days=i)).isoformat() for i in range(6)]
    if pref.get('dates'):
        return [d for d in ds if d in pref['dates']]
    return [d for d in ds if widx(d) in pref['days']]


def _holidays():
    try:
        return {r.get('日期'): r.get('名称') for r in read_csv(HOLIDAY_FILE)}
    except Exception:
        return {}


def scan_pref(S2, st2, a, days, pref, dur, near_to, limit=1, skip=None, use_pref=True):
    """在一周里按偏好找能约的时间（st2 为 None 表示那周还没导入：只看营业时间和假期，不看有没有人约）"""
    out = []
    tmp = dict(a, id=skip or a['id'])
    hol = _holidays()
    dec = {}                            # 顾客拒绝过的、店长驳回过的时间：和它重叠的不再找
    for x in a.get('declined') or []:
        dd, tt = x.split('|')
        dec.setdefault(dd, []).append(tm(tt[:5]))
    for d in days:
        if st2:
            if d not in S2['days'] or d in S2.get('closed', {}):
                continue
        elif d in hol and store_settings(S2['id'])['holiday'] == '闭店':
            continue
        s = S2['open']
        while s + dur <= close_of(S2, d):
            if not any(abs(s - x) < dur for x in dec.get(d, [])) and (not use_pref or pref_ok(pref, d, s, s + dur)):
                if st2:
                    tmp['date'] = d
                    f = fit(S2, st2['cur'], tmp, d, s, s + dur, False, pending_alts(st2['cur'], skip=skip))
                    if f:
                        out.append(dict(f, d=d, s=s, e=s + dur, checked=True))
                else:
                    out.append({'d': d, 's': s, 'e': s + dur, 'checked': False})
            s += 10
    out.sort(key=lambda x: (abs(x['s'] - near_to), x['d']))
    res = []
    for x in out:                       # 给顾客的几个时间互不重叠
        if any(y['d'] == x['d'] and abs(y['s'] - x['s']) < dur for y in res):
            continue
        res.append(x)
        if len(res) >= limit:
            break
    return res


def find_later(S, a, pref, weeks=PREF_WEEKS):
    """按顾客偏好往后几周找：那周已经有排班的，真的去查空位；还没导入的，只看营业时间和假期；导入时先排那周自己的顾客，再用剩下的空位（S8）"""
    import datetime as _dt
    base = (a.get('orig') or a['id'])
    d0 = _dt.date.fromisoformat(a['date'])
    mon = d0 - _dt.timedelta(days=d0.weekday())
    dur = int(a.get('occMin') or (span(a)[1] - span(a)[0]))
    near_to = pref['at'] if pref.get('at') is not None else span(a)[0]
    for k in range(1, weeks + 1):
        wk = mon + _dt.timedelta(days=7 * k)
        days = _pref_days(pref, wk)
        if not days:
            continue
        ds = '%s-%s' % (S['id'][:3], wk.strftime('%Y%m%d'))
        st2 = load_state(ds, need=False) if os.path.isdir(os.path.join(DATA, ds)) else None
        S2 = load_store(ds) if st2 else S
        hit = scan_pref(S2, st2, dict(a, date=None), days, pref, dur, near_to, skip='TMP-' + base)
        if hit:
            return dict(hit[0], ds=ds)
    return None


def pref_from_ai(S, mon, t):
    """大模型把顾客的话翻译成的具体时间（几号、几点到几点），程序先核一遍合不合理，再变成程序用的格式。
    t = {'dates': ['2026-11-19', ...], 'from': '14:00', 'to': '16:00', 'at': '16:00', 'anytime': bool}"""
    import datetime as _dt
    ds = []
    for d in t.get('dates') or []:
        try:
            ds.append(_dt.date.fromisoformat(str(d)[:10]))
        except ValueError:
            return None, '“%s”不是有效的日期' % d
    if not ds:
        return None, '没说是哪一天（哪一周的星期几，或者几号）'
    m0 = _dt.date.fromisoformat(mon)
    for d in ds:
        if d < m0:
            return None, '%s 比正在排的这一周（%s 起）还早' % (d.isoformat()[5:], mon[5:])
        if d > m0 + _dt.timedelta(days=7 * PREF_WEEKS):
            return None, '%s 太远了（超过一年）' % d.isoformat()[5:]
        if d.weekday() == 6:
            return None, '%s 是周日，门店周日不营业' % d.isoformat()[5:]
    def mm(x):
        if not x:
            return None
        m = re.match(r'^(\d{1,2})[:：](\d{2})$', str(x).strip())
        return int(m.group(1)) * 60 + int(m.group(2)) if m else -1
    lo, hi, at = mm(t.get('from')), mm(t.get('to')), mm(t.get('at'))
    if -1 in (lo, hi, at):
        return None, '时间要写成 14:00 这样'
    if lo is not None and hi is not None and lo >= hi:
        return None, '时间段不对：%s 到 %s' % (t.get('from'), t.get('to'))
    if lo is None and hi is None and at is None and not t.get('anytime'):
        return None, '没说几点（上午、下午，还是几点）'
    p = {'text': '', 'days': sorted({d.weekday() for d in ds}), 'dates': sorted(d.isoformat() for d in ds), 'week': None,
         'lo': lo or 0, 'hi': hi if hi is not None else 24 * 60, 'at': at, 'tol': 0, 'unknown': ''}
    return p, ''


def pref_check(sid, i, text, ai=None):
    """客服一记下“顾客方便的时间”，马上查一遍：听懂了什么、约不约得上、约不上为什么、那几天还能约什么。打电话时就能当场告诉顾客。"""
    S = load_store(sid)
    st = load_state(sid)
    a = next((x for x in st['cur']['a'] if x['id'] == i), None)
    if not a:
        return {'ok': False, 'understood': False, 'msg': '这一周没有预约 %s' % i}
    mon = week_mon(a['date'])
    strict = bool(re.search(r'原来的?时间|原时间|原来那个时间|同一时间|一样的时间', text))
    if strict:
        # “只要原来的时间”：每周同一天、同一时间往后找（死守原时间，一直顺延到排上或顾客取消）
        orig = a.get('prev', {}).get('date') or a['date']
        ot = (a.get('prev') or {}).get('t') or a['t']
        text = re.sub(r'原来的?时间|原时间|原来那个时间|同一时间|一样的时间', ' %s %s ' % (wd_of(orig), ot), text)
    if ai is not None:              # 大模型已经翻译好了：程序只核对，不再自己猜
        p, err = pref_from_ai(S, mon, ai)
        if not p:
            return {'ok': False, 'understood': False, 'msg': '客服说的“%s”，AI 理解后有问题：%s。请再问清楚顾客' % (text, err)}
        p['text'] = text
        strict = False
    else:
        p = parse_pref(text, mon)
    eg = '可以这样说：周三上午、周二或周四下午、下周四下午四点、周三 10 点以后、11-19 下午'
    if not p:
        return {'ok': False, 'understood': False, 'msg': '没听懂“%s”说的是哪天、几点。%s' % (text, eg)}
    if p['unknown']:
        return {'ok': False, 'understood': False, 'msg': '“%s”里“%s”没听懂，请再问清楚顾客是哪天、几点。%s' % (text, p['unknown'], eg)}
    if p.get('at') is None and p['lo'] == 0 and p['hi'] == 24 * 60 and not re.search(r'都行|都可以|随便|全天|一整天|哪个时间都|什么时间都', text):
        # 只说了哪天、没说几点：先问清楚，再交给程序找
        return {'ok': False, 'understood': False, 'msg': '顾客说的是 %s，但没说几点。请问顾客：上午、下午，还是几点？如果那天什么时间都行，就说“%s 都行”' % (pref_desc(p).replace(' 几点都行', ''), text)}
    if not strict and not p.get('dates'):
        # 没说哪一周：先问清楚是这周、下周还是下下周，再交给程序找（S9）
        import datetime as _dt
        m0 = _dt.date.fromisoformat(mon)
        wk = lambda k: '、'.join('%s %s' % (d[5:], wd_of(d)) for d in _pref_days(p, m0 + _dt.timedelta(days=7 * k))) or '那周没有这一天'
        return {'ok': False, 'understood': False, 'msg': '顾客说的是“%s”，没说是哪一周。请问顾客：这周（%s）、下周（%s），还是下下周（%s）？问清楚后再记，比如“下周四下午”' % (
            text, wk(0), wk(1), wk(2))}
    desc = pref_desc(p)
    dur = int(a.get('occMin') or (span(a)[1] - span(a)[0]))
    near_to = p['at'] if p.get('at') is not None else span(a)[0]
    hit = None
    days0 = [d for d in _pref_days(p, mon) if d in S['days']]
    if days0:
        h = scan_pref(S, st, a, days0, p, dur, near_to, skip=i)
        hit = dict(h[0], ds=sid) if h else None
    if not hit:
        hit = find_later(S, a, p)
    head = '顾客说“%s”，听懂的是：%s（%s 约 %d 分钟）' % (text, desc, a['proj'], dur)
    if hit:
        when = '%s %s %s–%s' % (hit['d'][5:], wd_of(hit['d']), hm(hit['s']), hm(hit['e']))
        hit['when'] = '%s|%s–%s' % (hit['d'], hm(hit['s']), hm(hit['e']))
        return {'ok': True, 'understood': True, 'canon': desc, 'hit': hit, 'pref': p, 'msg': '%s。查过了：%s%s' % (
            head, ('能约 %s' % when) if hit.get('checked') else ('按营业时间，%s %s 有这个时间' % (hit['d'][5:], wd_of(hit['d']))), '（%s / %s），确认后直接排进去，请当场告诉顾客这个时间' % (hit['p'], hit['w']) if hit.get('checked')
            else '——不过 %s 那周的预约表还没导入，现在还不能排：确认后先记下顾客的要求，那周导入后程序再按这个要求排。请先跟顾客说：那周的班表出来后再告诉您确切时间' % hit['d'][5:])}
    # 约不上：说清楚为什么，再给几个那几天能约的时间，让客服当场问顾客
    import datetime as _dt
    why, alt = [], []
    for k in range(0, 9):
        wk = _dt.date.fromisoformat(mon) + _dt.timedelta(days=7 * k)
        days = _pref_days(p, wk)
        if not days:
            continue
        ds = '%s-%s' % (sid[:3], wk.strftime('%Y%m%d'))
        st2 = st if ds == sid else (load_state(ds, need=False) if os.path.isdir(os.path.join(DATA, ds)) else None)
        S2 = S if ds == sid else (load_store(ds) if st2 else S)
        hol = _holidays()
        for d in days:
            if (st2 and d in S2.get('closed', {})) or (not st2 and d in hol and store_settings(sid)['holiday'] == '闭店'):
                why.append('%s %s 是公众假期，门店闭店' % (d[5:], wd_of(d)))
            elif p.get('at') is not None and p['at'] < S2['open']:
                why.append('门店 %s 才开门' % hm(S2['open']))
            elif p.get('at') is not None and p['at'] + dur > close_of(S2, d):
                why.append('%s %s 门店 %s 关门，%s 要 %d 分钟（含准备），%s 开始做不完' % (d[5:], wd_of(d), hm(close_of(S2, d)), a['proj'], dur, hm(p['at'])))
            elif p['lo'] >= close_of(S2, d):
                why.append('%s %s 门店 %s 就关门了' % (d[5:], wd_of(d), hm(close_of(S2, d))))
            elif p['lo'] + dur > close_of(S2, d):
                why.append('%s %s 门店 %s 关门，%s 要 %d 分钟（含准备），%s 以后开始做不完' % (d[5:], wd_of(d), hm(close_of(S2, d)), a['proj'], dur, hm(p['lo'])))
            elif p['lo'] + dur > min(p['hi'], close_of(S2, d)):
                why.append('%s %s 这个时间段太短，%s 要 %d 分钟' % (d[5:], wd_of(d), a['proj'], dur))
            else:
                why.append('%s %s 这个时间%s、%s 都被别的顾客约了' % (d[5:], wd_of(d), a['role'], a['room']))
        if not alt:
            alt = scan_pref(S2, st2, dict(a, date=None) if ds != sid else a, [d for d in days if d in (S2['days'] if st2 else days)], p, dur, near_to, limit=3,
                            skip=i if ds == sid else 'TMP-' + i, use_pref=False)
        if p.get('dates') or p.get('at') is not None:
            if why and alt:
                break
        if k >= 1 and why:
            break
    why = list(dict.fromkeys(why))[:3]
    alts = ['%s %s %s–%s' % (x['d'][5:], wd_of(x['d']), hm(x['s']), hm(x['e'])) for x in alt]
    return {'ok': False, 'understood': True, 'canon': desc, 'alts': alts, 'pref': p,
            'msg': '%s。查过了：约不上——%s。%s' % (head, '；'.join(why) or '往后已经排了班的几周里都没有这个时间的空位',
                                             ('那几天能约的：%s。请现在就问顾客要不要换成其中一个' % '、'.join(alts)) if alts else '那几天都约不上，请问顾客还有没有别的方便时间')}


def carry_label(a):
    """从上周顺延过来的预约：一眼看出是上周的哪一单、原来约在什么时候、哪位顾客"""
    if not a.get('carry'):
        return ''
    at = a.get('origAt') or ''
    when = ('%s %s %s' % (at[5:10], wd_of(at[:10]), at[11:])) if len(at) >= 16 else at
    pf = a.get('pref') if isinstance(a.get('pref'), str) else (a.get('pref') or {}).get('text', '')
    return '上周顺延%s：原 %s（%s，顾客 %s%s）' % ('（第 %d 次）' % a['carry'] if int(a['carry']) > 1 else '', a.get('orig') or '?', when or '原时间不详', a.get('c', ''), '，顾客说%s方便' % pf if pf else '')


def next_week_day(d):
    import datetime as _dt
    return (_dt.date.fromisoformat(d) + _dt.timedelta(days=7)).isoformat()


CARRY_HEAD = ['门店', '原预约编号', '顾客编号', '项目', '预计时长分钟', '所需岗位', '所需工位', '登记时间', '原日期', '原时间', '顺延到日期', '开始时间', '顺延次数', '状态', '来自数据集', '新预约编号', '记录时间', '顾客偏好', '顺延原因']


def carry_reason(a):
    """为什么顺延：上一周为什么排不上 + 顾客怎么回复的（写进顺延清单，下一周的处置栏里照着显示）"""
    why = a.get('why') or ((a.get('prev') or {}).get('why')) or '那周排不上'
    why = why.replace('上周顺延来的：', '')
    parts = ['%s %s %s 排不上：%s' % (a['date'][5:], wd_of(a['date']), a['t'], why)]
    if a.get('declined'):
        parts.append('给顾客的 %d 个时段顾客都不方便' % len(a['declined']))
    pf = a.get('pref') if isinstance(a.get('pref'), str) else (a.get('pref') or {}).get('text', '')
    parts.append('顾客说%s方便，按这个时间约到以后' % pf if (pf and a.get('later')) else '顾客同意顺延到下周同一时间')
    return '；'.join(parts)


def carry_add(sid, S, a, nd, status='待导入', new_id=''):
    """顾客同意顺延（或按偏好约到以后的周）：记进 结果/顺延清单.csv，那周导入预约表时自动加进去（不挤占那周已约好的顾客，规则 S8）"""
    f = os.path.join(os.path.dirname(sdir(sid)), '顺延清单.csv')
    L = a.get('later') or {}
    t = hm(L['s']) if L.get('s') is not None else a['t']
    dur = int(a['occMin']) - S['proj'].get(a['proj'], {}).get('prep', 10) if a.get('occMin') else ''
    pref = a.get('pref') if isinstance(a.get('pref'), str) else (a.get('pref') or {}).get('text', '')
    rows = list(csv.reader(open(f, encoding='utf-8-sig'))) if os.path.exists(f) else []
    if not rows or rows[0] != CARRY_HEAD:          # 旧表头升级：补上新列
        old = rows
        rows = [CARRY_HEAD] + [r + [''] * (len(CARRY_HEAD) - len(r)) for r in old[1:]] if old else [CARRY_HEAD]
    rows.append([sid[:3], a.get('orig') or a['id'], a['c'], a['proj'], dur, a['role'], a['room'], a['reg'],
                 a['date'], a['t'], nd, t, int(a.get('carry') or 0) + 1, status, sid, new_id, now(), pref, carry_reason(a)])
    with open(f, 'w', encoding='utf-8-sig', newline='') as fh:
        csv.writer(fh).writerows(rows)
    return f


def week_ds(sid, d):
    import datetime as _dt
    x = _dt.date.fromisoformat(d)
    return '%s-%s' % (sid[:3], (x - _dt.timedelta(days=x.weekday())).strftime('%Y%m%d'))


def next_week_slot(sid, S, a, nd):
    """下周的班表已经排好：先看同一时间有没有空位，没有就找那一周里离原时间最近的；下周还没排班就返回 None（只能先问顾客同不同意，排好再告诉具体时间）"""
    ds = week_ds(sid, nd)
    if not os.path.isdir(os.path.join(DATA, ds)):
        return None
    st2 = load_state(ds, need=False)
    if not st2:
        return None
    S2 = load_store(ds)
    s0, e0 = span(a)
    dur = e0 - s0
    tmp = dict(a, id='TMP-' + a['id'], date=nd)
    if nd in S2['days'] and nd not in S2.get('closed', {}):
        f = fit(S2, st2['cur'], tmp, nd, s0, e0, False, pending_alts(st2['cur']))
        if f:
            return dict(f, d=nd, s=s0, e=e0, ds=ds)
    days = sorted([d for d in S2['days'] if d not in S2.get('closed', {})], key=lambda d: (d != nd, abs(S2['days'].index(d) - (S2['days'].index(nd) if nd in S2['days'] else 0))))
    hit = scan_pref(S2, st2, dict(a, date=None), days, None, dur, s0, limit=1, skip='TMP-' + a['id'], use_pref=False)
    return dict(hit[0], ds=ds) if hit else None


def book_into(sid, S, a, d, s0, e0, why=''):
    """把这单直接写进以后那周（那周已经有排班）：这个时间有空位就排上；被那周已约好的顾客占了，就作为缺口进那周，在那周处理（规则 S8：不挤占已约好的顾客）"""
    ds = week_ds(sid, d)
    S2, st2 = load_store(ds), load_state(ds)
    used = {x['id'] for x in st2['cur']['a']}
    n = 1
    while 'A9%03d' % n in used:
        n += 1
    nid = 'A9%03d' % n
    tmp = dict(a, id=nid, date=d)
    f = fit(S2, st2['cur'], tmp, d, s0, e0, False, pending_alts(st2['cur'])) if d not in S2.get('closed', {}) else None
    pref = a.get('pref') if isinstance(a.get('pref'), str) else (a.get('pref') or {}).get('text', '')
    dur = int(a['occMin']) - S['proj'].get(a['proj'], {}).get('prep', 10)
    st2['cur']['a'].append({'id': nid, 'date': d, 'wd': wd_of(d), 't': hm(s0), 'proj': a['proj'], 'role': a['role'], 'room': a['room'],
                            'occMin': a['occMin'], 'occ': '%s–%s' % (hm(s0), hm(e0)), 'c': a['c'], 'reg': a['reg'], 'carry': int(a.get('carry') or 0) + 1,
                            'orig': a.get('orig') or a['id'], 'origAt': '%s %s' % (a['date'], a['t']), 'pref': pref, 'carryWhy': carry_reason(a),
                            'p': f['p'] if f else '', 'w': f['w'] if f else '', 'res': '已分配' if f else '缺口',
                            'why': '' if f else '上周顺延来的：这个时间那周已有顾客约了（不挤占已约好的顾客）'})
    if f and st2['cur']['s'][d].get(f['p']) == '全班':
        st2['cur']['lunch'][d + f['p']] = lunch_of(st2['cur'], d, f['p'])
    md = os.path.join(DATA, ds, '预约明细.csv')            # 预约明细里也加一行，以后重排这周不会丢
    rows = list(csv.reader(open(md, encoding='utf-8-sig')))
    head = rows[0]
    for c in ('顺延次数', '原预约编号', '原预约时间', '顾客偏好', '顺延原因'):
        if c not in head:
            head.append(c)
            for r in rows[1:]:
                r.append('')
    row = {'预约编号': nid, '日期': d, '开始时间': hm(s0), '项目': a['proj'], '预计时长分钟': dur, '所需岗位': a['role'], '所需工位': a['room'],
           '登记时间': a['reg'], '顾客编号': a['c'], '时长来源': '上周顺延', '顺延次数': int(a.get('carry') or 0) + 1, '原预约编号': a.get('orig') or a['id'],
           '原预约时间': '%s %s' % (a['date'], a['t']), '顾客偏好': pref, '顺延原因': carry_reason(a)}
    rows.append([row.get(h, '') for h in head])
    with open(md, 'w', encoding='utf-8-sig', newline='') as fh:
        csv.writer(fh).writerows(rows)
    touch(st2, 'C4 ' + nid)
    save_state(ds, st2, S2)
    log(ds, st2, '改约通知', '%s 由上周 %s 顺延过来%s：%s %s，%s' % (nid, a.get('orig') or a['id'], '（顾客说%s方便）' % pref if pref else '', wd_of(d), hm(s0),
                                                       '%s / %s' % (f['p'], f['w']) if f else '这个时间已有顾客约了，作为缺口在这一周处理'))
    carry_add(sid, S, a, d, status='已约上' if f else '已进那周（缺口）', new_id=nid)
    a['booked'] = {'ds': ds, 'nid': nid, 'p': f['p'] if f else '', 'w': f['w'] if f else '', 'when': '%s|%s–%s' % (d, hm(s0), hm(e0)), 'ok': bool(f)}
    print('【写入其他周】' + ds)
    if f:
        return '已直接写进 %s 那周的草稿（编号 %s，%s / %s），那周店长发布后生效' % (d[5:], nid, f['p'], f['w'])
    return '%s 那周这个时间已有顾客约了，不挤占他们；这单作为缺口（编号 %s）进了那周，在那周的“排班缺口”里处理' % (d[5:], nid)


def book_later(sid, S, a):
    L = a['later']
    return book_into(sid, S, a, L['d'], L['s'], L['e'])


def place_next(sid, S, a, d):
    """顾客同意顺延/约到以后：那周已经有排班就直接写进去；还没导入就记进顺延清单，导入时加进去"""
    L = a.get('later') or {}
    s0 = L.get('s') if L.get('s') is not None else span(a)[0]
    e0 = L.get('e') if L.get('e') is not None else span(a)[1]
    ds = week_ds(sid, d)
    if os.path.isdir(os.path.join(DATA, ds)) and load_state(ds, need=False):
        return book_into(sid, S, a, d, s0, e0)
    carry_add(sid, S, a, d)
    return '已记进 结果/顺延清单.csv，%s 那周导入预约表时自动加进去（不挤占那周已约好的顾客）' % d[5:]


def undo_carry(sid, a, why):
    """撤销这单约到以后那周的安排：顺延清单里那一行作废；已经写进那周的，把那周的这一单删掉（那周草稿少了这一单，那周再发布）"""
    a.pop('later', None)
    a.pop('nextTo', None)
    a.pop('booked', None)
    f = os.path.join(os.path.dirname(sdir(sid)), '顺延清单.csv')
    if not os.path.exists(f):
        return ''
    rows = list(csv.reader(open(f, encoding='utf-8-sig')))
    if not rows:
        return ''
    H = {h: k for k, h in enumerate(rows[0])}
    hit = [r for r in rows[1:] if r[H['来自数据集']] == sid and r[H['原预约编号']] == (a.get('orig') or a['id']) and not r[H['状态']].startswith('作废')]
    if not hit:
        return ''
    r = hit[-1]
    old, nid, d = r[H['状态']], r[H['新预约编号']], r[H['顺延到日期']]
    r[H['状态']] = '作废（%s）' % why
    with open(f, 'w', encoding='utf-8-sig', newline='') as fh:
        csv.writer(fh).writerows(rows)
    note = '顺延清单里那一行已作废'
    ds = week_ds(sid, d)
    if nid and old != '待导入' and os.path.isdir(os.path.join(DATA, ds)):
        st2 = load_state(ds, need=False)
        if st2 and any(x['id'] == nid for x in st2['cur']['a']):
            S2 = load_store(ds)
            st2['cur']['a'] = [x for x in st2['cur']['a'] if x['id'] != nid]
            st2['rebook'] = [x for x in st2.get('rebook', []) if x['id'] != nid]
            md = os.path.join(DATA, ds, '预约明细.csv')
            mr = list(csv.reader(open(md, encoding='utf-8-sig')))
            mr = [mr[0]] + [x for x in mr[1:] if x[0] != nid]
            with open(md, 'w', encoding='utf-8-sig', newline='') as fh:
                csv.writer(fh).writerows(mr)
            touch(st2, '撤销 ' + nid)
            save_state(ds, st2, S2)
            log(ds, st2, '改约通知', '%s（由上一周 %s 约过来）撤销：%s' % (nid, a.get('orig') or a['id'], why))
            note = '%s 那周的 %s 已删掉' % (d[5:], nid)
    return note


def pending_alts(cur, skip=None):
    """已经发给顾客、等顾客挑的备选时段：先替他们留着，别的缺口不推荐这些时段。"""
    return [dict(x, id=a['id']) for a in cur['a'] if a['res'] == '待顾客确认' and a['id'] != skip for x in a.get('alts') or []]


def when_span(when):
    d, r = when.split('|')
    x, y = r.split('–')
    return d, tm(x), tm(y)


def waitlist(S, cur, resv=None):
    """候补的单：原时段现在能不能排回去。"""
    out = []
    for a in cur['a']:
        if a['res'] != '候补':
            continue
        if a['date'] in S.get('closed', {}):
            a['closedDay'] = True
            out.append((a, None))
            continue
        s0, e0 = span(a)
        f = fit(S, cur, a, a['date'], s0, e0, True, resv or [])
        out.append((a, f))
    return out


def analyse_all(S, cur):
    lst = sorted([a for a in cur['a'] if a['res'] == '缺口' and not a.get('handled')], key=lambda x: (x['reg'] or '', x['id']))
    resv, AN = pending_alts(cur), {}
    for w, f in waitlist(S, cur, resv):      # 候补的顾客先来先得：原时段空出来就先替他留着
        if f:
            s0, e0 = span(w)
            resv.append({'d': w['date'], 's': s0, 'e': e0, 'p': f['p'], 'w': f['w'], 'id': w['id']})
    cw = copy.deepcopy(cur)      # 推演用：前面的单若要叫回员工，班次变化也算进去
    for a in lst:
        r = analyse_gap(S, cw, a, resv)
        AN[a['id']] = r
        rec = next((x for x in r['rows'] if x.get('rec')), None)
        pk = None
        if rec and rec['kind'] == '和顾客改约':
            pk = r['slots'][0]
        elif rec and rec.get('fit'):
            s, e = span(a)
            pk = dict(rec['fit'], d=a['date'], s=s, e=e)
            if rec['fit']['change']:
                cw['s'][a['date']][rec['fit']['p']] = rec['fit']['k']
        if pk:
            resv.append({'d': pk['d'], 's': pk['s'], 'e': pk['e'], 'p': pk['p'], 'w': pk['w'], 'id': a['id']})
    return lst, AN


def exact_best(S, base, order, t, node_cap=400000):
    """检验用：把受影响的每张预约所有可行的安排都试一遍（谁接、用哪个工位、要不要改班，或留作缺口），
    找出成本最低的组合。用分支定界：算到一半已经比目前最好的贵，就不再往下试。"""
    nx = copy.deepcopy(base)
    items = []
    for a0 in order:
        a = next(x for x in nx['a'] if x['id'] == a0['id'])
        a['p0'], a['w0'] = a['p'], a['w']
        a['res'], a['p'], a['w'] = '缺口', '', ''
        items.append(a)
    stats = {'leaves': 0, 'nodes': 0, 'capped': False}
    best = {'cost': None, 'pick': None}
    pick = [None] * len(items)

    def shift_n():
        n = 0
        for dd in nx['s']:
            for e in nx['s'][dd]:
                if nx['s'][dd][e] != base['s'][dd][e] and base['s'][dd][e] != '请假' and nx['s'][dd][e] != '请假':
                    n += 1
        return n

    def options(a):
        d, (s, e) = a['date'], span(a)
        out = []
        if e <= close_of(S, d):
            rooms = [w for w in S['rooms'] if w['type'] == a['room'] and room_ok(w, d) and not clash(busy(nx, d, 'w', w['id'], a['id']), s, e)]
            for P in S['staff']:
                n = need_shift(S, nx, P, a, d, s, e, True)
                if not n:
                    continue
                for w in rooms:
                    out.append((P['id'], w['id'], n))
        # 先试“原来的人和工位”，再试不用改班的，最后才是改班的；缺口放最后
        out.sort(key=lambda o: (not (o[0] == a.get('p0') and o[1] == a.get('w0')), o[2]['change']))
        return out

    def rec(i, moved, gaps):
        stats['nodes'] += 1
        if stats['nodes'] > node_cap:
            stats['capped'] = True
            return
        cost = shift_n() * COST['shift'] + moved * COST['move'] + gaps * COST['rebook']
        if best['cost'] is not None and cost >= best['cost']:
            return
        if i == len(items):
            stats['leaves'] += 1
            best['cost'], best['pick'] = cost, list(pick)
            return
        a = items[i]
        d = a['date']
        for pid, wid, n in options(a):
            old = nx['s'][d][pid]
            if n['change']:
                nx['s'][d][pid] = n['k']
            a['p'], a['w'], a['res'] = pid, wid, '已分配'
            pick[i] = (pid, wid, n['k'] if n['change'] else None)
            mv = 1 if (not a.get('added') and (pid != a['p0'] or wid != a['w0'])) else 0
            rec(i + 1, moved + mv, gaps)
            a['p'], a['w'], a['res'] = '', '', '缺口'
            nx['s'][d][pid] = old
        pick[i] = None
        rec(i + 1, moved, gaps + 1)

    rec(0, 0, 0)
    if best['pick'] is None:
        return None, stats
    # 按最优选择重建一份完整班表，格式和 run() 一样
    res = copy.deepcopy(base)
    log_ = {'shift': [], 'moved': [], 'gaps': []}
    for a0, pk in zip(order, best['pick']):
        a = next(x for x in res['a'] if x['id'] == a0['id'])
        p0, w0 = a['p'], a['w']
        if pk is None:
            a['res'], a['p'], a['w'], a['why'] = '缺口', '', '', t
            log_['gaps'].append(a['id'])
            continue
        pid, wid, k = pk
        if k:
            res['s'][a['date']][pid] = k
        a['p'], a['w'], a['res'] = pid, wid, '已分配'
        if a.get('added'):
            log_['moved'].append([a['id'], '新增', pid + '/' + wid])
        elif pid != p0 or wid != w0:
            log_['moved'].append([a['id'], p0 + '/' + w0, pid + '/' + wid])
    for dd in res['s']:
        for e in res['s'][dd]:
            if res['s'][dd][e] == '全班':
                res['lunch'][dd + e] = lunch_of(res, dd, e)
            if res['s'][dd][e] != base['s'][dd][e] and base['s'][dd][e] != '请假' and res['s'][dd][e] != '请假':
                log_['shift'].append([dd, e, base['s'][dd][e], res['s'][dd][e]])
    moved = len([m for m in log_['moved'] if m[1] != '新增'])
    plan = {'next': res, 'log': log_, 'cost': len(log_['shift']) * COST['shift'] + moved * COST['move'] + len(log_['gaps']) * COST['rebook'], 'staff': bool(log_['shift'])}
    return plan, stats


def refill_candidates(S, cur, freed):
    """空出一个时段后，谁能补进来：候补这个时间的顾客（原时段现在能排回），和原时间就在这里、之前排不上的缺口顾客。
    只列出来；真正排进去仍走候补（back）/ 缺口处理（keep 等），由店长确认、客服再跟顾客确认。"""
    d, out = freed['date'], []
    s0, e0 = span({'occ': freed['occ']})
    for a, f in waitlist(S, cur):
        s, e = span(a)
        if a['date'] == d and f and s < e0 and s0 < e:
            out.append({'id': a['id'], 'kind': '候补', 'c': a.get('c', ''), 'occ': a['occ'], 'proj': a['proj'], 'p': f['p'], 'w': f['w'], 'change': f['change']})
    for a in cur['a']:
        if a['res'] != '缺口' or a['date'] != d:
            continue
        s, e = span(a)
        if not (s < e0 and s0 < e):
            continue
        f = fit(S, cur, a, d, s, e, True, [])
        if f:
            out.append({'id': a['id'], 'kind': '缺口', 'c': a.get('c', ''), 'occ': a['occ'], 'proj': a['proj'], 'p': f['p'], 'w': f['w'], 'change': f['change']})
    return out


def event_plans(S, cur0, ev):
    base, affected = copy.deepcopy(cur0), []
    d = ev.get('date') or next((a['date'] for a in cur0['a'] if a['id'] == ev.get('id')), None)
    t = ev['type']
    if t == 'cancel':
        # 顾客自己取消已经排好的预约：只有一个做法——释放这个时段（班次不动，不打扰员工），再看谁能补进来
        a = next((x for x in base['a'] if x['id'] == ev['id']), None)
        if not a or a['res'] != '已分配' or not a.get('p'):
            die('预约 %s 不存在或还没排上：只有已经排好的预约才能取消（还没排上的缺口用 resolve ... skip）' % ev['id'])
        freed = {'date': a['date'], 'occ': a['occ'], 'p': a['p'], 'w': a['w'], 'id': a['id']}
        a['res'], a['p'], a['w'], a['note'], a['byCustomer'] = '已取消', '', '', '顾客取消', True
        if base['s'][a['date']].get(freed['p']) == '全班':
            base['lunch'][a['date'] + freed['p']] = lunch_of(base, a['date'], freed['p'])
        plan = {'next': base, 'log': {'shift': [], 'moved': [], 'gaps': [], 'cancel': [freed]}, 'cost': 0, 'money': 0, 'weight': 0, 'staff': False, 'key': 'A'}
        rules, _ = check(S, base)
        plan['ruleBad'] = [r['rule'] for r in rules if not r['ok'] and not r['rule'].startswith('先约先得')]
        if not plan['ruleBad']:
            plan['rec'] = True
        return {'affected': [a['id']], 'plans': [plan], 'date': a['date'], 'verify': None, 'freed': freed, 'refill': refill_candidates(S, base, freed)}
    if t == 'leave':
        part = ev.get('part') or '全天'
        win = [S['open'], 810] if part == '上午' else [810, close_of(S, d)] if part == '下午' else [0, 1440]
        base['uw'].setdefault(d + ev['e'], []).append([win[0], win[1], '请假'])
        if part == '全天':
            base['s'][d][ev['e']] = '请假'
        for a in base['a']:
            if a['date'] == d and a['p'] == ev['e'] and a['res'] != '缺口':
                s, e = span(a)
                if s < win[1] and win[0] < e:
                    affected.append(a['id'])
    elif t == 'room':
        base['rw'].setdefault(d + ev['w'], []).append([0, 1440, '不可用'])
        affected += [a['id'] for a in base['a'] if a['date'] == d and a['w'] == ev['w'] and a['res'] != '缺口']
    elif t == 'add':
        p = S['proj'].get(ev['proj'])
        if not p:
            die('不认识项目“%s”。可选：%s' % (ev['proj'], '、'.join(S['proj'])))
        occ, s = p['dur'] + p['prep'], tm(ev['t'])
        i = 'N%02d' % (len([x for x in base['a'] if x['id'].startswith('N')]) + 1)
        base['a'].append({'id': i, 'date': d, 'wd': wd_of(d), 't': ev['t'], 'proj': ev['proj'], 'role': p['role'], 'room': p['room'], 'occMin': occ, 'occ': '%s–%s' % (ev['t'], hm(s + occ)), 'c': '新顾客', 'reg': '9999', 'p': '', 'w': '', 'res': '缺口', 'why': '', 'added': True})
        affected.append(i)
    elif t in ('late', 'overrun'):
        a = next((x for x in base['a'] if x['id'] == ev['id']), None)
        if not a or a['res'] in ('缺口', '候补', '已取消', '已顺延'):
            die('预约 %s 不存在或还没排上' % ev['id'])
        s, e = span(a)
        m = int(ev['min'])
        ns, ne = (s + m if t == 'late' else s), e + m
        a['t'], a['occ'], a['note'] = hm(ns), '%s–%s' % (hm(ns), hm(ne)), ('迟到 %d 分钟' if t == 'late' else '超时 %d 分钟') % m
        for x in base['a']:
            if x['date'] == a['date'] and x['id'] != a['id'] and x['res'] != '缺口' and (x['p'] == a['p'] or x['w'] == a['w']):
                xs, xe = span(x)
                if xs < ne and ns < xe and xs >= s:
                    affected.append(x['id'])
        R = shift_range(S, a['date'], base['s'][a['date']][a['p']])
        if R and ne > R[1]:
            affected.insert(0, a['id'])
    seen, order = set(), []
    for i in affected:
        if i not in seen:
            seen.add(i)
            order.append(next(a for a in base['a'] if a['id'] == i))
    order.sort(key=lambda x: x['reg'] or '')

    def run(allow):
        nx = copy.deepcopy(base)
        log = {'shift': [], 'moved': [], 'gaps': []}
        for a0 in order:
            a = next(x for x in nx['a'] if x['id'] == a0['id'])
            a['res'], a['p0'], a['w0'], a['p'], a['w'] = '缺口', a['p'], a['w'], '', ''
        for a0 in order:
            a = next(x for x in nx['a'] if x['id'] == a0['id'])
            s, e = span(a)
            f = fit(S, nx, a, a['date'], s, e, allow, [])
            if f:
                if f['change']:
                    nx['s'][a['date']][f['p']] = f['k']
                a['p'], a['w'], a['res'] = f['p'], f['w'], '已分配'
                if not a.get('added') and (a['p'] != a['p0'] or a['w'] != a['w0']):
                    log['moved'].append([a['id'], a['p0'] + '/' + a['w0'], f['p'] + '/' + f['w']])
                if a.get('added'):
                    log['moved'].append([a['id'], '新增', f['p'] + '/' + f['w']])
            else:
                a['why'] = t
                log['gaps'].append(a['id'])
            del a['p0'], a['w0']
        for dd in nx['s']:
            for e in nx['s'][dd]:
                if nx['s'][dd][e] == '全班':
                    nx['lunch'][dd + e] = lunch_of(nx, dd, e)
        for dd in nx['s']:
            for e in nx['s'][dd]:
                if nx['s'][dd][e] != base['s'][dd][e] and base['s'][dd][e] != '请假' and nx['s'][dd][e] != '请假':
                    log['shift'].append([dd, e, base['s'][dd][e], nx['s'][dd][e]])
        moved = len([m for m in log['moved'] if m[1] != '新增'])
        return {'next': nx, 'log': log, 'cost': len(log['shift']) * COST['shift'] + moved * COST['move'] + len(log['gaps']) * COST['rebook'], 'staff': bool(log['shift'])}
    A, B = run(True), run(False)
    plans = [A]
    if A['log']['shift']:
        plans.append(B)
    if order and len(A['log']['gaps']) < len(order):
        C = copy.deepcopy(base)
        for a0 in order:
            a = next(x for x in C['a'] if x['id'] == a0['id'])
            a['res'], a['p'], a['w'], a['why'] = '缺口', '', '', t
        if not any(len(p['log']['gaps']) == len(order) for p in plans):
            plans.append({'next': C, 'log': {'shift': [], 'moved': [], 'gaps': [x['id'] for x in order]}, 'cost': len(order) * COST['rebook'], 'staff': False})
    # 检验：穷举所有可行安排，看推荐方案是不是成本最低；找到更便宜的就补成一个新方案
    # 检验：按金额、按权重各穷举一遍所有可行安排；哪一套找到了比现有方案更低的，就补成一个新方案
    verify = None
    for p in plans:
        p['money'], p['weight'] = plan_money(p['log']), plan_weight(p['log'])
    if order:
        um = unit_money()
        bm, sm = _exact_with(S, base, order, t, {'shift': um['shift'], 'move': um['move'], 'rebook': um['rebook']})
        bw, sw = _exact_with(S, base, order, t, {k: COST_WEIGHT[k] for k in ('shift', 'move', 'rebook')})
        added = []
        for b, metric in ((bm, 'money'), (bw, 'weight')):
            if not b:
                continue
            b['money'], b['weight'] = plan_money(b['log']), plan_weight(b['log'])
            if b[metric] < min(p[metric] for p in plans) - 1e-9 and not any(p['log'] == b['log'] for p in plans):
                plans.append(b)
                added.append(metric)
        verify = {'leaves': sm['leaves'] + sw['leaves'], 'nodes': sm['nodes'] + sw['nodes'], 'capped': sm['capped'] or sw['capped'],
                  'moneyBest': bm['money'] if bm else None, 'weightBest': bw['weight'] if bw else None,
                  'best': bm['money'] if bm else None, 'added': bool(added), 'addedBy': added, 'n': len(order)}
    for p in plans:
        p['cost'] = p['money']      # 推荐按金额
    for i, p in enumerate(plans):
        p['key'] = chr(65 + i)
        rules, _ = check(S, p['next'])
        p['ruleBad'] = [r['rule'] for r in rules if not r['ok'] and not r['rule'].startswith('先约先得')]
    # 违反硬规则的方案排到后面，不当推荐
    plans.sort(key=lambda p: (bool(p['ruleBad']), p['money'], p['weight']))
    if not plans[0]['ruleBad']:
        plans[0]['rec'] = True
    if verify:
        verify['recKey'] = plans[0]['key']
        verify['exact'] = bool(verify['added'])
        ok = [p for p in plans if not p['ruleBad']]
        verify['weightLowKey'] = min(ok, key=lambda p: (p['weight'], p['money']))['key'] if ok else None
    return {'affected': [x['id'] for x in order], 'plans': plans, 'date': d, 'verify': verify}


# ---------------------------------------------------------------- 规则检查
def check(S, cur):
    appts = [{'id': x['id'], 'date': x['date'], 's': span(x)[0], 'e': span(x)[1], 'role': x['role'], 'room': x['room'], 'reg': x['reg'] or '', 'k': (1 if x.get('carry') else 0, x['reg'] or '')} for x in cur['a']]
    asg = {x['id']: {'p': x['p'], 'w': x['w']} for x in cur['a'] if x['res'] not in ('缺口', '已取消', '候补', '已顺延') and x.get('p')}
    gaps = [x['id'] for x in cur['a'] if x['res'] == '缺口']
    names = ['H1 资质：岗位对、持证', 'H2 员工不撞单', 'H3 工位不撞单', 'H4 工位类型对、不在维护期', 'H5 预约在员工班次内', 'H6 全班有 60 分钟午休', 'H6 周工时 ≤ %g 小时' % WEEK_CAP, 'H7 关门前做完', '先约先得（没有晚约的单挤掉早约的单）']
    out = {n: [] for n in names}
    P_ = {e['id']: e for e in S['staff']}
    W_ = {w['id']: w for w in S['rooms']}
    bp, br = {}, {}
    for a in appts:
        g = asg.get(a['id'])
        if not g:
            continue
        d, s, e, P, W = a['date'], a['s'], a['e'], P_.get(g['p']), W_.get(g['w'])
        if not P or P['role'] != a['role'] or not P['cert']:
            out[names[0]].append('%s 需%s，派了 %s' % (a['id'], a['role'], g['p']))
        if not W or W['type'] != a['room'] or not room_ok(W, d):
            out[names[3]].append('%s 用了 %s' % (a['id'], g['w']))
        rg = shift_range(S, d, cur['s'][d][g['p']])
        if not rg or s < rg[0] or e > rg[1]:
            out[names[4]].append('%s %s–%s，%s 当天：%s' % (a['id'], hm(s), hm(e), g['p'], cur['s'][d][g['p']]))
        if e > close_of(S, d):
            out[names[7]].append('%s 做到 %s' % (a['id'], hm(e)))
        bp.setdefault(d + g['p'], []).append([s, e, a['id']])
        br.setdefault(d + g['w'], []).append([s, e, a['id']])
    for k, B in ((names[1], bp), (names[2], br)):
        for L in B.values():
            L.sort(key=lambda x: x[0])
            for i in range(1, len(L)):
                if L[i][0] < L[i - 1][1]:
                    out[k].append('%s 与 %s 重叠' % (L[i - 1][2], L[i][2]))
    hours = {}
    for e in S['staff']:
        hours[e['id']] = hours_cur(S, cur, e['id'])
        if hours[e['id']] > WEEK_CAP:
            out[names[6]].append('%s %s 小时' % (e['id'], fmt_h(hours[e['id']])))
        for d in S['days']:
            if cur['s'][d][e['id']] == '全班' and e['role'] in SVC and lunch_slot(bp.get(d + e['id'], [])) is None:
                out[names[5]].append('%s %s' % (d, e['id']))
    for i in gaps:
        a = next(x for x in appts if x['id'] == i)
        d, s, e = a['date'], a['s'], a['e']
        if e > close_of(S, d):
            continue
        early = [x for x in appts if x['id'] in asg and x['date'] == d and x['k'] <= a['k']]

        def free(key, v):
            return not any(asg[x['id']][key] == v and x['s'] < e and s < x['e'] for x in early)
        ppl = [P for P in S['staff'] if P['role'] == a['role'] and P['cert'] and widx(d) in P['avail'] and cur['s'][d][P['id']] != '请假' and free('p', P['id'])]
        rms = [w for w in S['rooms'] if w['type'] == a['room'] and room_ok(w, d) and free('w', w['id'])]
        later = [x for x in appts if x['id'] in asg and x['date'] == d and x['k'] > a['k'] and x['s'] < e and s < x['e']]
        if ppl and rms and later:
            out[names[8]].append('%s 可能被晚约的 %s 挤掉' % (i, '、'.join(x['id'] for x in later)))
    return [{'rule': n, 'ok': not out[n], 'items': out[n]} for n in names], hours


# ---------------------------------------------------------------- 状态保存（每家门店一个文件夹）
def sdir(sid):
    p = os.path.join(OUT, sid)
    os.makedirs(p, exist_ok=True)
    return p


def stores():
    return sorted(x for x in os.listdir(DATA) if os.path.isdir(os.path.join(DATA, x))) if os.path.isdir(DATA) else []


def load_state(sid, need=True):
    p = os.path.join(sdir(sid), 'state.json')
    if not os.path.exists(p):
        if need:
            die('门店 %s 还没有排班。先运行：python3 paiban.py schedule %s' % (sid, sid))
        return None
    with open(p, encoding='utf-8') as f:
        return json.load(f)


def save_state(sid, st, S):
    with open(os.path.join(sdir(sid), 'state.json'), 'w', encoding='utf-8') as f:
        json.dump(st, f, ensure_ascii=False)
    export(sid, S, st['cur'], '当前草稿' if (not st['published'] or st['dirty']) else '当前版本_V%d' % st['pubVer'], st)
    try:                      # 本体里的每个对象各落一张表（结果/<门店-周>/本体表/）
        import ontology_tables
        ontology_tables.export(sid)
    except Exception as e:     # 导出失败不影响排班本身
        sys.stderr.write('本体表导出失败：%s\n' % e)


def now():
    return datetime.datetime.now().strftime('%Y-%m-%d %H:%M')


def log(sid, st, point, text):
    p = os.path.join(sdir(sid), '决策记录.csv')
    new = not os.path.exists(p)
    with open(p, 'a', encoding='utf-8-sig', newline='') as f:
        w = csv.writer(f)
        if new:
            w.writerow(['时间', '环节', '内容', '班表版本'])
        w.writerow([now(), point, text, 'V%d%s' % (st['ver'], '（已发布）' if st['published'] and not st['dirty'] else '（草稿）')])


def touch(st, note):
    st['NOTES'].append(note)
    if st['published'] and not st['dirty']:
        st['dirty'] = True
        st['ver'] = st['pubVer'] + 1


def export(sid, S, cur, tag, st):
    d = sdir(sid)
    with open(os.path.join(d, tag + '_周排班.csv'), 'w', encoding='utf-8-sig', newline='') as f:
        w = csv.writer(f)
        w.writerow(['员工', '岗位'] + ['%s %s' % (wd_of(x), x) for x in S['days']] + ['周工时'])
        for e in S['staff']:
            row = []
            for x in S['days']:
                k = cur['s'][x][e['id']]
                L = cur['lunch'].get(x + e['id']) if k == '全班' and e['role'] in SVC else None
                lp = leave_part(cur, x, e['id'])
                row.append(k + ('（午休 %s）' % hm(L) if L is not None and not lp else '') + ('（%s）' % lp if lp else ''))
            w.writerow([e['id'], e['role']] + row + [fmt_h(hours_cur(S, cur, e['id']))])
    with open(os.path.join(d, tag + '_预约分配.csv'), 'w', encoding='utf-8-sig', newline='') as f:
        w = csv.writer(f)
        w.writerow(['预约编号', '日期', '星期', '占用时间', '项目', '员工', '工位', '状态', '顾客编号', '登记时间', '备注', '来源'])
        for a in sorted(cur['a'], key=lambda x: (x['date'], x['t'], x['id'])):
            w.writerow([a['id'], a['date'], a['wd'], a['occ'], a['proj'], a['p'] or '—', a['w'] or '—', a['res'], a['c'], a['reg'], a.get('note', ''), carry_label(a)])
    if tag == '当前草稿':
        for old in os.listdir(d):
            if old.startswith('当前版本_V'):
                os.remove(os.path.join(d, old))
    else:
        for old in ('当前草稿_周排班.csv', '当前草稿_预约分配.csv'):
            if os.path.exists(os.path.join(d, old)):
                os.remove(os.path.join(d, old))


# ---------------------------------------------------------------- 输出文字
def fmt_h(h):
    return ('%g' % h)


def slot_txt(when):
    d, r = when.split('|')
    return '%s %s %s' % (wd_of(d), d[5:], r)


def shift_txt(n):
    if not n:
        return ''
    return '（比原时间晚 %d 分钟）' % n if n > 0 else '（比原时间早 %d 分钟）' % (-n)


def why_txt(w):
    m = {'公众假期闭店': '这天是公众假期，门店闭店', '超过关门时间': '做完会超过关门时间', '同类工位已被占满': '同类工位都被占了', '没有合格且有空的人员': '没有合格又有空的人', 'leave': '员工请假', 'add': '临时新增，排不进', 'late': '顾客迟到后排不下', 'overrun': '前一单超时后排不下', 'room': '工位临时不可用'}
    return m.get(w, w or '—')


def status_line(st):
    if not st['published']:
        return 'V1 草稿 · 未发布'
    if st['dirty']:
        return 'V%d 草稿 · 已发布 V%d（有改动未发布）' % (st['ver'], st['pubVer'])
    return '已发布 V%d · 没有未发布的改动' % st['pubVer']


def kpi(cur):
    a = cur['a']
    n_cancel = sum(x['res'] == '已取消' for x in a)
    n_wait = sum(x['res'] == '候补' for x in a)
    n_next = sum(x['res'] == '已顺延' for x in a)
    return '预约 %d 张：已分配 %d，待顾客确认 %d，缺口 %d%s%s' % (len(a), sum(x['res'] == '已分配' for x in a), sum(x['res'] == '待顾客确认' for x in a), sum(x['res'] == '缺口' for x in a), '，候补 %d' % n_wait if n_wait else '', ('，已顺延下周 %d' % n_next if n_next else '') + ('，已取消 %d' % n_cancel if n_cancel else ''))


def print_check(S, cur):
    rules, hours = check(S, cur)
    bad = [r for r in rules if not r['ok']]
    print('【程序检查】%s' % ('9 项全部通过' if not bad else '%d 项不通过' % len(bad)))
    for r in rules:
        print('  %s %s%s' % ('✓' if r['ok'] else '✗', r['rule'], '' if r['ok'] else '：' + '；'.join(r['items'][:5])))
    print('【周工时】' + '，'.join('%s %s h' % (k, fmt_h(v)) for k, v in hours.items()))
    return not bad


def die(msg):
    print('错误：' + msg)
    sys.exit(1)


# ---------------------------------------------------------------- 命令
def cmd_schedule(sid, args):
    S = load_store(sid)
    st = load_state(sid, need=False)
    if st and st['published'] and '--reset' not in args:
        die('%s 至 %s 这一周已经发布过 V%d。重新排班会清空这一周的草稿和版本（决策记录保留）。如果店长确认要重来，加上 --reset 再运行。' % (S['days'][0][5:], S['days'][-1][5:], st['pubVer']))
    if st:
        _need_human('重排这一周（会覆盖现有草稿）')
    R = schedule(S)
    cur = from_schedule(S, R)
    st = {'store': sid, 'ver': 1, 'pubVer': 0, 'published': False, 'dirty': False, 'cur': cur, 'BASE': copy.deepcopy(cur), 'VERS': {}, 'NOTES': [], 'rebook': [], 'pending': None, 'checks': []}
    save_state(sid, st, S)
    log(sid, st, '排班', '按先约先得排出 V1 草稿：' + kpi(cur))
    print('门店 %s 已排出 V1 草稿（模拟数据）。%s' % (sid, kpi(cur)))
    gaps = [a for a in cur['a'] if a['res'] == '缺口']
    if gaps:
        print('【缺口】')
        for a in sorted(gaps, key=lambda x: (x['reg'], x['id'])):
            print('  %s %s %s %s：%s' % (a['id'], a['wd'], a['occ'], a['proj'], why_txt(a['why'])))
    for line in holiday_lines(S, cur):
        print('【公众假期】' + line)
    print_check(S, cur)
    print('文件：结果/%s/当前草稿_周排班.csv、当前草稿_预约分配.csv' % sid)
    print('下一步：用 gaps 查看缺口处理方案；店长核对后用 publish %s --confirm 发布。' % sid)


def cmd_status(sid, args):
    S = load_store(sid)
    st = load_state(sid)
    cur = st['cur']
    print('门店 %s · %s' % (sid, status_line(st)))
    print(kpi(cur))
    g = [a['id'] for a in cur['a'] if a['res'] == '缺口' and not a.get('handled')]
    print('待处理缺口：%s' % ('、'.join(g) or '无'))
    print('待发改约通知：%s' % ('、'.join(r['id'] for r in st['rebook']) or '无'))
    if st['pending']:
        print('有一个临时变动的方案待店长选择：%s（用 apply 选择）' % st['pending']['label'])
    print('已发布版本：%s' % ('、'.join('V' + k for k in sorted(st['VERS'], key=int)) or '无'))


def cmd_check(sid, args):
    S = load_store(sid)
    st = load_state(sid)
    print('门店 %s · %s' % (sid, status_line(st)))
    print_check(S, st['cur'])


def cmd_show(sid, args):
    S = load_store(sid)
    st = load_state(sid)
    cur = st['cur']
    day = arg_val(args, '--day')
    who = arg_val(args, '--staff')
    print('门店 %s · %s' % (sid, status_line(st)))
    days = [x for x in S['days'] if not day or x == day or x.endswith(day)]
    if who:
        print('%s %s 至 %s 共 %s 小时：' % (who, S['days'][0][5:], S['days'][-1][5:], fmt_h(hours_cur(S, cur, who))))
        for x in days:
            L = sorted([a for a in cur['a'] if a['date'] == x and a['p'] == who and a['res'] != '缺口'], key=lambda a: a['t'])
            print('  %s %s：%s%s' % (wd_of(x), x[5:], cur['s'][x][who], ' — ' + '，'.join('%s %s(%s)' % (a['occ'], a['proj'], a['id']) for a in L) if L else ''))
        return
    for x in days:
        print('%s %s：' % (wd_of(x), x))
        print('  班次：' + '，'.join('%s %s' % (e['id'], cur['s'][x][e['id']]) for e in S['staff']))
        for a in sorted([a for a in cur['a'] if a['date'] == x], key=lambda a: a['t']):
            print('  %s %s %s → %s / %s · %s%s' % (a['id'], a['occ'], a['proj'], a['p'] or '—', a['w'] or '—', a['res'], ('（' + a['note'] + '）') if a.get('note') else ''))


def cmd_gaps(sid, args):
    S = load_store(sid)
    st = load_state(sid)
    lst, AN = analyse_all(S, st['cur'])
    wl = waitlist(S, st['cur'], pending_alts(st['cur']))
    if not lst:
        print('没有待处理的缺口。')
        print_waitlist(sid, wl)
        return
    print('待处理缺口 %d 单（按登记先后；前一单推荐的时段会预留，后面的单不会重复推荐）。成本：改班 %s、换人 %s、改约 %s（%s）。' % (len(lst), COST['shift'], COST['move'], COST['rebook'], '按估算金额，新元' if COST_BASIS == '金额' else '门店设置的权重'))
    for a in lst:
        r = AN[a['id']]
        print('\n■ %s  %s %s  %s  顾客 %s  登记 %s' % (a['id'], a['wd'], a['occ'], a['proj'], a['c'], a['reg']))
        if a.get('carry'):
            print('  【%s】' % carry_label(a))
        print('  排不上的原因：' + why_txt(a['why']))
        for row in r['rows']:
            okt = '可行' if row['ok'] is True else ('不可行' if row['ok'] is False else '需问企业')
            print('  - %s：%s；成本 %s%s%s。依据：%s' % (row['kind'], okt, row['cost'] if row['cost'] is not None else '—', '（%s）' % row['calc'] if row['calc'] else '', '  ← 推荐' if row.get('rec') else '', row['why']))
        rec = next((x for x in r['rows'] if x.get('rec')), None)
        print('  可选操作（店长确认后用 resolve %s %s <选项>）：' % (sid, a['id']))
        if rec and rec.get('fit'):
            f = rec['fit']
            print('    keep  时间不变，改由 %s 在 %s 做%s｜%s  ← 推荐' % (f['p'], f['w'], '（需 %s 同意改班：%s→%s）' % (f['p'], f.get('from'), f['k']) if f['change'] else '', est_txt(dict({'move': 1}, **_shift_ev(f)))))
        if r['slots']:
            # 改约不是店长替顾客挑时间：一条做法 = 交给客服，把能找到的 2–3 个时段一起给顾客选；先为最合适的那个留位
            k0 = next((i for i, s in enumerate(r['slots']) if s.get('rec')), 0)
            order = [r['slots'][k0]] + [s for i, s in enumerate(r['slots']) if i != k0][:2]
            print('    r%d    交给客服问顾客改约：%s；顾客%s，客服记下就排进草稿｜%s%s' % (
                k0 + 1, ('给顾客 %d 个时段任选（%s）' % (len(order), '；'.join('%d. %s' % (j + 1, slot_txt(s['when'])) for j, s in enumerate(order)))) if len(order) > 1
                else '问顾客能不能改到 %s' % slot_txt(order[0]['when']), '选哪个' if len(order) > 1 else '同不同意',
                est_txt(dict({'rebook': 1}, **_shift_ev(order[0])), '按第 1 个时段算'),
                '  ← 推荐' if any(s.get('rec') for s in r['slots']) and not (rec and rec.get('fit')) else ''))
        lt = next((x for x in r['rows'] if x['kind'] == '按顾客偏好约到以后'), None)
        if lt and lt['ok']:
            L = lt['later']
            print('    later 约到 %s%s（顾客说%s方便）｜%s%s' % (slot_txt(L['when']), '，由 %s / %s 接待' % (L['p'], L['w']) if L.get('checked') else '，那周导入时只用那周顾客没约走的空位（先保那周已约好的顾客）', pref_of(a)['text'], est_txt({'carry': 1}), '  ← 推荐' if lt.get('rec') else ''))
        if a.get('pref'):
            print('  顾客说方便的时间：%s' % (a['pref'] if isinstance(a['pref'], str) else a['pref'].get('text')))
        nx = next((x for x in r['rows'] if x['kind'] == '顺延到下周'), None)
        if nx and nx['ok']:
            print('    next  顺延到下周%s %s 同一时间 %s，客服先问顾客；不挤占下周已约好的顾客｜%s%s' % (wd_of(nx['next']), nx['next'][5:], a['occ'], est_txt({'carry': 1}), '  ← 推荐' if nx.get('rec') else ''))
        ak = next((x for x in r['rows'] if x['kind'] == '问顾客哪些时间方便'), None)
        if ak:
            print('    ask   交给客服问顾客哪些时间方便；顾客说了，客服记下，程序查过能约就直接排｜%s%s' % (est_txt({'rebook': 1}, '结果未定，按改约估'), '  ← 推荐' if ak.get('rec') else ''))
        print('    skip  这单不接（客服已联系顾客，顾客要取消）｜%s' % est_txt({'cancel': 1}))
        if a.get('declined'):
            print('  顾客拒绝过的时段（不再推荐）：' + '、'.join(x.replace('|', ' ') for x in a['declined']))
    print_waitlist(sid, wl)


def print_waitlist(sid, wl):
    if not wl:
        return
    print('\n候补 %d 单（顾客不接受建议的时段，愿意等原时段空出来；不算缺口，不挡发布）：' % len(wl))
    for a, f in wl:
        print('\n■ %s  候补原时段 %s %s %s  顾客 %s  登记 %s' % (a['id'], a['wd'], a['occ'], a['proj'], a['c'], a['reg']))
        if a.get('closedDay'):
            print('  原来那天是公众假期，门店闭店，候补等不到。')
            print('    next  顺延到下周%s %s 同一时间 %s，客服再问顾客一次  ← 推荐' % (wd_of(next_week_day(a['date'])), next_week_day(a['date'])[5:], a['occ']))
            print('    skip  这单不接（客服已联系顾客，顾客要取消）')
            continue
        if f:
            print('  原时段现在空出来了，可以排回：%s / %s%s' % (f['p'], f['w'], '（需 %s 同意改班：%s→%s）' % (f['p'], f.get('from'), f['k']) if f['change'] else ''))
            print('    back  排回原时段 %s，由 %s / %s 接待，客服再跟顾客确认一次  ← 推荐' % (a['occ'], f['p'], f['w']))
        else:
            print('  原时段还是满的，继续候补。')
        print('    skip  这单不接（顾客不再候补）')


def cmd_resolve(sid, args):
    if len(args) < 2:
        die('用法：resolve S01 A0028 keep|r1|r2|r3|skip')
    _need_human('处理排班缺口')
    S = load_store(sid)
    st = load_state(sid)
    i, opt = args[0], args[1]
    lst, AN = analyse_all(S, st['cur'])
    b0 = next((x for x in st['cur']['a'] if x['id'] == i), None)
    if b0 and b0['res'] == '候补':
        return resolve_waitlist(sid, S, st, b0, opt)
    if i not in AN:
        die('%s 不是待处理的缺口。待处理：%s' % (i, '、'.join(a['id'] for a in lst) or '无'))
    cur, an = st['cur'], AN[i]
    b = next(x for x in cur['a'] if x['id'] == i)
    if opt == 'skip':
        b.update({'res': '已取消', 'p': '', 'w': '', 'handled': True})
        msg = '%s 这单不接：客服已联系顾客 %s，顾客要取消' % (i, b['c'])
    elif opt == 'later':
        lt = next((x for x in an['rows'] if x['kind'] == '按顾客偏好约到以后'), None)
        if not lt or not lt['ok']:
            die('%s 没有按偏好能约上的时间' % i)
        L = lt['later']
        # 顾客已经跟客服说过这个时间方便：不用再等顾客同意，直接排；客服再告诉顾客一声（不挡发布）
        done = place_pref(sid, S, st, b, dict(L))
        st['rebook'].append({'id': i, 'c': b['c'], 'from': '%s|%s' % (b['date'], b['t']), 'to': L['when'], 'opts': [L['when']], 'proj': b['proj'], 'kind': 'inform',
                             'why': '您说%s方便' % pref_of(b)['text'], 'tentative': not L.get('checked'), 'created': now(), 'ver': st['ver'],
                             'redo': (b.get('rejected') or {}).get('what', '')})
        msg = '%s 按顾客说的“%s”，%s；客服告诉顾客一声' % (i, pref_of(b)['text'], done)
    elif opt == 'next':
        nx = next((x for x in an['rows'] if x['kind'] == '顺延到下周'), None)
        if not nx or not nx['ok']:
            die('%s 不能再顺延：%s' % (i, nx['why'] if nx else ''))
        when = '%s|%s' % (nx['next'], b['occ'])
        chk = next_week_slot(sid, S, b, nx['next'])
        b.update({'res': '已顺延', 'p': '', 'w': '', 'handled': True, 'nextTo': (chk or {}).get('d', nx['next'])})
        if chk:
            when = '%s|%s–%s' % (chk['d'], hm(chk['s']), hm(chk['e']))
            b['later'] = {'d': chk['d'], 's': chk['s'], 'e': chk['e'], 'ds': chk['ds'], 'checked': True, 'when': when}
        else:
            b.pop('later', None)
        st['rebook'].append({'id': i, 'c': b['c'], 'from': '%s|%s' % (b['date'], b['t']), 'to': when, 'opts': [when], 'proj': b['proj'], 'kind': 'next',
                             'checked': bool(chk), 'nextImported': os.path.isdir(os.path.join(DATA, week_ds(sid, nx['next']))), 'created': now(), 'ver': st['ver'],
                             'redo': (b.get('rejected') or {}).get('what', '')})
        msg = ('%s 本周排不上，下周班表已经排好，核实过 %s 有空位，待客服问顾客' % (i, slot_txt(when))) if chk else \
              ('%s 本周排不上，建议顺延到下周（下周班表还没排，客服先问顾客同不同意，排好后再告诉顾客具体时间，尽量还是 %s）' % (i, slot_txt(when)))
    elif opt == 'ask':
        b.update({'res': '待顾客确认', 'p': '', 'w': '', 'ask': True})
        when = '%s|%s' % (b['date'], b['occ'])
        st['rebook'].append({'id': i, 'c': b['c'], 'from': '%s|%s' % (b['date'], b['t']), 'to': when, 'opts': [when], 'proj': b['proj'], 'kind': 'ask',
                             'redo': (b.get('rejected') or {}).get('what', ''), 'created': now(), 'ver': st['ver']})
        msg = '%s 交给客服问顾客哪些时间方便；顾客说了，客服记下，程序查过能约就直接排' % i
    elif opt == 'keep':
        rec = next((x for x in an['rows'] if x.get('rec')), None)
        if not rec or not rec.get('fit'):
            die('%s 没有“时间不变换人”的可行做法，请选 r1/r2/r3 或 skip' % i)
        f = rec['fit']
        if f['change']:
            cur['s'][b['date']][f['p']] = f['k']
        b.update({'p': f['p'], 'w': f['w'], 'res': '已分配'})
        if cur['s'][b['date']][f['p']] == '全班':
            cur['lunch'][b['date'] + f['p']] = lunch_of(cur, b['date'], f['p'])
        msg = '%s 时间不变，改由 %s / %s 接待%s' % (i, f['p'], f['w'], '（叫回 %s，改班 %s→%s）' % (f['p'], f.get('from'), f['k']) if f['change'] else '')
    elif opt.startswith('r') and opt[1:].isdigit():
        k = int(opt[1:]) - 1
        if k < 0 or k >= len(an['slots']):
            die('%s 只有 %d 个可改约时段' % (i, len(an['slots'])))
        o = an['slots'][k]
        prev = {x: b[x] for x in ('date', 'wd', 't', 'occ', 'p', 'w', 'res', 'why')}
        b.update({'date': o['d'], 'wd': wd_of(o['d']), 't': hm(o['s']), 'occ': '%s–%s' % (hm(o['s']), hm(o['e'])), 'p': o['p'], 'w': o['w'], 'res': '待顾客确认', 'prev': prev})
        if cur['s'][o['d']][o['p']] == '全班':
            cur['lunch'][o['d'] + o['p']] = lunch_of(cur, o['d'], o['p'])
        alts = [x for j, x in enumerate(an['slots']) if j != k][:2]
        b['alts'] = [{'d': x['d'], 's': x['s'], 'e': x['e'], 'p': x['p'], 'w': x['w'], 'when': x['when']} for x in alts]
        opts = [o['when']] + [x['when'] for x in alts]
        st['rebook'].append({'id': i, 'c': b['c'], 'from': '%s|%s' % (prev['date'], prev['t']), 'to': o['when'], 'opts': opts, 'proj': b['proj'], 'created': now(), 'ver': st['ver'],
                             'noWait': prev['date'] in S.get('closed', {}), 'redo': (b.get('rejected') or {}).get('what', '')})
        msg = '%s 交给客服问顾客改约，给顾客 %d 个时段任选：%s（先为第 1 个留位）；顾客选好，客服记下就排进草稿' % (i, len(opts), '；'.join(slot_txt(x) for x in opts))
    else:
        die('选项只能是 keep、r1、r2、r3、later、next、ask、skip')
    if b.get('rejected'):              # 店长驳回过：客服重新联系顾客时看得到驳回的理由
        for x in st['rebook']:
            if x['id'] == i and not x.get('rejected'):
                x['rejected'] = b['rejected']
    touch(st, 'C2 ' + i)
    save_state(sid, st, S)
    log(sid, st, '缺口处理', msg)
    print('已写入 V%d 草稿：%s。' % (st['ver'], msg))
    print('提醒：草稿要店长发布（publish %s --confirm）后才生效。' % sid)


def resolve_waitlist(sid, S, st, b, opt):
    cur = st['cur']
    if opt == 'skip':
        b.update({'res': '已取消', 'p': '', 'w': '', 'handled': True})
        msg = '%s 这单不接：顾客 %s 不再候补' % (b['id'], b['c'])
    elif opt == 'back':
        s0, e0 = span(b)
        f = fit(S, cur, b, b['date'], s0, e0, True, pending_alts(cur))
        if not f:
            die('%s 原时段还是满的，继续候补' % b['id'])
        if f['change']:
            cur['s'][b['date']][f['p']] = f['k']
        prev = {x: b[x] for x in ('date', 'wd', 't', 'occ', 'p', 'w', 'res', 'why')}
        b.update({'p': f['p'], 'w': f['w'], 'res': '待顾客确认', 'prev': prev})
        if cur['s'][b['date']][f['p']] == '全班':
            cur['lunch'][b['date'] + f['p']] = lunch_of(cur, b['date'], f['p'])
        when = '%s|%s' % (b['date'], b['occ'])
        st['rebook'].append({'id': b['id'], 'c': b['c'], 'from': '候补', 'to': when, 'opts': [when], 'proj': b['proj'], 'kind': 'back', 'created': now(), 'ver': st['ver']})
        msg = '%s 候补的原时段空出来了，排回 %s（%s / %s），待客服跟顾客确认' % (b['id'], slot_txt(when), f['p'], f['w'])
    elif opt == 'next':
        nd = next_week_day(b['date'])
        when = '%s|%s' % (nd, b['occ'])
        b.update({'res': '已顺延', 'p': '', 'w': '', 'handled': True, 'nextTo': nd})
        st['rebook'].append({'id': b['id'], 'c': b['c'], 'from': '%s|%s' % (b['date'], b['t']), 'to': when, 'opts': [when], 'proj': b['proj'], 'kind': 'next', 'created': now(), 'ver': st['ver']})
        msg = '%s 候补等不到（原来那天闭店），建议顺延到下周 %s，待客服联系顾客确认' % (b['id'], slot_txt(when))
    else:
        die('%s 在候补，只能选 back（排回原时段）、next（顺延下周）或 skip（不接）' % b['id'])
    touch(st, 'C2 ' + b['id'])
    save_state(sid, st, S)
    log(sid, st, '缺口处理', msg)
    print('已写入 V%d 草稿：%s。' % (st['ver'], msg))


def ev_label(ev):
    t = ev['type']
    if t == 'leave':
        return '%s %s %s请假' % (ev['e'], wd_of(ev['date']) + ' ' + ev['date'][5:], ev.get('part') or '全天')
    if t == 'add':
        return '%s %s 新增 %s' % (wd_of(ev['date']) + ' ' + ev['date'][5:], ev['t'], ev['proj'])
    if t == 'late':
        return '%s 顾客迟到 %s 分钟' % (ev['id'], ev['min'])
    if t == 'overrun':
        return '%s 超时 %s 分钟' % (ev['id'], ev['min'])
    if t == 'cancel':
        return '%s 顾客取消（%s）' % (ev['id'], ('%s %s %s' % (wd_of(ev['date']), ev['date'][5:], ev.get('occ', ''))) if ev.get('date') else '已排好的预约')
    return '%s %s 不可用' % (ev['w'], wd_of(ev['date']) + ' ' + ev['date'][5:])


def cmd_event(sid, args):
    S = load_store(sid)
    st = load_state(sid)
    if not st['published']:
        die('请先由店长发布 V1（publish %s --confirm），再录入临时变动。' % sid)
    if not args:
        die('用法见 python3 paiban.py --help')
    t = args[0]
    try:
        if t == 'leave':
            ev = {'type': t, 'e': args[1], 'date': norm_date(S, args[2]), 'part': args[3] if len(args) > 3 else '全天'}
            if ev['e'] not in [e['id'] for e in S['staff']]:
                die('没有员工 %s' % ev['e'])
        elif t == 'add':
            ev = {'type': t, 'date': norm_date(S, args[1]), 't': args[2], 'proj': args[3]}
        elif t in ('late', 'overrun'):
            ev = {'type': t, 'id': args[1], 'min': int(args[2])}
        elif t == 'room':
            ev = {'type': t, 'w': args[1], 'date': norm_date(S, args[2])}
        elif t == 'cancel':
            ev = {'type': t, 'id': args[1]}
            a = next((x for x in st['cur']['a'] if x['id'] == args[1]), None)
            if a:
                ev.update({'date': a['date'], 'occ': a['occ'], 'c': a.get('c', '')})
        else:
            die('变动类型只能是 leave / add / late / overrun / room / cancel')
    except IndexError:
        die('参数不够，用法见 python3 paiban.py --help')
    R = event_plans(S, st['cur'], ev)
    lab = ev_label(ev)
    print('临时变动：%s' % lab)
    print('受影响的预约：%s' % ('、'.join(R['affected']) or '无'))
    for p in R['plans']:
        parts = ['%s %s %s→%s' % (e, wd_of(d), a, b) for d, e, a, b in p['log']['shift']]
        parts += [('%s 新增给 %s' % (m[0], m[2])) if m[1] == '新增' else '%s %s→%s' % tuple(m) for m in p['log']['moved']]
        parts += ['%s 变成缺口（之后在缺口里处理，多半要改约）' % g for g in p['log']['gaps']]
        parts += ['%s 顾客取消，空出 %s %s %s（%s / %s），班次不动' % (x['id'], wd_of(x['date']), x['date'][5:], x['occ'], x['p'], x['w']) for x in p['log'].get('cancel', [])]
        evc = {'shift': sum(1 for x in p['log']['shift'] if x[2] != '休息'), 'recall': sum(1 for x in p['log']['shift'] if x[2] == '休息'),
               'move': len([m for m in p['log']['moved'] if m[1] != '新增']), 'rebook': len(p['log']['gaps'])}
        print('方案 %s%s：成本 %s 新元 · 权重 %s（改班 %d 次、换人 %d 次、缺口 %d 个），%s%s%s。内容：%s' % (p['key'], '  ← 成本最低（按金额）' if p.get('rec') else '', _money(p['money']), '%g' % p['weight'], evc['shift'] + evc['recall'], evc['move'], evc['rebook'], est_sum_txt(evc, '缺口按改约估' if p['log']['gaps'] else ''), '；需员工同意改班' if p['staff'] else '', ('；违反硬规则：' + '、'.join(p['ruleBad'])) if p.get('ruleBad') else '', '；'.join(parts) or '不需要改动'))
        # 分项：每个受影响的预约 / 每次改班大概花多少钱（单价同经营看板，默认情景）
        items = ['%s %s %s→%s：%s %s' % (e, wd_of(d), a, b, '叫回' if a == '休息' else '改班', est_txt({'recall' if a == '休息' else 'shift': 1})) for d, e, a, b in p['log']['shift']]
        items += ['%s %s→%s：换人 %s' % (m[0], m[1], m[2], est_txt({'move': 1})) for m in p['log']['moved'] if m[1] != '新增']
        items += ['%s 变成缺口：之后多半要改约，按改约 %s' % (g, est_txt({'rebook': 1})) for g in p['log']['gaps']]
        if items:
            print('【分项 %s】%s' % (p['key'], '；'.join(items)))
    v = R.get('verify')
    if v:
        rp = R['plans'][0]
        if v['capped']:
            print('【检验】组合太多，程序试了 %d 步还没试完，不能保证方案 %s 一定最优。' % (v['nodes'], rp['key']))
        else:
            head = '【检验】受影响 %d 张预约，程序把每张的所有可行安排（谁接、用哪个工位、要不要改班，或留作缺口）按金额、按权重各试了一遍。' % v['n']
            if rp['ruleBad']:
                tail = '但所有方案都会违反硬规则（%s），程序不推荐任何一个，请店长人工处理（比如调整午休时间或把这单改约）。' % '、'.join(rp['ruleBad'])
            elif v['moneyBest'] is None or v['weightBest'] is None:
                tail = '没有找到任何可行安排，请店长人工处理。'
            else:
                W = COST_WEIGHT
                wtxt = '按权重（改班 %g、换人 %g、改约 %g）' % (W['shift'], W['move'], W['rebook'])
                mt = '按金额：所有安排里最低 S$%s，推荐的方案 %s 是 S$%s，就是最低的。' % (_money(v['moneyBest']), rp['key'], _money(rp['money']))
                if abs(rp['weight'] - v['weightBest']) < 1e-9:
                    wt = '%s：最低 %g，方案 %s 是 %g，也是最低的。' % (wtxt, v['weightBest'], rp['key'], rp['weight'])
                else:
                    wl = next(p for p in R['plans'] if p['key'] == v['weightLowKey'])
                    wt = '%s：最低 %g，是方案 %s（S$%s）；推荐的方案 %s 是 %g，按权重不是最低。两种算法结论不一致，按金额推荐方案 %s。' % (
                        wtxt, v['weightBest'], wl['key'], _money(wl['money']), rp['key'], rp['weight'], rp['key'])
                tail = mt + wt + ('（原来的快速算法没找到最低的安排，已补上。）' if v['added'] else '')
            print(head + tail + ('' if rp['ruleBad'] else '资质、撞单、班次、午休、工时、关门这 8 项硬规则全部通过。'))
    if R.get('freed'):
        ev['freed'] = R['freed']
        # 记下取消那一刻这个工位上已有的单，之后看板才分得清哪些是“新补进来的”
        ev['before'] = [x['id'] for x in st['cur']['a'] if x['res'] == '已分配' and x['date'] == R['freed']['date'] and x.get('w') == R['freed']['w'] and x['id'] != R['freed']['id']]
        rf = R.get('refill') or []
        if rf:
            print('【补位】空出的时段可以补给：' + '；'.join('%s（%s，顾客 %s，%s %s，由 %s / %s 接待%s）' % (
                x['id'], '候补这个时间' if x['kind'] == '候补' else '原时间就在这里、之前排不上', x['c'], x['occ'], x['proj'], x['p'], x['w'],
                '，需改班' if x['change'] else '') for x in rf) + '。店长确认取消后，这些单会出现在缺口 / 候补的处理建议里，客服再跟顾客确认。')
        else:
            print('【补位】这个时段暂时没有候补或缺口顾客能补；时段先空着，之后新增预约可以直接用。')
    stab = stability(R['plans'])
    if stab:
        print('【稳不稳】' + stab)
    st['pending'] = {'label': lab, 'ev': ev, 'affected': R.get('affected', []), 'time': now(), 'plans': [{'key': p['key'], 'cost': p['cost'], 'money': p.get('money'), 'weight': p.get('weight'), 'next': p['next'], 'staff': p['staff'], 'gaps': p['log']['gaps']} for p in R['plans']]}
    with open(os.path.join(sdir(sid), 'state.json'), 'w', encoding='utf-8') as f:
        json.dump(st, f, ensure_ascii=False)
    print('以上只是方案，班表没有改。店长确认后运行：apply %s <方案字母>，或 apply %s none（只记录、不改班表）。' % (sid, sid))


def stability(plans):
    """推荐方案稳不稳：推荐按金额定，所以看“单价估高 / 估低多少，推荐会换掉”。
    每次只动一个单价（另外两个不变），和列出的其他方案比，算出推荐会换掉的那个点。单价同方案卡（基础 + 风险，各取一位小数）。
    权重（门店设置里的三个数）不影响推荐，只在【检验】里核对，不在这里分析。"""
    ok = [p for p in plans if not p.get('ruleBad')]
    rec = next((p for p in ok if p.get('rec')), None)
    if not rec or len(ok) < 2:
        return ''
    def cnt(p):
        c = plan_counts(p['log'])
        return {'shift': c['shift'] + c['recall'], 'move': c['move'], 'rebook': c['rebook']}
    um = unit_money()
    w = {k: float(um[k]) for k in ('shift', 'move', 'rebook')}
    c0 = cnt(rec)
    cost = lambda c: sum(w[k] * c[k] for k in w)
    name = {'shift': '改班', 'move': '换人', 'rebook': '改约'}
    lo, hi = {}, {}
    for p in ok:
        if p is rec:
            continue
        c1 = cnt(p)
        diff = cost(c1) - cost(c0)            # 其他方案比推荐贵多少（新元）
        for k in w:
            dk = c1[k] - c0[k]
            if dk == 0:
                continue
            t = w[k] - diff / dk               # 这个单价到 t 时两者一样贵
            if dk > 0 and t > 0:               # 对方用这种做法更多：单价降到 t 以下，对方变便宜
                if k not in lo or t > lo[k][0]:
                    lo[k] = (t, p['key'])
            elif dk < 0:                       # 对方用这种做法更少：单价升到 t 以上，对方变便宜
                if k not in hi or t < hi[k][0]:
                    hi[k] = (t, p['key'])
    f = lambda x: 'S$' + _money(x)
    parts, near = [], None
    for k in w:
        seg = []
        if k in lo:
            seg.append('低于 %s 换成方案 %s' % (f(lo[k][0]), lo[k][1]))
            r = (w[k] - lo[k][0]) / w[k]
            near = min(near or (9, ''), (r, '%s单价只要从 %s 降到 %s 以下' % (name[k], f(w[k]), f(lo[k][0]))))
        if k in hi:
            seg.append('高于 %s 换成方案 %s' % (f(hi[k][0]), hi[k][1]))
            r = (hi[k][0] - w[k]) / w[k]
            near = min(near or (9, ''), (r, '%s单价只要从 %s 升到 %s 以上' % (name[k], f(w[k]), f(hi[k][0]))))
        parts.append('%s单价（现在 %s）：%s' % (name[k], f(w[k]), '；'.join(seg) if seg else '怎么改都不影响'))
    tip = ''
    if near:
        tip = '最容易变的一项：%s，推荐就会变%s。' % (near[1], '（变动不到一半，这个推荐对单价估算比较敏感，建议店长多看一眼另一个方案）' if near[0] < 0.5 else '')
    return '推荐按金额定。每次只改一个单价时，方案 %s 一直是推荐，除非——%s。%s' % (rec['key'], '；'.join(parts), tip)


def cmd_apply(sid, args):
    _need_human('采用临时变动方案')
    S = load_store(sid)
    st = load_state(sid)
    pd = st.get('pending')
    if not pd:
        die('没有待选择的方案，请先用 event 录入临时变动。')
    k = (args[0] if args else '').upper()
    def remember(choice, cost):
        st.setdefault('events', []).append({'id': 'EV%02d' % (len(st.get('events', [])) + 1), 'label': pd['label'], 'ev': pd.get('ev'), 'time': pd.get('time', ''),
                                            'affected': pd.get('affected', []), 'plans': [{'key': x['key'], 'cost': x['cost']} for x in pd['plans']], 'choice': choice, 'cost': cost, 'decided': now()})
    if k == 'NONE':
        log(sid, st, '临时变动', '%s；未采用方案，店长线下处理' % pd['label'])
        remember('none', None)
        st['pending'] = None
        save_state(sid, st, S)
        print('已记录，班表没有改动。')
        return
    p = next((x for x in pd['plans'] if x['key'] == k), None)
    if not p:
        die('方案只能是：%s 或 none' % '、'.join(x['key'] for x in pd['plans']))
    st['cur'] = p['next']
    remember(k, p['cost'])
    st['pending'] = None
    touch(st, 'C3 ' + pd['label'])
    save_state(sid, st, S)
    log(sid, st, '临时变动', '%s；选方案 %s（约 S$%s · 权重 %s）%s' % (pd['label'], k, _money(p.get('money', p['cost']) or 0), '%g' % p['weight'] if p.get('weight') is not None else '—', '；员工已同意改班' if p['staff'] else ''))
    print('已写入 V%d 草稿：%s，方案 %s。%s' % (st['ver'], pd['label'], k, ('新增缺口 %s，请在缺口里处理。' % '、'.join(p['gaps'])) if p['gaps'] else ''))
    print('提醒：草稿要店长发布（publish %s --confirm）后才生效。' % sid)


def cmd_notices(sid, args):
    load_store(sid)
    st = load_state(sid)
    if not st['rebook']:
        print('没有待发送的改约通知。')
        return
    for r in st['rebook']:
        if r.get('kind') == 'back':
            print('■ %s 顾客 %s：候补转正 → %s' % (r['id'], r['c'], slot_txt(r['to'])))
        elif r.get('kind') == 'next':
            print('■ %s 顾客 %s：顺延到下周 → %s' % (r['id'], r['c'], slot_txt(r['to'])))
        else:
            d0, t0 = r['from'].split('|')
            print('■ %s 顾客 %s：%s %s → %s' % (r['id'], r['c'], wd_of(d0), t0, '；'.join('%d. %s' % (k + 1, slot_txt(x)) for k, x in enumerate(r.get('opts') or [r['to']]))))
        print('  草稿：' + notice_text(r))
    print('客服核对并联系顾客后，用 reply %s <预约编号> 1|2|3|no|wait 记录顾客选了哪个时段 / 都不行 / 愿意候补原时段。' % sid)


def notice_text(r):
    t = _notice_text(r)
    if r.get('redo') and t.startswith('您好！'):
        # 店长驳回过上一次的安排：先跟顾客道歉，说明之前说好的时间门店安排不了
        t = '您好！之前跟您说好的%s，门店这边需要调整，非常抱歉，需要重新跟您约一次。' % r['redo'] + t[3:]
    return t


def _notice_text(r):
    opts = r.get('opts') or [r['to']]
    if r.get('kind') == 'ask':
        d0, t0 = r['from'].split('|')
        return ('您好！您原定于%s %s %s的%s预约，这周门店实在排不开，非常抱歉。请问您哪些时间方便（哪天、上午还是下午、几点都可以）？'
                '我们按您方便的时间马上帮您查，能约就直接为您排上。给您带来不便，敬请谅解。' % (wd_of(d0), d0[5:], t0, r['proj']))
    if r.get('kind') == 'inform' and r.get('tentative'):
        return ('您好！%s，我们已经记下了。那一周的班表还没排出来，排好后再告诉您%s的确切时间；如果有变化，请告诉我们。'
                % (r.get('why') or '您说的方便时间', r['proj']))
    if r.get('kind') == 'inform':
        return ('您好！%s，您的%s已经排好：%s。到时见；如果这个时间不方便，请告诉我们。' % (r.get('why') or '之前和您约好改到这一周', r['proj'], slot_txt(opts[0])))
    if r.get('kind') == 'back':
        return '您好！您之前候补的%s的%s预约，现在有位置了。请问您还方便按这个时间来吗？方便的话回复确认即可。' % (slot_txt(opts[0]), r['proj'])
    d0, t0 = r['from'].split('|')
    if r.get('kind') == 'next' and r.get('pref'):
        return ('您好！您原定于%s %s %s的%s预约这周排不开，非常抱歉。您说%s方便，我们为您约在：%s，可以吗？方便的话回复确认即可。给您带来不便，敬请谅解。'
                % (wd_of(d0), d0[5:], t0, r['proj'], r['pref'], slot_txt(opts[0])))
    if r.get('kind') == 'next' and r.get('checked'):
        return ('您好！您原定于%s %s %s的%s预约，因为这周门店实在排不开，非常抱歉。下周的班表已经排好，我们核实过 %s 有空位，为您改到这个时间可以吗？'
                '方便的话回复确认即可。给您带来不便，敬请谅解。' % (wd_of(d0), d0[5:], t0, r['proj'], slot_txt(opts[0])))
    if r.get('kind') == 'next':
        return ('您好！您原定于%s %s %s的%s预约，因为这周门店实在排不开，非常抱歉。想和您商量改到下周：下周的班表还没排出来，'
                '您同意的话，我们会尽量安排在下周同一时间（%s），班表排好后再告诉您确切时间。给您带来不便，敬请谅解。' % (wd_of(d0), d0[5:], t0, r['proj'], slot_txt(opts[0])))
    if r.get('noWait'):
        head = '您好！您原定于%s %s %s的%s预约，那天是公众假期，门店休息，非常抱歉。' % (wd_of(d0), d0[5:], t0, r['proj'])
        body = ('我们建议改到%s。' % slot_txt(opts[0])) if len(opts) == 1 else '下面几个时间您看哪个方便：' + '；'.join('%d. %s' % (k + 1, slot_txt(x)) for k, x in enumerate(opts)) + '。'
        return head + body + '如果都不方便，我们也可以为您改到下周同一时间。给您带来不便，敬请谅解。'
    head = '您好！您原定于%s %s %s的%s预约，因门店人手安排需要调整，非常抱歉。' % (wd_of(d0), d0[5:], t0, r['proj'])
    if len(opts) == 1:
        body = '我们建议改到%s。' % slot_txt(opts[0])
    else:
        body = '下面几个时间您看哪个方便：' + '；'.join('%d. %s' % (k + 1, slot_txt(x)) for k, x in enumerate(opts)) + '。'
    return head + body + '如果都不方便，我们可以为您候补原来的时间，一有空位就第一时间通知您。给您带来不便，敬请谅解。'


def add_inform(st, a, why):
    """给客服加一条“告诉顾客时间”的通知：不挡发布，客服告诉顾客后点一下就结束"""
    if any(x['id'] == a['id'] for x in st['rebook']) or any(x.get('id') == a['id'] and x.get('kind') == 'inform' for x in st.get('noticeLog', [])):
        return False
    st['rebook'].append({'id': a['id'], 'c': a['c'], 'from': a.get('origAt', '').replace(' ', '|') or '%s|%s' % (a['date'], a['t']), 'to': '%s|%s' % (a['date'], a['occ']),
                         'opts': ['%s|%s' % (a['date'], a['occ'])], 'proj': a['proj'], 'kind': 'inform', 'why': why, 'created': now(), 'ver': st['ver']})
    return True


def cmd_inform(sid, args):
    """这一周导入后：从上一周顺延过来、当时还不知道具体时间的顾客，排上了就提醒客服告诉顾客确切时间"""
    _need_human('记录通知与顺延排位')
    S = load_store(sid)
    st = load_state(sid)
    cur = st['cur']
    # 上一周记下要求、顺延过来的顾客：原来那个时间被这周自己的顾客占了（S8 先排这周的），
    # 就按顾客的要求在这一周里找：说了方便时间的只在那个时间里找，只同意推到下周的找离原时间最近的空位；找到就排上，再告诉顾客确切时间
    moved = []
    for a in sorted([x for x in cur['a'] if x.get('carry') and x['res'] == '缺口' and not x.get('handled')], key=lambda x: (x['reg'] or '', x['id'])):
        s0, e0 = span(a)
        pf = pref_of(a) if a.get('pref') else None
        if pf:
            days = [d for d in _pref_days(pf, week_mon(a['date'])) if d in S['days']]
            hit = scan_pref(S, st, a, days, pf, e0 - s0, pf['at'] if pf.get('at') is not None else s0, skip=a['id'])
        else:
            days = sorted([d for d in S['days'] if d not in S.get('closed', {})], key=lambda d: (d != a['date'], abs(S['days'].index(d) - (S['days'].index(a['date']) if a['date'] in S['days'] else 0))))
            hit = scan_pref(S, st, a, days, None, e0 - s0, s0, skip=a['id'], use_pref=False)
        if hit:
            h = hit[0]
            a.update({'date': h['d'], 'wd': wd_of(h['d']), 't': hm(h['s']), 'occ': '%s–%s' % (hm(h['s']), hm(h['e'])), 'p': h['p'], 'w': h['w'], 'res': '已分配', 'why': ''})
            if cur['s'][h['d']][h['p']] == '全班':
                cur['lunch'][h['d'] + h['p']] = lunch_of(cur, h['d'], h['p'])
            moved.append('%s → %s %s %s' % (a['id'], h['d'][5:], wd_of(h['d']), a['occ']))
    if moved:
        touch(st, '顺延来的按要求排上')
        log(sid, st, '缺口处理', '上一周顺延来的顾客，原时间被这周的顾客占了，按顾客的要求在这一周找到空位排上：%s' % '；'.join(moved))
    n = 0
    for a in st['cur']['a']:
        if a.get('carry') and a['res'] == '已分配' and not a.get('informDone'):
            at = a.get('origAt') or ''
            if add_inform(st, a, '您原来约在 %s 的预约，之前同意改到这一周' % ((at[5:10] + ' ' + at[11:]) if len(at) >= 16 else '上一周')):
                n += 1
    if n or moved:
        save_state(sid, st, S)
        log(sid, st, '改约通知', '这一周排好后，%d 位从上一周顺延来的顾客排上了，提醒客服告诉他们确切时间' % n)
    print('需要告诉顾客确切时间的：%d 位' % n)


def cmd_urgent(sid, args):
    """加急插单：urgent S01 复测 [C099] —— 在这一周里找最早能插进去的时间（不动别人的预约）；
    urgent S01 复测 C099 --apply 2026-11-13 14:30 —— 店长同意后写进草稿，并提醒客服告诉顾客时间"""
    if not args:
        die('用法：urgent S01 项目 [顾客编号] [--apply 日期 时间] [--json]')
    S = load_store(sid)
    st = load_state(sid)
    proj = args[0]
    p = S['proj'].get(proj)
    if not p:
        die('不认识项目“%s”。可选：%s' % (proj, '、'.join(S['proj'])))
    cid = next((x for x in args[1:] if re.match(r'^C\d{3}$', x)), '加急顾客')
    occ = p['dur'] + p['prep']
    cur = st['cur']
    tmp = {'id': 'URG', 'date': None, 'proj': proj, 'role': p['role'], 'room': p['room'], 'occMin': occ, 'c': cid}
    if '--apply' in args:
        _need_human('加急插单写入草稿')
        k = args.index('--apply')
        d, t0 = norm_date(S, args[k + 1]), args[k + 2]
        s0 = tm(t0)
        tmp['date'] = d
        f = fit(S, cur, tmp, d, s0, s0 + occ, False, pending_alts(cur))
        if not f:
            die('%s %s 这个时间刚被占了，请重新找' % (d[5:], t0))
        n = 1
        while 'U%02d' % n in {x['id'] for x in cur['a']}:
            n += 1
        i = 'U%02d' % n
        a = {'id': i, 'date': d, 'wd': wd_of(d), 't': t0, 'proj': proj, 'role': p['role'], 'room': p['room'], 'occMin': occ, 'occ': '%s–%s' % (t0, hm(s0 + occ)),
             'c': cid, 'reg': now(), 'carry': 0, 'orig': '', 'origAt': '', 'pref': '', 'p': f['p'], 'w': f['w'], 'res': '已分配', 'why': '', 'urgent': True}
        cur['a'].append(a)
        md = os.path.join(DATA, sid, '预约明细.csv')       # 预约明细里也加一行：以后重排这一周不会丢
        rows = list(csv.reader(open(md, encoding='utf-8-sig')))
        head = rows[0]
        row = {'预约编号': i, '日期': d, '开始时间': t0, '项目': proj, '预计时长分钟': p['dur'], '所需岗位': p['role'], '所需工位': p['room'], '登记时间': now(), '顾客编号': cid, '时长来源': '加急插单'}
        rows.append([row.get(h, '') for h in head])
        with open(md, 'w', encoding='utf-8-sig', newline='') as fh:
            csv.writer(fh).writerows(rows)
        add_inform(st, a, '您要的加急%s' % proj)
        touch(st, '加急 ' + i)
        save_state(sid, st, S)
        msg = '加急插单 %s：顾客 %s %s，插在 %s %s %s，%s / %s 接待；没有动别人的预约，客服告诉顾客时间' % (i, cid, proj, wd_of(d), d[5:], a['occ'], f['p'], f['w'])
        log(sid, st, '加急插单', msg)
        print('已写入 V%d 草稿：%s。' % (st['ver'], msg))
        return
    out = []
    for d in S['days']:
        if first_start(d) is None or d in S.get('closed', {}):      # 已经过去的日子、闭店的日子不插
            continue
        s = max(S['open'], first_start(d))                           # 今天的话，至少留半小时给顾客赶过来
        while s + occ <= close_of(S, d) and len(out) < 3:
            tmp['date'] = d
            f = fit(S, cur, tmp, d, s, s + occ, False, pending_alts(cur))
            if f and not any(x['d'] == d and abs(x['s'] - s) < occ for x in out):
                out.append({'d': d, 's': s, 'e': s + occ, 'p': f['p'], 'w': f['w'], 'when': '%s|%s–%s' % (d, hm(s), hm(s + occ))})
            s += 10
        if len(out) >= 3:
            break
    if '--json' in args:
        print(json.dumps({'proj': proj, 'customer': cid, 'slots': out}, ensure_ascii=False))
        return
    if not out:
        print('这一周已经插不进 %s 了（不动别人的预约、不让员工加班的前提下）。' % proj)
        return
    for k, x in enumerate(out):
        print('%d. %s，%s / %s 接待%s' % (k + 1, slot_txt(x['when']), x['p'], x['w'], '  ← 最早' if k == 0 else ''))


def place_pref(sid, S, st, a, hit):
    """顾客说了方便的时间、程序查过能约：不用店长再确认，直接排（W7）。这一周的直接进草稿；以后那周的，排进那周或记进顺延清单"""
    if hit.get('ds') == sid:
        cur = st['cur']
        f = fit(S, cur, a, hit['d'], hit['s'], hit['e'], False, pending_alts(cur, skip=a['id']))
        if not f:
            return None
        a.update({'date': hit['d'], 'wd': wd_of(hit['d']), 't': hm(hit['s']), 'occ': '%s–%s' % (hm(hit['s']), hm(hit['e'])), 'p': f['p'], 'w': f['w'],
                  'res': '已分配', 'handled': False})
        if cur['s'][hit['d']][f['p']] == '全班':
            cur['lunch'][hit['d'] + f['p']] = lunch_of(cur, hit['d'], f['p'])
        return '直接排进这一周的草稿：%s（%s / %s），客服当场告诉顾客' % (slot_txt(hit['when']), f['p'], f['w'])
    a.update({'res': '已顺延', 'p': '', 'w': '', 'handled': True, 'nextTo': hit['d'],
              'later': {'d': hit['d'], 's': hit['s'], 'e': hit['e'], 'ds': hit.get('ds', week_ds(sid, hit['d'])), 'checked': bool(hit.get('checked')), 'when': hit['when']}})
    done = place_next(sid, S, a, hit['d'])
    if not hit.get('checked'):           # 那周预约表还没导入：不许诺具体时间，只说记下了
        pf = a.get('pref') if isinstance(a.get('pref'), str) else (a.get('pref') or {}).get('text', '')
        return '先记下顾客的要求（%s），%s 那周的预约表导入后再排；先跟顾客说那周班表出来后再告诉确切时间' % (pf, week_ds(sid, hit['d'])[8:10] + '-' + week_ds(sid, hit['d'])[10:12])
    return '约到 %s；%s' % (slot_txt(hit['when']), done)


def cmd_reply(sid, args):
    """客服记录顾客的回复（W7）：顾客选了某个时段 / 同意顺延，客服记下就直接排进草稿，不用店长再确认；
    程序会先查一次那个时段还空着。都不方便、愿意候补、说了方便的时间，也是客服记了就生效。店长最后只管发布。"""
    ans = args[1] if len(args) > 1 else ''
    ans = '1' if ans == 'yes' else ans
    if len(args) < 2 or ans not in ('1', '2', '3', 'no', 'wait', 'pref'):
        die('用法：reply S01 A0028 1|2|3|no|wait|pref "周三上午"（yes 等于 1）')
    _need_human('记录顾客回复')
    return _do_reply(sid, args, by='客服记录' if ans.isdigit() else '')


def _do_reply(sid, args, by=''):
    ans = args[1]
    anyway = '--anyway' in args
    args = [x for x in args if x != '--anyway']
    orig = ''
    if '--said' in args:                     # 客服转述的原话（大模型翻译前）；后面跟的是翻译成的标准说法
        k = args.index('--said')
        orig, args = ' '.join(args[k + 1:]).strip(), args[:k]
    i = args[0]
    said, hit = '', None
    if ans == 'pref':
        said = ' '.join(args[2:]).strip()
        chk = pref_check(sid, i, said)
        if not chk['understood']:
            die(chk['msg'])
        if not chk['ok'] and not anyway:
            die(chk['msg'] + '。（顾客坚持这个时间就加 --anyway 照记，店长再想办法）')
        print('【查偏好】' + chk['msg'])
        args = args[:2] + [chk['canon']]
        hit = chk.get('hit') if chk['ok'] else None
        said = orig or said
    S = load_store(sid)
    st = load_state(sid)
    r = next((x for x in st['rebook'] if x['id'] == i), None)
    if not r:
        die('%s 没有待确认的改约通知' % i)
    cur = st['cur']
    a = next(x for x in cur['a'] if x['id'] == i)
    opts = r.get('opts') or [r['to']]
    back = r.get('kind') == 'back'
    before = copy.deepcopy(a)            # 记下回复前的样子：店长驳回时，退回到这里让客服重新处理
    if r.get('kind') == 'ask':
        a.pop('ask', None)
        if ans == 'pref':
            a.update({'res': '缺口', 'p': '', 'w': '', 'handled': False, 'pref': ' '.join(args[2:]), 'prefSaid': said})
            done = place_pref(sid, S, st, a, hit) if hit else None
            msg = '%s 顾客 %s 说“%s”方便（%s），%s' % (i, r['c'], said, a['pref'], done or '回到缺口，按这个时间重新找')
        elif ans == 'no':
            a.update({'res': '已取消', 'p': '', 'w': '', 'handled': True})
            msg = '%s 顾客 %s 不再约了，这单取消' % (i, r['c'])
        else:
            die('%s 是问顾客哪些时间方便：记顾客说的方便时间（pref），或顾客不约了（no）' % i)
        if by:
            msg += '（%s）' % by
        st.setdefault('noticeLog', []).append(dict(r, before=before, reply=ans, replyText=msg.split(' ', 1)[1], replied=now()))
        st['rebook'] = [x for x in st['rebook'] if x['id'] != i]
        touch(st, 'C4 ' + i)
        save_state(sid, st, S)
        log(sid, st, '改约通知', msg)
        print('已记录：%s。（写入 V%d 草稿）' % (msg, st['ver']))
        return
    if r.get('kind') == 'inform':
        # 只是告诉顾客已经排好的时间：顾客说可以就结束；说不行就回到缺口，重新想办法
        if ans == '1':
            msg = '%s 已告诉顾客 %s：%s，顾客知道了' % (i, r['c'], slot_txt(opts[0]))
        elif ans == 'pref':
            if a['res'] == '已顺延':
                undo_carry(sid, a, '顾客说这个时间不方便')
            a.update({'res': '缺口', 'p': '', 'w': '', 'handled': False, 'pref': ' '.join(args[2:]), 'prefSaid': said, 'declined': (a.get('declined') or []) + [opts[0]]})
            done = place_pref(sid, S, st, a, hit) if hit else None
            msg = ('%s 顾客 %s 说 %s 不方便，说“%s”方便（%s），' % (i, r['c'], slot_txt(opts[0]), said, a['pref'])) + (done or '回到缺口按这个时间重新找')
        else:
            if a['res'] == '已顺延':
                undo_carry(sid, a, '顾客说这个时间不方便')
            a.update({'res': '缺口', 'p': '', 'w': '', 'handled': False, 'declined': (a.get('declined') or []) + [opts[0]]})
            msg = '%s 顾客 %s 说 %s 不方便，回到缺口重新想办法（这个时间不再推荐）' % (i, r['c'], slot_txt(opts[0]))
        if by:
            msg += '（%s）' % by
        st.setdefault('noticeLog', []).append(dict(r, before=before, reply=ans, replyText=msg.split(' ', 1)[1], replied=now()))
        st['rebook'] = [x for x in st['rebook'] if x['id'] != i]
        touch(st, 'C4 ' + i)
        save_state(sid, st, S)
        log(sid, st, '改约通知', msg)
        print('已记录：%s。' % msg)
        return
    if r.get('kind') == 'next' and ans == 'pref':
        a.update({'res': '缺口', 'p': '', 'w': '', 'handled': False, 'pref': ' '.join(args[2:]), 'prefSaid': said})
        a.pop('nextTo', None); a.pop('later', None)
        done = place_pref(sid, S, st, a, hit) if hit else None
        msg = '%s 顾客 %s 说“%s”方便（%s），%s' % (i, r['c'], said, a['pref'], done or '回到缺口，按这个时间重新找')
    elif r.get('kind') == 'next':
        if ans == '1':
            agreed = ('同意约到 %s' % slot_txt(opts[0])) if (r.get('checked') or r.get('pref')) else ('同意推到下周（下周班表排好后再告诉确切时间，尽量 %s）' % slot_txt(opts[0]))
            msg = '%s 顾客 %s %s；%s' % (i, r['c'], agreed, place_next(sid, S, a, a.get('nextTo') or opts[0].split('|')[0]))
        elif ans.isdigit():
            die('%s 只给了顾客 1 个时间（下周同一时间），只能记 1 或 no' % i)
        else:
            a.update({'res': '缺口', 'p': '', 'w': '', 'handled': False, 'nextDeclined': True})
            a.pop('nextTo', None)
            msg = '%s 顾客 %s 不想顺延到下周，回到缺口（不再建议顺延）' % (i, r['c'])
    elif ans == 'pref':
        prev = a.pop('prev', None)
        if prev:
            a.update(prev)
        dec = a.setdefault('declined', [])
        for x in opts:
            key = x.split('–')[0]
            if key not in dec:
                dec.append(key)
        a.update({'res': '缺口', 'p': '', 'w': '', 'handled': False, 'pref': ' '.join(args[2:]), 'prefSaid': said})
        a.pop('alts', None)
        done = place_pref(sid, S, st, a, hit) if hit else None
        msg = '%s 顾客 %s 给的时段都不方便，说“%s”方便（%s）；%s' % (i, r['c'], said, a['pref'], done or '回到缺口，按这个时间重新找')
    elif ans.isdigit():
        k = int(ans) - 1
        if k >= len(opts):
            die('%s 只给了顾客 %d 个时段' % (i, len(opts)))
        if k == 0 and a.get('p') and a['date'] == opts[0].split('|')[0]:
            a['res'] = '已分配'
            msg = ('%s 顾客 %s 确认按候补的原时间来：%s' if back else '%s 顾客 %s 同意改约到 %s') % (i, r['c'], slot_txt(opts[0]))
        else:
            d, s1, e1 = when_span(opts[k])
            f = fit(S, cur, a, d, s1, e1, False, pending_alts(cur, skip=i))
            if not f:
                die('第 %d 个时段（%s）刚被别的预约占用了。请让顾客在其他时段里选，或记录“都不行”' % (k + 1, slot_txt(opts[k])))
            a.update({'date': d, 'wd': wd_of(d), 't': hm(s1), 'occ': '%s–%s' % (hm(s1), hm(e1)), 'p': f['p'], 'w': f['w'], 'res': '已分配'})
            if cur['s'][d][f['p']] == '全班':
                cur['lunch'][d + f['p']] = lunch_of(cur, d, f['p'])
            msg = '%s 顾客 %s 选了第 %d 个时段：%s（%s / %s）' % (i, r['c'], k + 1, slot_txt(opts[k]), f['p'], f['w'])
        a.pop('prev', None)
    else:
        if ans == 'wait' and not back and ((a.get('prev') or {}).get('date') or a['date']) in S.get('closed', {}):
            die('%s 原来那天是公众假期，门店闭店，候补等不到。请记“都不方便”（no），程序会建议顺延到下周或别的做法' % i)
        prev = a.pop('prev', None)
        if prev:
            a.update(prev)
        if back:
            a.update({'res': '已取消', 'p': '', 'w': '', 'handled': True})
            msg = '%s 顾客 %s 不再需要候补的时间，已取消' % (i, r['c'])
        else:
            dec = a.setdefault('declined', [])
            for x in opts:
                key = x.split('–')[0]
                if key not in dec:
                    dec.append(key)
            if ans == 'wait':
                a.update({'res': '候补', 'p': '', 'w': '', 'handled': True})
                msg = '%s 顾客 %s 给的时段都不方便，愿意候补原时段（%s %s）；原时段一空出来就提醒' % (i, r['c'], a['wd'], a['occ'])
            else:
                msg = '%s 顾客 %s 给的时段都不方便，回到缺口处理（这些时段不再推荐）' % (i, r['c'])
    a.pop('alts', None)
    try:
        with open(os.path.join(sdir(sid), '通知进度.json'), encoding='utf-8') as f:
            sent = (json.load(f).get(i) or {}).get('sent', '')
    except (OSError, ValueError):
        sent = ''
    if by:
        msg += '（%s）' % by
    st.setdefault('noticeLog', []).append(dict(r, before=before, sent=sent, reply=ans, replyText=msg.split(' ', 1)[1] if ' ' in msg else msg, replied=now()))
    st['rebook'] = [x for x in st['rebook'] if x['id'] != i]
    touch(st, 'C4 ' + i)
    save_state(sid, st, S)
    log(sid, st, '改约通知', msg)
    print('已记录：%s。（写入 V%d 草稿）' % (msg, st['ver']))


def rejectable(st, i):
    """这单现在的结果是不是客服记下顾客回复得来的（店长可以驳回）：返回那条记录"""
    if any(x['id'] == i for x in st['rebook']):
        return None
    L = [x for x in st.get('noticeLog', []) if x.get('id') == i and x.get('replied')]
    if not L or L[-1].get('rejectedAt'):
        return None
    return L[-1]


def result_text(a):
    """店长看到的反馈：系统按客服的记录把这单排到了哪里"""
    if a['res'] == '已分配':
        return '已排到 %s %s %s（%s / %s）' % (wd_of(a['date']), a['date'][5:], a['occ'], a.get('p', ''), a.get('w', ''))
    if a['res'] == '已顺延':
        B, L = a.get('booked') or {}, a.get('later') or {}
        if B:
            return ('已排到 %s（%s / %s），在 %s 那周' % (slot_txt(B['when']), B['p'], B['w'], B['when'][5:10])) if B.get('ok') else \
                   ('进了 %s 那周，但那个时间已有顾客约了，在那周的缺口里处理' % B['when'][5:10])
        wk = week_ds('S00', L['d'] if L.get('d') else (a.get('nextTo') or a['date']))[4:]
        pf = a.get('pref') if isinstance(a.get('pref'), str) else (a.get('pref') or {}).get('text', '')
        return '已记下%s，等 %s-%s 那周的预约表导入后再排' % ('（顾客要：%s）' % pf if pf else '（同意推到下周）', wk[4:6], wk[6:8])
    if a['res'] == '已取消':
        return '取消这单'
    if a['res'] == '候补':
        return '候补原来的时间'
    return a['res']


def _when(d, occ):
    return '%s %s %s' % (wd_of(d), d[5:], occ)


STATE_SHORT = {'booked': '已排上', 'offered': '先替顾客留着，顾客还没选', 'back': '候补转正，先留着，等顾客回话', 'ask': '在问顾客哪些时间方便，没有占位',
               'gap': '缺口，还没处理', 'waitlist': '候补原时间，没有排上', 'next_ask': '建议顺延下周，在问顾客，还没定', 'carried': '改到以后那周',
               'cancelled': '已取消'}


def appt_state(st, a):
    """这单现在到底是什么情况——统一的说法，给智能体、页面、留痕用。
    同一个状态在不同情况下意思不一样（比如“待顾客确认”：可能是给了顾客几个时段、可能是一个时段都没给只是问顾客哪些时间方便、
    也可能是候补的原时间空出来了），这里一次翻译清楚，别让大模型自己猜。
    返回：code 情况代号；say 一句话；visit 顾客真正要来的时间（只有排上了才有）；original 原来约的时间；
    offered 给顾客挑的几个时段；held 先替顾客留着的时段（还没定）"""
    r = next((x for x in st.get('rebook', []) if x.get('id') == a['id']), None) or {}
    kind = r.get('kind', '')
    prev = a.get('prev') or {}
    original = _when(prev['date'], prev['occ']) if prev.get('date') and prev.get('occ') else _when(a['date'], a['occ'])
    out = {'code': '', 'say': '', 'visit': '', 'original': '', 'offered': [], 'held': ''}
    who = ('（%s / %s）' % (a['p'], a['w'])) if a.get('p') else ''
    res = a['res']
    if res == '已分配':
        out.update(code='booked', visit=_when(a['date'], a['occ']), say='已排上：%s%s' % (_when(a['date'], a['occ']), who))
        if kind == 'inform':
            out['say'] += '；客服还要把这个时间告诉顾客（顾客说不行会退回重新处理）'
    elif res == '待顾客确认' and (kind == 'ask' or a.get('ask')):
        out.update(code='ask', original=original,
                   say='原来的时间 %s 排不上，交给客服问顾客哪些时间方便；门店没有给顾客任何时段，也没有替顾客占位，还没定' % original)
    elif res == '待顾客确认' and kind == 'back':
        out.update(code='back', held=_when(a['date'], a['occ']),
                   say='候补的原时间 %s 空出来了，先替顾客留着%s，等客服问顾客还来不来；还没定' % (_when(a['date'], a['occ']), who))
    elif res == '待顾客确认':
        opts = [slot_txt(x) for x in (r.get('opts') or []) if '|' in x]
        org = slot_txt(r['from']) if '|' in (r.get('from') or '') else original
        held = _when(a['date'], a['occ']) if a.get('p') else ''
        out.update(code='offered', original=org, offered=opts, held=held,
                   say='原来的时间 %s 排不上，给了顾客 %d 个时段（%s）%s；顾客还没选，还没定' % (
                       org, len(opts), '；'.join('%d. %s' % (k + 1, x) for k, x in enumerate(opts)) or '—', '，先替顾客留着第 1 个%s' % who if held else ''))
    elif res == '缺口':
        pf = a.get('pref') if isinstance(a.get('pref'), str) else (a.get('pref') or {}).get('text', '')
        out.update(code='gap', original=original, say='%s 排不上（%s），还没处理%s' % (
            original, why_txt(a.get('why')), '；顾客说%s方便' % pf if pf else ''))
    elif res == '候补':
        out.update(code='waitlist', original=original, say='给的时段顾客都不方便，顾客在等原来的时间 %s 空出来；现在没有排上' % original)
    elif res == '已顺延' and kind == 'next':
        to = slot_txt((r.get('opts') or [r.get('to', '')])[0]) if '|' in ((r.get('opts') or [r.get('to', '')])[0] or '') else '下周'
        out.update(code='next_ask', original=original, say='这周 %s 排不上，建议顺延到 %s，客服在问顾客同不同意；还没定' % (original, to))
    elif res == '已顺延':
        out.update(code='carried', original=original, say='这周 %s 不排了：%s' % (original, result_text(a)))
    elif res == '已取消':
        out.update(code='cancelled', original=original, say='顾客不约了，这单取消（原来 %s）' % original)
    else:
        out.update(code=res, say=res)
    rj = r.get('rejected')
    if rj:
        out['say'] += '。店长驳回过客服之前记下的“%s”（理由：%s），要重新跟顾客约' % (rj.get('what', ''), rj.get('reason', ''))
    return out


def cmd_reject(sid, args):
    """店长驳回客服记下的处理（W10）：reject S01 A0001 理由 [--advice 建议]。
    这单退回给客服重新处理：程序不改时间安排、不排除任何时间，只把这单放回客服要联系的名单，带上店长的理由和建议；
    改到什么时间，由客服和顾客重新商量后再记。约到以后那周的，那周的那一单先撤掉。"""
    to_gap = '--to-gap' in args          # 驳回后这单回到缺口，重新出处理建议（店长驳回的那个时间不再推荐）
    args = [x for x in args if x != '--to-gap']
    if '--advice' in args:
        k = args.index('--advice')
        advice, args = ' '.join(args[k + 1:]).strip(), args[:k]
    else:
        advice = ''
    if len(args) < 2:
        die('用法：reject S01 A0001 驳回的理由 [--advice 建议]')
    _need_human('驳回客服记下的处理')
    S = load_store(sid)
    st = load_state(sid)
    cur = st['cur']
    i, reason = args[0], ' '.join(args[1:]).strip()
    if not reason:
        die('请写一句驳回的理由，客服重新联系顾客时要用')
    a = next((x for x in cur['a'] if x['id'] == i), None)
    if not a:
        die('这一周没有预约 %s' % i)
    e = rejectable(st, i)
    if not e:
        if any(x['id'] == i for x in st['rebook']):
            die('%s 还在等客服问顾客，没有记下的结果可以驳回' % i)
        die('%s 没有客服记下的顾客回复，不需要驳回' % i)
    what = result_text(a)
    told_key = '%s|%s' % (a['date'], a['t']) if a['res'] == '已分配' else ''
    B, L = a.get('booked') or {}, a.get('later') or {}
    told = ('%s %s %s' % (wd_of(a['date']), a['date'][5:], a['occ'])) if a['res'] == '已分配' else \
           slot_txt(B['when']) if B.get('ok') else ''          # 顾客之前被告知的具体时间（没有就不写时间）
    extra = undo_carry(sid, a, '店长驳回：' + reason) if (a['res'] == '已顺延' or a.get('booked')) else ''
    if e.get('before'):
        a.clear()
        a.update(copy.deepcopy(e['before']))          # 回到客服记录之前的样子
    else:                                              # 早期的记录没存“之前的样子”：回到原来的时间，先不占人和工位
        fr = e.get('from') or ''
        if '|' in fr and fr.split('|')[0] in S['days']:
            d0, t0 = fr.split('|')
            x, y = span(a)
            a.update({'date': d0, 'wd': wd_of(d0), 't': t0, 'occ': '%s–%s' % (t0, hm(tm(t0) + y - x))})
        a.update({'res': '待顾客确认', 'p': '', 'w': ''})
    if a.get('p'):                                     # 之前替顾客留的位置，这期间可能被别的预约用了：被占了就不再留位
        s0, e0 = span(a)
        if clash(busy(cur, a['date'], 'p', a['p'], i), s0, e0) or clash(busy(cur, a['date'], 'w', a['w'], i), s0, e0):
            a.update({'p': '', 'w': ''})
    info = {'reason': reason, 'advice': advice, 'what': what, 'at': now()}
    r = {k: v for k, v in e.items() if k not in ('sent', 'reply', 'replyText', 'replied', 'before', 'rejected')}
    r.update({'rejected': info, 'redo': told or '安排', 'created': now(), 'ver': st['ver']})
    if to_gap:
        prev = a.pop('prev', None)
        if prev:
            a.update({k: prev[k] for k in ('date', 'wd', 't', 'occ') if k in prev})
        for k in ('alts', 'ask', 'nextTo', 'later', 'booked'):
            a.pop(k, None)
        a.update({'res': '缺口', 'p': '', 'w': '', 'handled': False, 'why': '店长驳回了客服记下的处理（%s）' % reason, 'rejected': info})
        if told_key and told_key not in (a.get('declined') or []):
            a.setdefault('declined', []).append(told_key)
        st['rebook'] = [x for x in st['rebook'] if x['id'] != i]
    else:
        st['rebook'] = [x for x in st['rebook'] if x['id'] != i] + [r]
    e['rejected'], e['rejectedAt'] = info, now()
    try:                                               # 退回后要重新联系顾客：“已联系”清掉
        f = os.path.join(sdir(sid), '通知进度.json')
        with open(f, encoding='utf-8') as fh:
            prog = json.load(fh)
        prog.pop(i, None)
        with open(f, 'w', encoding='utf-8') as fh:
            json.dump(prog, fh, ensure_ascii=False, indent=1)
    except (OSError, ValueError):
        pass
    touch(st, '驳回 ' + i)
    save_state(sid, st, S)
    msg = '%s 店长驳回了客服记下的处理（%s），理由：%s%s；%s%s' % (
        i, what, reason, '；建议：%s' % advice if advice else '', '这单回到缺口，重新出处理建议（这个时间不再推荐）' if to_gap else '退回给客服重新联系顾客，时间安排不变', '；' + extra if extra else '')
    log(sid, st, '店长驳回', msg)
    print('已驳回：%s。（写入 V%d 草稿）' % (msg, st['ver']))


def cmd_publish(sid, args):
    S = load_store(sid)
    st = load_state(sid)
    if '--confirm' not in args:
        die('发布需要店长确认。店长核对过：上班名单与实际一致、这一周的单都处理完了、程序不知道的情况（员工意愿、重点顾客等）已考虑后，再运行 publish %s --confirm' % sid)
    if st['published'] and not st['dirty']:
        die('V%d 已发布，没有新的改动。' % st['pubVer'])
    _need_human('发布班表')
    # W5：结果落在这一周的单（缺口、等顾客选这周时间的）都处理完才能发布；改到下周或以后的（已顺延）不挡发布
    gaps = [x['id'] for x in st['cur']['a'] if x['res'] == '缺口']
    wait = [x['id'] for x in st['cur']['a'] if x['res'] == '待顾客确认']
    # 已经排进这一周、但客服还没告诉顾客确切时间的（上周顺延来的、加急插单）：顾客还不知道时间，也算没处理完
    tell = [r['id'] for r in st.get('rebook', []) if r.get('kind') == 'inform' and r['id'] not in wait]
    if gaps or wait or tell:
        why = []
        if gaps:
            why.append('还有 %d 个缺口（%s），先用 gaps / resolve 处理' % (len(gaps), '、'.join(gaps)))
        if wait:
            why.append('还有 %d 条改约在等顾客回复（%s，要选的是这一周的时间），客服记下顾客的回复后才能发布' % (len(wait), '、'.join(wait)))
        if tell:
            why.append('还有 %d 位顾客还没被告知这一周的确切时间（%s，上周顺延来的或加急插单），客服告诉顾客、记下顾客说可以后才能发布' % (len(tell), '、'.join(tell)))
        die('不能发布：' + '；'.join(why) + '。规则：这一周的单都处理完才能发布，改到下周或以后的不挡发布。')
    ok = print_check(S, st['cur'])
    if not ok:
        die('程序检查没通过，不能发布。请先处理上面打 ✗ 的项。')
    first = not st['published']
    st['published'], st['dirty'], st['pubVer'] = True, False, st['ver']
    note = '首次发布' if first else '；'.join(st['NOTES'])
    nx = [x['id'] for x in st['cur']['a'] if x['res'] == '已顺延']
    if nx:
        note += '；改到以后那周的 %d 单（%s）不在这一版里，由那周处理' % (len(nx), '、'.join(nx))
    st['VERS'][str(st['ver'])] = {'cur': copy.deepcopy(st['cur']), 't': now(), 'notes': note}
    st['NOTES'] = []
    save_state(sid, st, S)
    export(sid, S, st['cur'], '已发布_V%d' % st['ver'], st)
    log(sid, st, '发布', '发布 V%d：%s。改动：%s' % (st['ver'], kpi(st['cur']), note))
    print('已发布 V%d。%s' % (st['ver'], kpi(st['cur'])))

    for line in holiday_lines(S, st['cur']):
        if '照常营业' in line:
            print('【公众假期】' + line)
    print('文件：结果/%s/已发布_V%d_周排班.csv、已发布_V%d_预约分配.csv' % (sid, st['ver'], st['ver']))


def cmd_log(sid, args):
    p = os.path.join(sdir(sid), '决策记录.csv')
    if not os.path.exists(p):
        print('还没有记录。')
        return
    with open(p, encoding='utf-8-sig') as f:
        print(f.read())


def norm_date(S, x):
    x = x.strip()
    for d in S['days']:
        if d == x or d.endswith(x) or wd_of(d) == x:
            return d
    die('日期 %s 不在这一周（%s）' % (x, '、'.join('%s %s' % (wd_of(d), d) for d in S['days'])))


def arg_val(args, k):
    return args[args.index(k) + 1] if k in args and args.index(k) + 1 < len(args) else None


# ---------------------------------------------------------------- 经营看板（排得值不值）
# 只读：读 结果/<门店-周>/state.json、智能体.json 和 数据/ 里的班次定义，算顾客、人力、店长、成本四类指标。
# 金额是“估算”：每类事件的单价 = 几个分项相加，分项写清来源；查不到依据的标“假设”，页面上可以调。
# 依据整理见 成本单价依据.md。数据全部是模拟数据。
# 金额分两层：
#   第一层“基础成本”——排班变动本身花的人力：工资时间、协调、通知、交接、额外出勤工资，比较容易解释；
#   第二层“风险估算”——顾客爽约、时段空着、顾客流失这些不确定的影响，参数多是假设，用低 / 默认 / 高三种情景看范围。
# 2026-11-27 按店长意见：去掉员工离职替换成本；S$90 改叫“未利用时段的收入损失估算”（收入不是利润，时段补上了就没有损失）；
# 取消后流失 30% 只作高风险情景；叫回不再默认按法定 2 天工资。
COST_PARAMS = [
    # key, 名称, 默认值, 单位, 类型, 来源, 怎么用
    ('aud_wage', '听力师月基本工资中位数', 5522, 'S$/月', '公开资料',
     '新加坡人力部 Occupational Wages 2025，Table 4.12：卫生与社会服务业常见职业的全职本地居民员工月基本工资与总工资（2025 年 6 月），Audiologist（SSOC 22661），基本工资中位数。这是行业统计中位数，不是企业实际工资，也不代表外籍及兼职员工',
     '按人力部公式换成时薪：12 × 月薪 ÷ (52 × 44) ≈ S$28.96/小时'),
    ('cso_wage', '客服月基本工资中位数', 3015, 'S$/月', '公开资料',
     '同上 Table 4.12，Customer service officer/clerk（SSOC 42245），基本工资中位数（2025 年 6 月）',
     '同一公式换成时薪 ≈ S$15.81/小时；客服打电话、通知顾客的时间按这个算'),
    ('ot_mult', '加班费倍数', 1.5, '倍', '法规',
     '新加坡法定加班最低倍率（人力部 Hours of work, overtime and rest days），只适用于符合法定条件的员工，即《雇佣法》第 4 部分员工（非体力月基本工资 ≤ S$2,600、体力 ≤ S$4,500；管理和执行人员不适用）。听力师 S$5,522、客服 S$3,015 都超过非体力门槛，不能说依法一定享有 1.5 倍；本项目作为参考参数，实际适用以员工合同及法律条件为准',
     '改班加班费 = 加班小时 × 时薪 × 1.5（加班小时默认 0，所以目前不增加成本）'),
    ('ot_hours', '每次改班产生的加班小时', 0, '小时', '本项目设定',
     '本项目假设：改班只是调整班次时间，不增加合同约定的工时，所以默认不产生加班（这是假设，不是因为周工时 ≤ 44 小时就一定没有加班）。若改班超出合同工时，按实际超出的小时填，例如早班 4 小时改全班 7 小时填 3',
     '改班加班费 = 加班小时 × 时薪 × 1.5；默认 0'),
    ('recall_days', '叫回额外出勤工资（待企业确认，暂不计入）', 0, '天工资', '待企业确认',
     '企业参数，待企业按合同确认。这里的 0 表示“暂不计入”，不代表实际工资为 0。法定参照：应雇主要求在休息日上班超过半天付 2 天基本工资，只适用于《雇佣法》第 4 部分员工，听力师不在此列',
     '叫回额外工资 = 天数 × 日薪；日薪 = 12 × 月薪 ÷ (52 × 每周上班天数) ≈ S$254.86。企业确认后填，例如多付 1 天填 1，符合第 4 部分条件的员工填 2'),
    ('days_week', '每周上班天数', 5, '天', '本项目设定', '模拟员工表：每人可上班日为周二至周六 5 天', '把月薪换成日薪'),
    ('coord_min', '店长协调一次改班的时间', 15, '分钟', '假设', '小组假设（打电话征得员工同意、改表），待企业核实', '按听力师时薪折算：听力师时薪只作店长时间成本的代理值，不代表店长实际工资'),
    ('handover_min', '换人时听力师交接时间', 10, '分钟', '假设', '小组假设（看病历、上次验配记录）', '按听力师时薪折算'),
    ('notify_min', '客服通知一次的时间', 5, '分钟', '假设', '小组假设（换人时告知顾客）', '按客服时薪折算'),
    ('call_min', '客服改约沟通时间', 15, '分钟', '假设', '小组假设（打电话、等回复、记录）', '按客服时薪折算'),
    ('slot_value', '未利用预约时段的收入损失估算', 90, 'S$', '公开资料',
     'Thomson Medical（2025）：新加坡诊所听力测试一般 S$45–140（含消费税）；S$90 是这个范围内的近似参考值（算术中点为 S$92.50，暂保留 S$90）。这是收入估算，不是利润，也不是已经发生的财务损失',
     '只在时段空着、没被别的顾客补上时才算；乘以（1 − 时段补位率）'),
    ('refill', '时段补位率', 0, '概率', '假设',
     '取消或爽约空出来的时段被别的顾客补上的概率。没有门店数据，默认 0，即按“完全空着”算，是收入损失的上限估计',
     '时段损失 = S$90 × (1 − 补位率)；填 1 表示总能补上，时段损失为 0'),
    ('noshow_uplift', '门店主动改约后爽约率增加（6.2 个百分点）', 0.062, '概率', '文献',
     'Liu, Xie, Yang & Zheng (2019), Manufacturing & Service Operations Management 21(4):780–797：研究对象为复诊患者，预约被诊所改期后爽约概率增加 6.2 个百分点（绝对增加，不是相对增加 6.2%；顾客自己改期则减少 10.9 个百分点）。本项目把它作为模拟参考值，用在改约和顺延上属于项目假设，不是门店实测结果',
     '爽约造成的时段损失 = 6.2% × S$90 × (1 − 补位率)'),
    ('cac_usd', '顾客流失损失（以获客成本作代理）', 450, 'US$', '公开资料',
     'Auditdata（听力行业软件商）营销指南：零售听力行业获客成本基准为每位新顾客 US$450 以上。这是行业参考值，不是新加坡门店实测数据，也不是同行评审研究。注意：再找一位新顾客的营销成本，不等于失去一位老顾客的全部经济损失',
     '顾客流失风险 = 流失概率 × 这个金额 × 汇率'),
    ('fx', '美元兑新元', 1.30, 'S$/US$', '假设', '2026 年 11 月市场汇率约 1.28–1.34，取 1.30', '把美元来源换成新元'),
    ('churn_rebook', '本周内改约后顾客流失概率', 0.02, '概率', '假设', '小组假设，无直接文献依据；情景：低 0%、默认 2%、高 5%', '× 流失损失 × 汇率'),
    ('churn_carry', '顺延到以后后顾客流失概率', 0.05, '概率', '假设', '小组假设，无直接文献依据；等得越久越容易流失，所以比本周内改约高；情景：低 0%、默认 5%、高 10%', '× 流失损失 × 汇率'),
    ('churn_cancel', '顾客取消后流失概率', 0.10, '概率', '假设',
     '小组假设，无直接文献依据。取消（这次预约不做了）和流失（以后不再来）是两件事，取消不等于流失；情景：低 0%、默认 10%、高 30%（高风险情景下取消单价 S$265.5）',
     '× 流失损失 × 汇率'),
]
# 低 / 默认 / 高 三种风险情景：只动三个流失概率，示例值，用于敏感性分析，不是文献结论
COST_SCENARIOS = {
    'low': {'name': '低风险', 'churn_rebook': 0, 'churn_carry': 0, 'churn_cancel': 0},
    'default': {'name': '默认', 'churn_rebook': 0.02, 'churn_carry': 0.05, 'churn_cancel': 0.10},
    'high': {'name': '高风险', 'churn_rebook': 0.05, 'churn_carry': 0.10, 'churn_cancel': 0.30},
}
_H = 12 / (52 * 44)   # 人力部：月薪 → 时薪
COST_EVENTS = [
    # 事件, 名称, 对应现有权重, [(分项, 层, 系数, 乘的参数, 除的参数)]；参数名前加 1- 表示乘 (1 − 这个参数)
    # 层：base 基础成本；risk 风险估算
    ('shift', '改班（同一天改班次）', 'shift', [
        ('店长协调（听力师时薪代理）', 'base', _H / 60, ['coord_min', 'aud_wage'], []),
        ('加班费', 'base', _H, ['ot_hours', 'aud_wage', 'ot_mult'], [])]),
    ('recall', '叫回（休息日来上班）', 'shift', [
        ('额外出勤工资（待企业确认）', 'base', 12 / 52, ['recall_days', 'aud_wage'], ['days_week']),
        ('店长协调（听力师时薪代理）', 'base', _H / 60, ['coord_min', 'aud_wage'], [])]),
    ('move', '换人（时间不变）', 'move', [
        ('听力师交接', 'base', _H / 60, ['handover_min', 'aud_wage'], []),
        ('客服通知顾客', 'base', _H / 60, ['notify_min', 'cso_wage'], [])]),
    ('rebook', '本周内改约', 'rebook', [
        ('客服沟通', 'base', _H / 60, ['call_min', 'cso_wage'], []),
        ('爽约造成的时段损失', 'risk', 1, ['noshow_uplift', 'slot_value', '1-refill'], []),
        ('顾客流失风险', 'risk', 1, ['churn_rebook', 'cac_usd', 'fx'], [])]),
    ('carry', '顺延到以后', 'rebook', [
        ('客服沟通', 'base', _H / 60, ['call_min', 'cso_wage'], []),
        ('爽约造成的时段损失', 'risk', 1, ['noshow_uplift', 'slot_value', '1-refill'], []),
        ('顾客流失风险', 'risk', 1, ['churn_carry', 'cac_usd', 'fx'], [])]),
    ('cancel', '顾客取消', 'rebook', [
        ('未利用时段的收入损失', 'risk', 1, ['slot_value', '1-refill'], []),
        ('顾客流失风险', 'risk', 1, ['churn_cancel', 'cac_usd', 'fx'], [])]),
]


def unit_prices(params=None):
    """每类事件的估算单价（新元）和分项，分基础成本 / 风险估算两层。params 不给就用默认值。"""
    p = {k: v for k, _, v, *_ in COST_PARAMS}
    p.update(params or {})
    val = lambda m: 1 - float(p[m[2:]]) if m.startswith('1-') else float(p[m])
    out = {}
    for key, name, w, terms in COST_EVENTS:
        rows, raw = [], {'base': 0.0, 'risk': 0.0}
        for lab, layer, coef, mul, div in terms:
            v = coef
            for m in mul:
                v *= val(m)
            for d in div:
                v /= float(p[d]) or 1
            raw[layer] += v
            rows.append({'label': lab, 'layer': layer, 'value': round(v, 2)})
        # 显示用两位小数；合计金额用没四舍五入的单价算（_x），和看板页面上的重算结果一分不差
        out[key] = {'name': name, 'weight': w, 'terms': rows, 'base': round(raw['base'], 2), 'risk': round(raw['risk'], 2),
                    'total': round(raw['base'] + raw['risk'], 2), 'base_x': raw['base'], 'risk_x': raw['risk']}
    return out


def cost_amounts(counts, params=None):
    """次数 × 单价：基础成本、风险估算、合计"""
    up = unit_prices(params)
    base = round(sum(counts.get(k, 0) * up[k]['base_x'] for k in up), 2)
    risk = round(sum(counts.get(k, 0) * up[k]['risk_x'] for k in up), 2)
    return {'base': base, 'risk': risk, 'amount': round(base + risk, 2)}


def _money(x):
    x = round(float(x), 1)
    return ('%d' % x) if x == int(x) else ('%.1f' % x)


def est_txt(counts, note=''):
    """把一个方案涉及的事件次数换成估算金额（默认情景，单价同经营看板），给店长看“这么做大概花多少钱”。"""
    a = cost_amounts(counts)
    b, r = round(a['base'], 1), round(a['risk'], 1)          # 先把分项取一位小数，合计用分项相加，页面上加起来对得上
    return '估算约 S$%s（基础 S$%s + 风险 S$%s%s）' % (_money(b + r), _money(b), _money(r), '；' + note if note else '')


def est_sum_txt(counts, note=''):
    """和 est_txt 一样，但合计 = 每一项先取一位小数再相加，跟【分项】里逐条列的金额加起来一分不差"""
    up = unit_prices()
    b = sum(n * round(up[k]['base_x'], 1) for k, n in counts.items() if n)
    r = sum(n * round(up[k]['risk_x'], 1) for k, n in counts.items() if n)
    b, r = round(b, 1), round(r, 1)
    return '估算约 S$%s（基础 S$%s + 风险 S$%s%s）' % (_money(b + r), _money(b), _money(r), '；' + note if note else '')


def unit_money():
    """每类事件一次多少钱：基础、风险各取一位小数再相加（和缺口卡、【分项】里显示的单价一致）"""
    up = unit_prices()
    return {k: round(round(up[k]['base_x'], 1) + round(up[k]['risk_x'], 1), 1) for k in up}


def plan_counts(log):
    return {'shift': sum(1 for x in log['shift'] if x[2] != '休息'), 'recall': sum(1 for x in log['shift'] if x[2] == '休息'),
            'move': len([m for m in log['moved'] if m[1] != '新增']), 'rebook': len(log['gaps'])}


def plan_money(log):
    """方案花多少钱（新元，默认情景，缺口按改约估）"""
    um, c = unit_money(), plan_counts(log)
    return round(sum(n * um[k] for k, n in c.items()), 1)


def plan_weight(log):
    """方案的权重分：改班（含叫回）× 改班权重 + 换人 × 换人权重 + 缺口 × 改约权重（门店设置里的三个数）"""
    w, c = COST_WEIGHT, plan_counts(log)
    return round((c['shift'] + c['recall']) * w['shift'] + c['move'] * w['move'] + c['rebook'] * w['rebook'], 2)


def _exact_with(S, base, order, t, table):
    """用指定的一套成本（金额或权重）穷举，算完把 COST 还原"""
    saved = dict(COST)
    COST.update(table)
    try:
        return exact_best(S, base, order, t)
    finally:
        COST.clear()
        COST.update(saved)


def _shift_ev(f):
    """改派 / 改约时，接待的人要不要改班：休息日来上班 = 叫回，同一天换班次 = 改班"""
    if not f or not f.get('change'):
        return {}
    return {'recall': 1} if f.get('from') in (None, '', '休息') else {'shift': 1}


def _gap_reason(why):
    w = why_txt(why) if why else ''
    if '假期' in w:
        return '公众假期闭店'
    if '工位' in w:
        return '工位不够'
    if '关门' in w:
        return '关门前做不完'
    if any(k in w for k in ('人', '员工', '班', '资质')):
        return '人手不够'
    return w or '其他'


EV_REASON = {'leave': '员工请假', 'add': '临时新增预约', 'late': '顾客迟到', 'overrun': '项目超时', 'room': '工位不可用', 'cancel': '顾客取消'}


def _mins(a, b):
    try:
        f = lambda x: datetime.datetime.strptime(x, '%Y-%m-%d %H:%M:%S' if len(x) > 16 else '%Y-%m-%d %H:%M')
        return (f(b) - f(a)).total_seconds() / 60
    except Exception:
        return None


def week_metrics(sid):
    """一周（一个数据集）的经营指标。没排过班返回 None。"""
    st = load_state(sid, need=False)
    if not st:
        return None
    S = load_store(sid)
    base, cur = st['BASE'], st['cur']
    B = {a['id']: a for a in base['a']}
    own = [a for a in cur['a'] if not a.get('orig')]           # 本周自己的预约；上周顺延来的单在上周已经算过
    carry_in = [a for a in cur['a'] if a.get('orig')]
    want = lambda a: (B.get(a['id'], a)['date'], B.get(a['id'], a)['t'])
    at_orig, rebook, carried, cancelled, open_, cust_cancel = [], [], [], [], [], []
    for a in own:
        r = a['res']
        if r == '已分配':
            if (a['date'], a['t']) == want(a):
                at_orig.append(a['id'])
            else:
                rebook.append(a['id'])
        elif r == '已顺延':
            carried.append(a['id'])
        elif r == '已取消' and a.get('byCustomer'):
            cust_cancel.append(a['id'])          # 顾客自己取消已排好的预约：不是排班造成的，不算排班变动成本
        elif r == '已取消':
            cancelled.append(a['id'])
        else:
            open_.append(a['id'])
    # 改约、换人、改班、叫回：按“程序第一次排的草稿（BASE）→ 每个发布版本 → 现在”一步一步比，
    # 同一单先改约、后来又因为请假换人（如 A0004），两次都算
    snaps = [base] + [st['VERS'][v]['cur'] for v in sorted(st.get('VERS', {}), key=lambda x: int(x))] + [cur]
    rb_ev, mv_ev, shift_chg, recall = [], [], [], []
    for prev, nxt in zip(snaps, snaps[1:]):
        P0 = {a['id']: a for a in prev['a']}
        for a in nxt['a']:
            b = P0.get(a['id'])
            if a.get('orig') or not b or a['res'] != '已分配' or not a.get('p'):
                continue
            if (a['date'], a['t']) != (b['date'], b['t']):
                rb_ev.append(a['id'])
            elif b['res'] == '已分配' and b.get('p') and b['p'] != a['p']:
                mv_ev.append(a['id'])
        for d in S['days']:
            for e, k1 in nxt['s'].get(d, {}).items():
                k0 = prev['s'].get(d, {}).get(e, '休息')
                if k1 == k0 or k1 == '请假' or k0 == '请假':
                    continue
                (recall if k0 == '休息' and k1 != '休息' else shift_chg).append({'date': d, 'e': e, 'from': k0, 'to': k1})
    # 平均改约次数：被改约 / 顺延 / 取消的单，每单发过几次改约通知
    nlog = {}
    for n in st.get('noticeLog', []):
        nlog[n.get('id')] = nlog.get(n.get('id'), 0) + 1
    changed = [i for i in rebook + carried + cancelled]
    avg_times = round(sum(nlog.get(i, 1) for i in changed) / len(changed), 2) if changed else 0
    # 缺口原因、处理方式：程序第一次排出的缺口 + 临时变动影响到的单
    affected = {}
    for a in base['a']:
        if a['res'] == '缺口' and not a.get('orig'):
            affected[a['id']] = _gap_reason(a.get('why'))
    # 补位：顾客取消空出的时段，后来有没有别的预约排进去（同一天、同一工位、时间重叠，且不是取消时就在那里的单）
    freed_n, refilled = 0, []
    for ev in st.get('events', []):
        E = ev.get('ev') or {}
        if E.get('type') != 'cancel' or ev.get('choice') in (None, 'none') or not E.get('freed'):
            continue
        fr = E['freed']
        freed_n += 1
        s0, e0 = span({'occ': fr['occ']})
        by = next((x['id'] for x in cur['a'] if x['res'] == '已分配' and x['id'] != fr['id'] and x['date'] == fr['date'] and x.get('w') == fr['w']
                   and span(x)[0] < e0 and s0 < span(x)[1] and x['id'] not in E.get('before', [])), None)
        if by:
            refilled.append({'freed': fr['id'], 'by': by})
    for ev in st.get('events', []):
        if (ev.get('ev') or {}).get('type') == 'cancel':
            continue                              # 顾客主动取消不算“受影响预约”
        for i in ev.get('affected', []):
            affected.setdefault(i, EV_REASON.get((ev.get('ev') or {}).get('type'), '临时变动'))
    curm = {a['id']: a for a in cur['a']}
    how, reasons = {}, {}
    for i, why in affected.items():
        a = curm.get(i)
        if not a:
            k = '其他'
        elif a['res'] == '已分配':
            k = ('换人，时间不变' if i in mv_ev else '原时间排上') if (a['date'], a['t']) == want(a) else '本周改到别的时间'
        elif a['res'] == '已顺延':
            k = '顺延到以后'
        elif a['res'] == '已取消':
            k = '顾客取消'
        else:
            k = '还没处理完'
        how[k] = how.get(k, 0) + 1
        reasons[why] = reasons.get(why, 0) + 1
    # 人力
    staff = []
    for e in S['staff']:
        h = hours_cur(S, cur, e['id'])
        svc = sum(a.get('occMin', 0) for a in cur['a'] if a['res'] == '已分配' and a.get('p') == e['id']) / 60
        staff.append({'id': e['id'], 'role': e['role'], 'hours': round(h, 2), 'service': round(svc, 2),
                      'util': round(svc / h, 3) if h else None})
    svc_roles = {pj['role'] for pj in S['proj'].values()}
    # 可上班工时：这周每个能上班的日子都排最长的班（周一至周五全班，周六早班），扣掉请假，不超过周工时上限
    def avail_hours(e):
        tmp = {'s': {d: {e['id']: ('早班' if widx(d) == 5 else '全班')} for d in S['days'] if widx(d) in e['avail']}, 'uw': cur.get('uw', {})}
        return min(WEEK_CAP, sum(day_hours(S, tmp, d, e['id']) for d in tmp['s']))
    for x, e in zip(staff, S['staff']):
        x['serves'] = x['role'] in svc_roles                              # 店长、客服不接预约，不算进利用率和均衡度
        x['avail'] = round(avail_hours(e), 2)
        x['share'] = round(x['hours'] / x['avail'], 4) if x['avail'] else None   # 排班工时 ÷ 可上班工时
    # 工时均衡度：同一岗位里比“排班工时 ÷ 可上班工时”，算 1 − 变异系数；有两个人以上的岗位才比，按人数加权
    groups = {}
    for x in staff:
        if x['serves'] and x['share'] is not None:
            groups.setdefault(x['role'], []).append(x['share'])
    parts = []
    for role, v in groups.items():
        if len(v) >= 2:
            mean = sum(v) / len(v)
            cv = (sum((y - mean) ** 2 for y in v) / len(v)) ** 0.5 / mean if mean else 0
            parts.append((role, len(v), max(0.0, 1 - cv)))
    balance = round(sum(n * b for _, n, b in parts) / sum(n for _, n, _ in parts), 4) if parts else None
    balance_by_role = {r: round(b, 4) for r, _, b in parts}
    tot_h, tot_s = sum(x['hours'] for x in staff if x['serves']), sum(x['service'] for x in staff if x['serves'])
    # 初始排班草稿（BASE，程序第一次按预约表自动排出的结果，不是门店真实人工排班）的同口径指标，用来和 AI 优化后对比
    serve_ids = [e['id'] for e, x in zip(S['staff'], staff) if x['serves']]
    b_own = [a for a in base['a'] if not a.get('orig')]
    b_h = sum(hours_cur(S, base, e) for e in serve_ids)
    b_s = sum(a.get('occMin', 0) for a in base['a'] if a['res'] == '已分配' and a.get('p') in serve_ids) / 60
    b_booked = sum(a['res'] == '已分配' for a in b_own)
    baseline = {'total': len(b_own), 'booked': b_booked, 'atOrig': b_booked, 'open': sum(a['res'] != '已分配' for a in b_own),
                'hours': round(b_h, 2), 'service': round(b_s, 2), 'util': round(b_s / b_h, 4) if b_h else 0,
                'gapsAtStart': sum(1 for i in affected if B.get(i, {}).get('res') == '缺口'),
                'laterEvents': sum(1 for i in affected if B.get(i, {}).get('res') != '缺口')}
    # 店长：智能体提的建议
    ag = {}
    try:
        with open(os.path.join(sdir(sid), '智能体.json'), encoding='utf-8') as f:
            ag = json.load(f)
    except Exception:
        pass
    props = ag.get('proposals', [])
    ai = [p for p in props if p.get('kind') != 'review']                  # review 是核对客服记录，不算 AI 建议
    decided = [p for p in ai if p.get('status') in ('done', 'rejected')]
    adopted = [p for p in decided if p['status'] == 'done' and (p.get('kind') != 'resolve' or p.get('done') in (None, p.get('choice')))]
    switched = [p for p in decided if p['status'] == 'done' and p.get('kind') == 'resolve' and p.get('done') not in (None, p.get('choice'))]
    # 人工闸门的工作量：店长要确认几件、实际点了几次（一键确认算 1 次）。
    # 网页每次店长确认都记一笔到 店长操作.json；没有这个文件的旧数据，按已拍板的件数算（每件当 1 次）
    ops = []
    try:
        with open(os.path.join(sdir(sid), '店长操作.json'), encoding='utf-8') as f:
            ops = json.load(f)
    except Exception:
        pass
    if ops:
        gate_items, gate_clicks = sum(int(o.get('n', 1)) for o in ops), len(ops)
    else:
        gate_items = gate_clicks = sum(p.get('status') in ('done', 'rejected') for p in props)
    n = len(own)
    counts = {'shift': len(shift_chg), 'recall': len(recall), 'move': len(mv_ev), 'rebook': len(rb_ev), 'carry': len(carried), 'cancel': len(cancelled)}
    w = S['settings']['cost']
    weighted = (counts['shift'] + counts['recall']) * w['shift'] + counts['move'] * w['move'] + (counts['rebook'] + counts['carry'] + counts['cancel']) * w['rebook']
    pct = lambda x: round(x / n, 4) if n else 0
    # 看板“展开算式”用：每张本周预约最后的去向（每张只归一类），和初始草稿排上 / 没排上的是哪几张
    mv_set = set(mv_ev)
    fate = {'原时间排上': [i for i in at_orig if i not in mv_set], '换人，时间不变': [i for i in at_orig if i in mv_set],
            '本周改到别的时间': list(rebook), '顺延到以后': list(carried), '顾客主动取消': list(cust_cancel),
            '不接（顾客取消）': list(cancelled), '还没处理完': list(open_)}
    baseline['bookedIds'] = [a['id'] for a in b_own if a['res'] == '已分配']
    baseline['gapIds'] = {a['id']: _gap_reason(a.get('why')) for a in b_own if a['res'] != '已分配'}
    # 数据更新时间：这一周的排班数据最后一次写入的时间（UTC+8，新加坡 / 台北同一时区）
    try:
        mt = os.path.getmtime(os.path.join(sdir(sid), 'state.json'))
        updated = (datetime.datetime.utcfromtimestamp(mt) + datetime.timedelta(hours=8)).strftime('%Y-%m-%d %H:%M')
    except OSError:
        updated = ''
    return {
        'dataset': sid, 'week': S['days'][0], 'days': [S['days'][0], S['days'][-1]], 'updated': updated, 'published': bool(st.get('published') and not st.get('dirty')),
        'fate': fate,
        'status': ('已发布 V%d' % st['pubVer'] if st.get('published') and not st.get('dirty') else 'V%d 草稿' % st.get('ver', 1)),
        'baseline': baseline,
        'customer': {'total': n, 'atOrig': len(at_orig), 'satisfy': pct(len(at_orig)), 'rebookRate': pct(len(rebook)),
                     'booked': len(at_orig) + len(rebook), 'arranged': len(at_orig) + len(rebook) + len(carried),
                     'carryRate': pct(len(carried)), 'cancelRate': pct(len(cancelled)), 'open': len(open_),
                     'avgTimes': avg_times, 'carryIn': len(carry_in), 'carryInBooked': sum(a['res'] == '已分配' for a in carry_in),
                     'custCancel': len(cust_cancel), 'freed': freed_n, 'refilled': len(refilled), 'refillIds': refilled,
                     'refillRate': round(len(refilled) / freed_n, 4) if freed_n else None},
        'labor': {'hours': round(tot_h, 2), 'service': round(tot_s, 2), 'util': round(tot_s / tot_h, 4) if tot_h else 0,
                  'balance': balance, 'balanceByRole': balance_by_role, 'shiftChanges': len(shift_chg), 'recalls': len(recall),
                  'changes': shift_chg + recall, 'staff': staff},
        'manager': {'aiDecided': len(decided), 'aiAdopted': len(adopted), 'aiSwitched': len(switched),
                    'aiRejected': sum(p['status'] == 'rejected' for p in decided),
                    'adoptRate': round(len(adopted) / len(decided), 4) if decided else None,
                    'pending': sum(p.get('status') == 'open' for p in props),
                    'gateItems': gate_items, 'gateClicks': gate_clicks, 'gateLogged': bool(ops),
                    'itemsPerAffected': round(gate_items / len(affected), 2) if affected else None,
                    'clicksPerAffected': round(gate_clicks / len(affected), 2) if affected else None,
                    'reviews': sum(p.get('kind') == 'review' for p in props)},
        'cost': {'counts': counts, 'weights': {'shift': w['shift'], 'move': w['move'], 'rebook': w['rebook']}, 'weighted': weighted,
                 **cost_amounts(counts),
                 'scenarios': {k: dict(cost_amounts(counts, {x: v for x, v in sc.items() if x != 'name'}), name=sc['name']) for k, sc in COST_SCENARIOS.items()},
                 'ids': {'rebook': rb_ev, 'carry': carried, 'cancel': cancelled, 'move': mv_ev}},
        'reasons': reasons, 'handling': how,
        'beforeAfter': {'before': len(affected), 'after': len(open_)},
    }


def dashboard(base):
    """一家门店所有排过班的周，按周排好；附成本单价的依据和默认值。"""
    base = (base or '')[:3]
    weeks = []
    names = sorted(x for x in (os.listdir(OUT) if os.path.isdir(OUT) else []) if x == base or x.startswith(base + '-'))
    for sid in names:
        try:
            m = week_metrics(sid)
        except SystemExit:
            m = None
        if m:
            weeks.append(m)
    weeks.sort(key=lambda m: m['week'])
    params = [{'key': k, 'name': nm, 'value': v, 'unit': u, 'kind': kd, 'src': src, 'use': use} for k, nm, v, u, kd, src, use in COST_PARAMS]
    events = [{'key': k, 'name': nm, 'weight': w, 'terms': [{'label': t[0], 'layer': t[1], 'coef': t[2], 'mul': t[3], 'div': t[4]} for t in terms]} for k, nm, w, terms in COST_EVENTS]
    return {'store': base, 'simulated': True, 'weeks': weeks, 'params': params, 'events': events, 'prices': unit_prices(), 'scenarios': COST_SCENARIOS}


def cmd_metrics(sid, args):
    """只读：打印经营看板的主要指标（不改任何东西）。"""
    D = dashboard(sid)
    if not D['weeks']:
        die('门店 %s 还没有排过班的周' % sid)
    print('【经营看板】%s（模拟数据；金额为估算）' % D['store'])
    for m in D['weeks']:
        c, l, g, k = m['customer'], m['labor'], m['manager'], m['cost']
        print('%s 周（%s）：预约 %d，按原时间排上 %d（满足率 %.0f%%）；改约 %d、顺延 %d、取消 %d；工时利用率 %.0f%%；改班 %d、叫回 %d；AI 建议采纳率 %s；变动成本 %s；基础成本 S$%.0f + 风险估算 S$%.0f（低 S$%.0f–高 S$%.0f）'
              % (m['week'][5:], m['status'], c['total'], c['atOrig'], c['satisfy'] * 100, k['counts']['rebook'], k['counts']['carry'], k['counts']['cancel'],
                 l['util'] * 100, l['shiftChanges'], l['recalls'], '—' if g['adoptRate'] is None else '%.0f%%' % (g['adoptRate'] * 100), k['weighted'], k['base'], k['risk'], k['scenarios']['low']['risk'], k['scenarios']['high']['risk']))
    print('单价（估算，S$，基础 + 风险）：' + '，'.join('%s %.1f + %.1f' % (v['name'], v['base'], v['risk']) for v in D['prices'].values()))


# ---------------------------------------------------------------- 人工确认闸门
# 改动班表/记录的命令，只能由网页进程在“人点了确认”之后带着这个环境变量调用。
# 智能体在 Harness 里跑命令时没有这个变量，只能通过 agent_cli.py 提交“待确认”。
def _human_confirmed():
    return os.environ.get('PAIBAN_HUMAN_CONFIRMED') == '1'


def _need_human(what):
    if not _human_confirmed():
        die('“%s”会改班表或记录，只能由人在网页上点“确认 / 采纳 / 发布”后执行。'
            '智能体请改用：python3 agent_cli.py propose ... 提交待确认。' % what)


CMDS = {'schedule': cmd_schedule, 'status': cmd_status, 'check': cmd_check, 'show': cmd_show, 'gaps': cmd_gaps, 'resolve': cmd_resolve, 'event': cmd_event, 'apply': cmd_apply, 'notices': cmd_notices, 'reply': cmd_reply, 'inform': cmd_inform, 'urgent': cmd_urgent, 'reject': cmd_reject, 'publish': cmd_publish, 'log': cmd_log, 'metrics': cmd_metrics}

if __name__ == '__main__':
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass
    a = sys.argv[1:]
    if not a or a[0] in ('-h', '--help', 'help') or a[0] not in CMDS:
        print(__doc__)
        print('现有门店：' + ('、'.join(stores()) or '无'))
        sys.exit(0)
    if len(a) < 2:
        die('请写门店编号，例如：python3 paiban.py %s S01' % a[0])
    CMDS[a[0]](a[1], a[2:])

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本体表：把本体里的 19 个对象，各导出成一张表（第 11 组 · 模拟数据）。

排班程序每次保存、智能体每次提交或决定、客服每次记录，都会自动重新导出一遍，
放在 结果/<门店-周>/本体表/ 下，用 Excel 直接打开。表头就是本体里的中文属性名。

单独运行：python3 ontology_tables.py S01-20261123
"""
import csv, json, os, sys

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, '数据')
OUT = os.path.join(ROOT, '结果')

# 规则目录：编号、类型、名称、由谁检查（和本体文档第 4 节一致）
RULES = [
    ('H1', '硬', '岗位对口且持证；验配需可独立执业', '程序'), ('H2', '硬', '员工不撞单', '程序'), ('H3', '硬', '工位不撞单', '程序'),
    ('H4', '硬', '工位类型对、不在维护期', '程序'), ('H5', '硬', '预约在班次内', '程序'), ('H6a', '硬', '全班有 60 分钟午休', '程序'),
    ('H6b', '硬', '周工时不超过门店上限', '程序'), ('H7', '硬', '关门前完成（取门店设置）', '程序'),
    ('S1', '软', '先约先得', '程序'), ('S2', '软', '成本最低（门店设置“推荐口径”：金额 = 按估算单价选最省钱的方案；权重 = 按改班/换人/改约成本数）', '程序'), ('S3', '软', '顾客时间优先；改约必须顾客同意', '店长/客服'),
    ('S4', '软', '不重复推荐顾客拒绝过的时段', '程序'), ('S5', '软', '候补的顾客先来先得', '程序'),
    ('S6', '软', '本周排不上就往后推，不设次数：顾客只要原来那个时间，就每周推到同一时间，直到排上或顾客自己取消；顾客能接受别的时间，就在他接受的范围里灵活排。下周班表还没排：客服先问顾客同不同意推到下周，排好后再告诉确切时间；下周班表已排好：先核实有空位，直接告诉顾客时间（小组假设，待企业确认）', '店长/客服'),
    ('S7', '软', '顾客说了方便的时间，只在这个时间里找；本周没有就往后找，不限几周；顾客说了具体日期（如下个月 12 号）就按那天找（小组假设，待企业确认）', '客服/系统'),
    ('S8', '软', '顺延或按偏好约到以后那周的顾客，不挤占那周已经约好的顾客，只用剩下的空位；排不上就作为缺口在那周处理（小组假设，待企业确认）', '程序'),
    ('S9', '软', '顾客说的方便时间由客服告诉智能体，智能体翻译成具体日期和时间（拿不准就问客服）；没说哪一周、几点的，先问是这周、下周还是下下周，几点；程序再核对：那天开不开门、在不在合理范围、人和工位有没有空，约不上的当场说原因并给那几天能约的时间；顾客坚持才照记', '客服智能体/系统'),
    ('W6', '流程', '顺延的顾客在以后那周真正排上之前，两周的页面都列着；顾客在哪周回话就在哪周记', '客服/店长'),
    ('W7', '流程', '改约由客服负责到底：谁接顾客电话谁记顾客的回复；顾客同意了，客服记下就先排进草稿（程序先查一次时段还空着）；店长发布前统一核对客服记下的处理（同意 / 驳回），都确认了才能发布（小组假设，待企业确认）', '客服/店长'),
    ('W8', '流程', '先联系顾客、再记顾客的回复：客服没标“已联系顾客”之前，不能记顾客选了哪个（不联系不可能知道顾客改到什么时候）；用客服助手直接说顾客回复的，确认时先记为已联系（小组假设，待企业确认）', '客服'),
    ('S11', '软', '顾客说的方便时间，程序查过能约就直接排，不用店长再确认，店长首页能看到系统排了哪一单、排到哪里：这一周的直接进草稿；以后那周的，那周预约表已导入就直接排进去，还没导入就先记下顾客的要求，导入后再排（预约表先导入才能排）。本周什么做法都不行时，交给客服问顾客哪些时间方便（小组假设，待企业确认）', '客服/系统'),
    ('S12', '软', '合并工时：初排后，顾客日期、时间、工位都不动，只换接待的人，把零散的单并给当天已上班的同岗位同事，省下的班改休息或从全班缩成半班；只有接预约岗位总工时减少才换，硬规则照样检查；门店设置“合并工时”填“否”可关掉（小组设定）', '程序', '是'),
    ('W10', '流程', '店长可以驳回客服记下的处理：理由必填；驳回后这单回到缺口，程序重新出处理建议，驳回的那个时间不再推荐；约到以后那周的，那周的那一单先撤掉（小组假设，待企业确认）', '店长/客服'),
    ('W9', '流程', '加急插单：店长说有一单加急，程序在这一周里找最早能插进去的时间（不动别人的预约、今天的话至少留半小时），店长确认后写进草稿，客服再告诉顾客时间（小组设定）', '店长/客服'),
    ('W1', '流程/权限', '只有店长能发布', '后端'), ('W2', '流程', '客服负责通知与记录', '客服'), ('W3', '流程', '员工改班需本人同意', '店长'),
    ('W4', '流程/权限', 'AI 不能直接改班表/发布/发消息', '后端/前端'), ('W5', '流程', '发布闸门：结果落在这一周的单（缺口、等顾客选这周时间的、排进这周但还没告诉顾客确切时间的）都处理完才能发布；改到下周或以后的单不挡这一周发布', '程序/店长'),
    ('D1', '数据', '缺信息不猜（预约时长按项目口径补并标注）', 'AI/程序'), ('D2', '数据', '模拟数据标注', '全员'), ('D3', '数据', '全程留痕', '程序'),
    ('D4', '数据', '密钥/个人信息不泄露', '全员'), ('D5', '数据', '模拟数据里“今天”指正在排的那一周的周一（不看电脑上的真实日期）', '程序/智能体'), ('I1', '完整性', '同店隔离', '后端'), ('I2', '完整性', '已发布版本只读', '程序'),
    ('I3', '完整性', '方案来源二选一', '程序'), ('I4', '完整性', '唯一性', '程序'), ('A1', 'AI 边界', '只解析/解释/起草', '全员'),
    ('A2', 'AI 边界', '编号护栏', '程序'),
    ('A3', 'AI 边界', '客服智能体只整理、查询、提醒：每一条记录都要客服点确认才写入；回答里的编号、日期、时间查不到依据的不显示；“记没记下、排到哪里、下一位联系谁”由程序说', '程序'),
]
CHECK_CODE = {'H1': 'H1', 'H2': 'H2', 'H3': 'H3', 'H4': 'H4', 'H5': 'H5', 'H6 全班': 'H6a', 'H6 周工时': 'H6b', 'H7': 'H7', '先约先得': 'S1'}


def _read_json(p, dflt):
    try:
        with open(p, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return dflt


def _read_csv(p):
    if not os.path.exists(p):
        return []
    with open(p, encoding='utf-8-sig', newline='') as f:
        return list(csv.DictReader(f))


def _write(folder, name, header, rows):
    with open(os.path.join(folder, name), 'w', encoding='utf-8-sig', newline='') as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)
    return len(rows)


def export(ds):
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    import paiban as P
    S = P.load_store(ds)
    res = os.path.join(OUT, ds)
    st = _read_json(os.path.join(res, 'state.json'), None)
    if not st:
        return None
    cur = st['cur']
    cfg = S.get('settings') or P.store_settings(ds)
    base = ds[:3]
    week = S['days'][0] if S['days'] else ''
    ver = 'V%d' % st['ver']
    folder = os.path.join(res, '本体表')
    os.makedirs(folder, exist_ok=True)
    agent = _read_json(os.path.join(res, '智能体.json'), {})
    sent = _read_json(os.path.join(res, '通知进度.json'), {})
    src = _read_json(os.path.join(DATA, ds, '来源.json'), {})
    n = {}

    # O01 门店（门店设置表里这家店的一行）
    n['门店'] = _write(folder, 'O01_门店.csv', ['门店编号', '名称', '地区', '平日开门', '平日关门', '周六关门', '周工时上限', '改班成本', '换人成本', '改约成本', '状态'],
                     [[base, cfg['name'], cfg['area'], P.hm(cfg['open']), P.hm(cfg['close']), P.hm(cfg['satClose']), '%g' % cfg['weekCap'],
                       '%g' % cfg['cost']['shift'], '%g' % cfg['cost']['move'], '%g' % cfg['cost']['rebook'], '营业']])
    # O02 员工
    hours = {e['id']: P.hours_cur(S, cur, e['id']) for e in S['staff']}
    n['员工'] = _write(folder, 'O02_员工.csv', ['员工编号', '门店编号', '岗位', '可独立执业', '可上班日', '周工时上限', '本周工时', '状态'],
                     [[e['id'], base, e['role'], '是' if e['cert'] else '否', '、'.join(P.WD[i] for i in sorted(e['avail'])), '%g' % P.WEEK_CAP, P.fmt_h(hours[e['id']]), '在职']
                      for e in S['staff']])
    # O03 班次
    rows = []
    for d in S['days']:
        for e in S['staff']:
            k = cur['s'].get(d, {}).get(e['id'], '休息')
            rg = P.shift_range(S, d, k) if k not in ('休息', '请假') else None
            rows.append(['%s-%s' % (e['id'], d), e['id'], d, k, P.hm(rg[0]) if rg else '', P.hm(rg[1]) if rg else '', '已排' if rg else k])
    n['班次'] = _write(folder, 'O03_班次.csv', ['班次编号', '员工编号', '日期', '班次类型', '开始时间', '结束时间', '状态'], rows)
    # O04 工位
    n['工位'] = _write(folder, 'O04_工位.csv', ['工位编号', '门店编号', '类型', '状态', '维护开始', '维护结束'],
                     [[w['id'], base, w['type'], '可用' if w['ok'] else '维护中', w['mS'], w['mE']] for w in S['rooms']])
    # O05 项目
    n['项目'] = _write(folder, 'O05_项目.csv', ['项目编号', '名称', '标准时长', '准备时间', '所需岗位', '所需工位'],
                     [[k, k, v['dur'], v['prep'], v['role'], v['room']] for k, v in S['proj'].items()])
    # O06 预约
    raw = {a['id']: a for a in S['appts']}
    n['预约'] = _write(folder, 'O06_预约.csv', ['预约编号', '门店编号', '顾客编号', '项目编号', '日期', '开始时间', '时长', '时长来源', '所需岗位', '所需工位', '登记时间', '状态', '来源文件编号', '上周顺延来源'],
                     [[a['id'], base, a['c'], a['proj'], a['date'], a['t'], (raw.get(a['id']) or {}).get('dur', ''), '导入表' if (raw.get(a['id']) or {}).get('durGiven', True) else '按项目口径补',
                       a['role'], a['room'], a['reg'], a['res'], src.get('sha', ''), P.carry_label(a) if hasattr(P, 'carry_label') else ''] for a in cur['a']])
    # O07 排班版本
    props = agent.get('proposals', [])
    decs = lambda vid: '、'.join('D-%s' % p['id'] for p in props if p.get('ver') == vid and p['status'] in ('done', 'failed'))
    rows = [['%s-V%s' % (ds, k), base, week, '已发布', ('%s-V%d' % (ds, int(k) - 1)) if int(k) > 1 else '', '店长', v.get('t', ''), decs('%s-V%s' % (ds, k)), v.get('notes', '')]
            for k, v in sorted(st.get('VERS', {}).items(), key=lambda x: int(x[0]))]
    if not st['published'] or st['dirty']:
        rows.append(['%s-%s' % (ds, ver), base, week, '草稿', ('%s-V%d' % (ds, st['pubVer'])) if st['pubVer'] else '', '', '', decs('%s-%s' % (ds, ver)), '；'.join(st.get('NOTES', []))])
    n['排班版本'] = _write(folder, 'O07_排班版本.csv', ['版本编号', '门店编号', '周起始日', '状态', '上一版本编号', '发布人', '发布时间', '包含的决策', '改动说明'], rows)
    # O08 排班明细（当前版本）
    rows = []
    for a in cur['a']:
        if a['p'] and a['res'] in ('已分配', '待顾客确认'):
            s0, e0 = P.span(a)
            rows.append(['%s-%s' % (ver, a['id']), '%s-%s' % (ds, ver), a['id'], a['p'], a['w'], '%s %s' % (a['date'], P.hm(s0)), '%s %s' % (a['date'], P.hm(e0)), a['res']])
    n['排班明细'] = _write(folder, 'O08_排班明细.csv', ['明细编号', '版本编号', '预约编号', '员工编号', '工位编号', '计划开始', '计划结束', '状态'], rows)
    # O09 缺口（还没处理的 + 候补 + 已取消的都列出，带处理结果）
    rows = []
    for a in cur['a']:
        if a['res'] in ('缺口', '候补', '已取消', '已顺延') or a.get('declined') or a.get('nextDeclined'):
            rows.append(['G-%s' % a['id'], '%s-%s' % (ds, ver), a['id'], P.why_txt(a.get('why', '')) if a.get('why') else '', a['res'],
                         '是' if a['res'] != '缺口' else '否', '、'.join(x.replace('|', ' ') for x in a.get('declined') or [])])
    n['缺口'] = _write(folder, 'O09_缺口.csv', ['缺口编号', '版本编号', '预约编号', '原因', '当前状态', '是否已处理', '顾客拒绝过的时段'], rows)
    # O10 临时变动 + O11 变动影响
    evs = list(st.get('events', []))
    if st.get('pending'):
        pd = st['pending']
        evs.append({'id': 'EV%02d' % (len(evs) + 1), 'label': pd['label'], 'ev': pd.get('ev'), 'time': pd.get('time', ''), 'affected': pd.get('affected', []), 'choice': '待店长选', 'cost': ''})
    n['临时变动'] = _write(folder, 'O10_临时变动.csv', ['变动编号', '门店编号', '变动类型', '内容', '录入时间', '店长选的方案', '成本'],
                       [[e['id'], base, (e.get('ev') or {}).get('type', ''), e['label'], e.get('time', ''), e.get('choice', ''), e.get('cost', '')] for e in evs])
    n['变动影响'] = _write(folder, 'O11_变动影响.csv', ['变动编号', '预约编号', '影响类型'],
                       [[e['id'], x, '需要重新安排'] for e in evs for x in e.get('affected', [])])
    # O12 候选方案（智能体提交的待确认建议；店长手动处理的不在这里）
    props = agent.get('proposals', [])
    kind = {'resolve': '处理缺口', 'apply': '临时变动方案', 'publish': '发布', 'reimport': '重新导入', 'reject': '驳回客服记下的处理', 'urgent': '加急插单', 'review': '核对客服记下的处理'}
    stat = {'open': '待确认', 'done': '已采纳', 'rejected': '未采纳', 'stale': '已过期', 'failed': '执行失败'}
    n['候选方案'] = _write(folder, 'O12_候选方案.csv', ['方案编号', '运行编号', '方案类型', '缺口/预约编号', '变动', '内容', '是否推荐', '状态', '提出方', '理由', '创建时间'],
                       [[p['id'], p.get('run', ''), kind.get(p['kind'], p['kind']), p.get('appointment', ''), p.get('label', ''),
                         ('这单不接' if p.get('choice') == 'skip' else p.get('text') or p.get('content') or ''), '是' if p.get('rec') else '',
                         stat.get(p['status'], p['status']), '智能体（%s）' % p.get('by', ''), p.get('why', ''), p.get('time', '')] for p in props])
    # O13 人工决策（决策记录 + 智能体建议的采纳情况）
    rows = [['D-%s' % p['id'], p['id'], '采纳' if p['status'] in ('done', 'failed') else '不采纳', p.get('done', ''), p.get('decidedAt', ''), p.get('ver', '') if p['status'] != 'rejected' else '', p.get('result', '')]
            for p in props if p['status'] in ('done', 'rejected', 'failed')]
    for k, r in enumerate(_read_csv(os.path.join(res, '决策记录.csv'))):
        rows.append(['L-%03d' % (k + 1), '', r.get('环节', ''), '', r.get('时间', ''), '', r.get('内容', '')])
    n['人工决策'] = _write(folder, 'O13_人工决策.csv', ['决策编号', '方案编号', '动作', '选项', '决策时间', '写入版本', '内容'], rows)
    # O14 用户（课程项目只有两个角色，没有个人账号）
    n['用户'] = _write(folder, 'O14_用户.csv', ['用户编号', '门店编号', '角色', '能做什么'],
                     [['%s-店长' % base, base, '店长', '处理缺口、选方案、发布'], ['%s-客服' % base, base, '客服', '接顾客电话、发改约通知、记录顾客选了哪个时段（记下就排进草稿）']])
    # O15 规则 + O16 规则检查
    n['规则'] = _write(folder, 'O15_规则.csv', ['规则编号', '规则类型', '名称', '由谁检查', '是否启用'], [list(r) + ['是'] for r in RULES])
    checks, _ = P.check(S, cur)
    rows = []
    for c in checks:
        code = next((v for k, v in CHECK_CODE.items() if c['rule'].startswith(k)), '')
        rows.append(['%s-%s' % (ver, code), '%s-%s' % (ds, ver), code, c['rule'], '通过' if c['ok'] else '不通过', '；'.join(c['items'][:6])])
    rows.append(['%s-W5' % ver, '%s-%s' % (ds, ver), 'W5', '发布闸门', '可以发布' if not any(a['res'] in ('缺口', '待顾客确认') for a in cur['a']) else '不能发布',
                 '缺口 %d，等顾客选这周时间的 %d；改到以后那周的不挡发布' % (sum(a['res'] == '缺口' for a in cur['a']), sum(a['res'] == '待顾客确认' for a in cur['a']))])
    n['规则检查'] = _write(folder, 'O16_规则检查.csv', ['检查编号', '版本编号', '规则编号', '规则', '结果', '证据'], rows)
    # O17 改约通知（等回复的 + 已回复的历史）
    allnotes = [(r, True) for r in st.get('noticeLog', [])] + [(r, False) for r in st.get('rebook', [])]
    seq = {}
    for r, _ in allnotes:
        seq.setdefault(r['id'], []).append(r)

    def plan_of(r):
        """这条通知是哪条“候选方案”被店长采纳后产生的：同一张预约，第 k 条通知对应第 k 条采纳的改约方案。"""
        c = [p for p in props if p['kind'] == 'resolve' and p.get('appointment') == r['id'] and p['status'] == 'done'
             and str(p.get('done', '')).startswith(('r', 'back'))]
        k = next(i for i, x in enumerate(seq[r['id']]) if x is r)
        if len(c) == len(seq[r['id']]):
            return c[k]['id']
        c = [p for p in c if p.get('decidedAt', '')[:16] <= (r.get('created') or '9')[:16]]
        return c[-1]['id'] if c else ''

    def notice_row(r, done):
        opts = r.get('opts') or [r.get('to')]
        k = next(i for i, x in enumerate(seq[r['id']]) if x is r) + 1
        return ['N-%s-%d' % (r['id'], k), plan_of(r), ('%s-V%s' % (ds, r['ver'])) if r.get('ver') else '', r['id'], r.get('c', ''), r.get('from', '').replace('|', ' '), '；'.join('%d. %s' % (j + 1, x.replace('|', ' ')) for j, x in enumerate(opts)),
                {'back': '候补转正', 'next': '顺延下周'}.get(r.get('kind'), '改约'), (r.get('sent') if done else (sent.get(r['id']) or {}).get('sent', '')) or '',
                '客服', r.get('replyText', '') if done else '未回复', r.get('replied', '') if done else '', r.get('created', '')]
    rows = [notice_row(r, d) for r, d in allnotes]
    n['改约通知'] = _write(folder, 'O17_改约通知.csv', ['通知编号', '方案编号', '版本编号', '预约编号', '顾客编号', '原时段', '可选时段', '类型', '发送时间', '发送人', '回复', '回复时间', '创建时间'], rows)
    # O18 预约表来源
    n['预约表来源'] = _write(folder, 'O18_预约表来源.csv', ['文件编号', '门店编号', '文件名', '周起始日', '内容指纹', '行数', '状态', '导入时间', '导入方式'],
                        [[src.get('sha', ''), base, src.get('file', ''), week, src.get('sha', ''), len(S['appts']), '已读取', src.get('time', ''), src.get('source', '')]] if src else
                        [['内置示例', base, '数据/%s/预约明细.csv' % ds, week, '', len(S['appts']), '已读取', '', '课程内置的模拟数据']])
    # O19 智能体运行记录
    rows = []
    for r in agent.get('runs', []):
        guard = [x for x in r.get('steps', []) if x.get('kind') == 'guard']
        rows.append([r['id'], r.get('source', ''), base, week, r.get('trigger', ''), r.get('mode', ''), r.get('provider', ''), r.get('start', ''), r.get('end', ''), len(r.get('steps', [])),
                     len(guard), '；'.join(x.get('detail', '') for x in guard)[:300], r.get('final', '')])
    n['智能体运行记录'] = _write(folder, 'O19_智能体运行记录.csv', ['运行编号', '读取的文件编号', '门店编号', '周起始日', '触发方式', '模式', '大模型', '开始时间', '结束时间', '步骤数', '护栏拦下次数', '拦下的内容', '结论'], rows)

    with open(os.path.join(folder, '说明.txt'), 'w', encoding='utf-8') as f:
        f.write('本体表（第 11 组 · 全部为模拟数据）\n'
                '本体里的 19 个对象，每个对象一张表，表头就是本体的中文属性名。\n'
                '程序每次改动后自动重新生成，不要手改这里的表（要改的话改 数据/ 下的源表，或在系统里操作）。\n'
                '门店的营业时间、周六关门、周工时上限、成本口径在 数据/门店设置.csv，一家店一行。\n\n' +
                '\n'.join('%s：%d 行' % (k, v) for k, v in n.items()) + '\n')
    return n


if __name__ == '__main__':
    if len(sys.argv) < 2:
        print('用法：python3 ontology_tables.py S01-20261123')
        sys.exit(1)
    r = export(sys.argv[1])
    print('已导出：' + ('，'.join('%s %d 行' % kv for kv in r.items()) if r else '这一周还没排班'))

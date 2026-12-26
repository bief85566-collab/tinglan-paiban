#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""听澜排班 · 12 月测试版 · 自动测试（T9–T25）

怎么跑：双击「运行十二月自动测试.command」，或  python3 tests/十二月自动测试.py
做了什么：
  1. 在临时文件夹里，从「演示初始数据」起一个全新的系统（不碰你的 数据 / 结果 / 预约表收件箱）。
  2. 不接 DeepSeek，按固定流程跑，所以每次结果一样。
  3. 像店长、客服在网页上点按钮一样，一个个调用网页接口（和浏览器发的请求一模一样）。
  4. 每一项都“独立复算”：不拿系统自己的结论当答案，而是用原始数据自己算一遍再比；能做反例的都做反例。
  5. 报告写到 ../测试记录/自动测试报告_<时间>.md，下载的文件、看板数据等原始证据放在 ../测试记录/自动测试证据_<时间>/。
"""
import base64, csv, datetime as dt, hashlib, io, json, os, re, shutil, socket, subprocess, sys, tempfile, time
import urllib.error, urllib.request
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]          # 程序/
OUT_DIR = (SRC.parent if SRC.name == '程序' else SRC) / '测试记录'     # 测试版：放在最外层；仓库里：放在仓库里（.gitignore 已忽略）
STAMP = dt.datetime.now().strftime('%Y%m%d_%H%M')
EVID = OUT_DIR / ('自动测试证据_' + STAMP)
W = '2026-11-09'                                    # 测试用的这一周
DS = 'S01-20261109'
GAPS = 3                                            # 这一周演示数据的缺口数（12-18 起：2 个改约 + 1 个顺延；之前是 11 个）
RESULTS = []
QUIET = False          # 自检时不逐项打印（那是故意改坏的系统，打出来的 ❌ 容易看混）


# ------------------------------------------------------------------ 起一个临时系统
class Sys:
    def __init__(self, strict=None, mutate=None):
        self.tmp = Path(tempfile.mkdtemp(prefix='tinglan_e2e_'))
        self.prog, self.inbox = self.tmp / '程序', self.tmp / '预约表收件箱'
        ign = shutil.ignore_patterns('演示重置备份', '__pycache__', '数据', '结果', '版本档案', '截图', '运行记录')
        shutil.copytree(SRC, self.prog, ignore=ign)
        for d in ('数据', '结果', '运行记录'):
            (self.prog / d).mkdir()
        for s in ('S01', 'S02', 'S03'):
            shutil.copytree(SRC / '演示初始数据' / s, self.prog / '数据' / s)
        for f in ('门店设置.csv', '公众假期.csv'):
            shutil.copy2(SRC / '演示初始数据' / f, self.prog / '数据' / f)
        shutil.copytree(SRC / '演示初始数据' / '预约表收件箱', self.inbox)
        if mutate:
            mutate(self.prog)          # 自检：在临时副本里故意改坏一处（不碰你的程序）
        s = socket.socket(); s.bind(('127.0.0.1', 0)); self.port = s.getsockname()[1]; s.close()
        env = {k: v for k, v in os.environ.items() if k not in ('DEEPSEEK_API_KEY', 'DASHSCOPE_API_KEY', 'ARK_API_KEY', 'PAIBAN_LLM_API_KEY', 'PAIBAN_STRICT_STORE')}
        env.update(PAIBAN_INBOX=str(self.inbox), PAIBAN_LOGIN_CODE='11')
        if strict is False:
            env['PAIBAN_STRICT_STORE'] = '0'      # 专门关掉同店隔离（对照用）
        self.log = open(self.tmp / '服务日志.txt', 'w')
        self.p = subprocess.Popen([sys.executable, 'web/app.py', '--port', str(self.port)], cwd=self.prog, env=env,
                                  stdout=self.log, stderr=subprocess.STDOUT)
        for _ in range(100):
            try:
                urllib.request.urlopen('http://127.0.0.1:%d/api/health' % self.port, timeout=2); break
            except Exception:
                time.sleep(0.2)

    def req(self, path, body=None, tok=None, raw=False):
        r = urllib.request.Request('http://127.0.0.1:%d%s' % (self.port, urllib.parse.quote(path, safe='/?=&%')),
                                   data=json.dumps(body).encode() if body is not None else None,
                                   headers={'Content-Type': 'application/json', **({'Authorization': 'Bearer ' + tok} if tok else {})})
        try:
            resp = urllib.request.urlopen(r, timeout=180); x = resp.read()
            return (resp.status, x, dict(resp.headers)) if raw else json.loads(x)
        except urllib.error.HTTPError as e:
            x = e.read()
            if raw:
                return (e.code, x, dict(e.headers))
            try:
                d = json.loads(x)
            except Exception:
                d = {'ok': False, 'error': x.decode('utf-8', 'replace')}
            d['_http'] = e.code
            return d

    def login(self, role, store):
        return self.req('/api/login', {'role': role, 'store': store, 'code': '11'}).get('token')

    def agent(self, tok, store, week):
        return self.req('/api/agent?store=%s&week=%s' % (store, week), tok=tok).get('data') or {}

    def run_agent(self, tok, store, week, trigger='auto', text=''):
        r = self.req('/api/agent/run', {'store': store, 'week': week, 'trigger': trigger, 'text': text}, tok)
        a = {}
        for i in range(240):
            time.sleep(0.5)
            a = self.agent(tok, store, week)
            if not a.get('running') and i > 1:
                break
        return r, a

    def overview(self, tok, ds=DS):
        return self.req('/api/overview?store=' + ds, tok=tok).get('data') or {}

    def stop(self):
        self.p.terminate()
        try:
            self.p.wait(timeout=10)
        except Exception:
            self.p.kill()
        self.log.close()


import urllib.parse  # noqa: E402


# ------------------------------------------------------------------ 记录结果
def record(tid, title, how, expect, actual, ok, counter='', evidence=''):
    RESULTS.append({'id': tid, 'title': title, 'how': how, 'expect': expect, 'actual': actual, 'ok': bool(ok),
                    'counter': counter, 'evidence': evidence})
    if not QUIET:
        print('%s %s  %s' % ('✅' if ok else '❌', tid, title))


def guard(tid, title, fn):
    """一项测试出错（程序报异常）也要记下来，不能让后面的测试跟着停"""
    try:
        fn()
    except Exception as e:
        import traceback
        record(tid, title, '（测试运行中出错）', '—', '程序报错：%s\n%s' % (e, traceback.format_exc()[-600:]), False)


def save(name, data):
    EVID.mkdir(parents=True, exist_ok=True)
    p = EVID / name
    if isinstance(data, (bytes, bytearray)):
        p.write_bytes(data)
    elif isinstance(data, str):
        p.write_text(data, encoding='utf-8')
    else:
        p.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding='utf-8')
    return '测试记录/%s/%s' % (EVID.name, name)


def csv_rows(b):
    return list(csv.DictReader(io.StringIO(b.decode('utf-8-sig'))))


def read_inbox_rows(sysobj, path):
    """用系统自己的导入程序把 xlsx 读成行（只用来造测试数据）"""
    sys.path.insert(0, str(sysobj.prog / 'web'))
    import importer
    projects = {r['项目']: {'dur': r['标准时长分钟'], 'role': r['所需岗位'], 'room': r['所需工位']}
                for r in csv.DictReader(open(sysobj.prog / '数据' / 'S01' / '项目口径.csv', encoding='utf-8-sig'))}
    res = importer.parse_file(path.read_bytes(), path.name, projects)
    return res['rows']


def to_csv_bytes(rows, cols=('预约编号', '日期', '开始时间', '项目', '预计时长分钟', '所需岗位', '所需工位', '登记时间', '顾客编号')):
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=list(cols), extrasaction='ignore')
    w.writeheader(); w.writerows(rows)
    return buf.getvalue().encode('utf-8-sig')


def b64(b):
    return base64.b64encode(b).decode()


def wd(d):
    return '周' + '一二三四五六日'[dt.date.fromisoformat(d).weekday()]


# ------------------------------------------------------------------ 主流程（给后面的测试准备数据）
def main(mutate=None, only=None):
    if not QUIET:
        print('起临时系统（演示初始状态，不接 DeepSeek）……')
    X = Sys(mutate=mutate)
    ctx = {}
    try:
        M = X.login('manager', 'S01')
        S = X.login('staff', 'S01')
        ctx.update(M=M, S=S)
        _, a0 = X.run_agent(M, 'S01', W)                    # 店长打开 11-09 这一周：智能体读表、排班、出建议
        ctx['kpi0'] = a0.get('kpi') or {}
        ctx['a0'] = a0
        guard('T27', 'AI 不可用（不接大模型）时，系统照样能读表、排班、出建议', lambda: t27(X, ctx))
        ctx['metrics_before'] = X.req('/api/metrics?store=S01', tok=M).get('data') or {}
        ctx['decide'] = X.req('/api/agent/decide_all', {'store': 'S01', 'week': W}, M)   # 一键采纳
        ctx['ov1'] = X.overview(M)

        guard('T12', '人工闸门指标：店长操作次数、AI 采纳率', lambda: t12(X, ctx))
        guard('T20', '客服登录能看到要联系的顾客', lambda: t20(X, ctx))
        guard('T16', '改约通知的文字写得对', lambda: t16(X, ctx))
        guard('T17', '没联系顾客不能记回复、没处理完不能发布；处理完才能发布', lambda: t17_part1(X, ctx))
        guard('T21', '客服记下顾客回复，这单就按顾客选的时间排上', lambda: t21(X, ctx))
        guard('T22', '店长驳回 → 退回客服重新记 → 店长再核对', lambda: t22(X, ctx))
        guard('T17', '（续）全部处理完后发布 V1', lambda: t17_part2(X, ctx))
        guard('T29', '确认、发布之后，智能体补一句结论并结束这件事（不再挂着旧的“等你确认”）', lambda: t29(X, ctx))
        guard('T1', '主流程跑通（一次干净的完整链路，留痕齐全）', lambda: t1(X, ctx))
        guard('T18', '三个 CSV 都能下载，Excel 打开不乱码', lambda: t18(X, ctx))
        guard('T19', '下载的内容和页面上的一致', lambda: t19(X, ctx))
        guard('T9', '看板数字和班表对得上', lambda: t9(X, ctx))
        guard('T10', '看板成本算式对得上（自己从工资和参数重算）', lambda: t10(X, ctx))
        guard('T11', '看板三种风险情景', lambda: t11(X, ctx))
        guard('T13', '导入页面：正常表 → 预览 → 确认导入 → 留导入记录', lambda: t13(X, ctx))
        guard('T14', '导入页面：坏表在预览时就被拒收，一条都不写', lambda: t14(X, ctx))
        guard('T15', '导入页面：同一周导入新版本 → 替换并保留旧版', lambda: t15(X, ctx))
        guard('T23', '多门店：S02 排班不影响 S01', lambda: t23(X, ctx))
        guard('T24', '多门店：默认设置下，S01 登录不能操作 S02（同店隔离）', lambda: t24_default(X, ctx))
        guard('T26', '缺信息时反问、不乱猜（不接大模型，按固定流程）', lambda: t26(X, ctx))
        guard('T28', '违规表：删掉一单的项目 → 这一周仍在周列表里、整周暂停并写明哪一行；改好后自动重排', lambda: t28(X, ctx))
        guard('T25', '“恢复演示初始状态”不碰收件箱里的表', lambda: t25(X, ctx))
    finally:
        X.stop()
    if only:
        return
    if not QUIET:
        print('起第二个临时系统（专门测 T3：只清空 A0001 的时长）……')
    Z = Sys()
    try:
        guard('T3', '数据缺失：只清空 A0001 的时长 → 照常排、黄色提示、店长核对后变绿、决策记录两行', lambda: t3(Z))
    finally:
        Z.stop()
    if not QUIET:
        print('起第三个临时系统（专门关掉同店隔离 PAIBAN_STRICT_STORE=0，做对照）……')
    Y = Sys(strict=False)
    try:
        guard('T24b', '多门店（对照）：关掉同店隔离后，就能跨店操作——说明拦住跨店的确实是这个开关', lambda: t24_strict(Y))
    finally:
        Y.stop()


def _edit(path, old, new):
    s = path.read_text(encoding='utf-8')
    assert s.count(old) == 1, '自检改坏失败：找不到要改的那一句（%s）' % old[:40]
    path.write_text(s.replace(old, new), encoding='utf-8')


MUTANTS = [
    ('坏法 1：看板单价公式里，客服打电话的时间算成了两倍', 'T10',
     lambda prog: _edit(prog / 'paiban.py', "('客服沟通', 'base', _H / 60, ['call_min', 'cso_wage'], []),\n        ('爽约造成的时段损失', 'risk', 1, ['noshow_uplift', 'slot_value', '1-refill'], []),\n        ('顾客流失风险', 'risk', 1, ['churn_rebook'",
                        "('客服沟通', 'base', _H / 30, ['call_min', 'cso_wage'], []),\n        ('爽约造成的时段损失', 'risk', 1, ['noshow_uplift', 'slot_value', '1-refill'], []),\n        ('顾客流失风险', 'risk', 1, ['churn_rebook'")),
    ('坏法 2：去掉“客服记录没核对就不能发布”这道闸门', 'T22',
     lambda prog: _edit(prog / 'web' / 'app.py', "    left = _safe(lambda: unacked_records(store), [])\n    if left:", "    left = _safe(lambda: unacked_records(store), [])\n    if False:")),
    ('坏法 3：“恢复演示初始状态”改回会把收件箱换成演示样表的旧逻辑', 'T25',
     lambda prog: _edit(prog / 'web' / 'app.py', "    for s in BASE_STORES:\n        (INBOX / s).mkdir(parents=True, exist_ok=True)\n    (ROOT / \"结果\").mkdir(exist_ok=True)",
                        "    shutil.rmtree(INBOX, ignore_errors=True)\n    shutil.copytree(DEMO_INIT / \"预约表收件箱\", INBOX)\n    (ROOT / \"结果\").mkdir(exist_ok=True)")),
    ('坏法 4：去掉“信息不全就先问店长”这一步（让它直接拿不全的信息去算）', 'T26',
     lambda prog: _edit(prog / 'web' / 'agent.py', "    if it.get(\"missing\"):\n        judge, quick = A._judge_missing(ctx.ds, it)",
                        "    if False:\n        judge, quick = A._judge_missing(ctx.ds, it)")),
]
SELF = []


def self_check():
    """故意把系统改坏一处，跑一遍测试，看对应的那项是不是变成“不通过”——证明测试真的在测"""
    global RESULTS, QUIET
    keep = RESULTS
    QUIET = True
    print('\n—— 自检：下面每次都故意把临时副本里的程序改坏一处，看测试能不能抓到 ——')
    for name, tid, fn in MUTANTS:
        RESULTS = []
        print('【自检】%s → 应该由 %s 抓到' % (name, tid))
        main(mutate=fn, only=True)
        hit = next((r for r in RESULTS if r['id'] == tid), None)
        caught = bool(hit) and not hit['ok']
        SELF.append({'name': name, 'tid': tid, 'caught': caught, 'detail': (hit or {}).get('actual', '（这项没跑到）')})
        print('  → %s' % ('抓到了 ✅' if caught else '没抓到 ❌'))
    RESULTS = keep
    QUIET = False


# ------------------------------------------------------------------ 各项测试
def t12(X, ctx):
    mb = (ctx['metrics_before'].get('weeks') or [{}])[0].get('manager', {})
    d = ctx['decide']
    m = X.req('/api/metrics?store=S01', tok=ctx['M'])['data']
    mg = m['weeks'][0]['manager']
    ctx['metrics_after_decide'] = m
    log_rows = [r for r in csv_rows((X.prog / '结果' / DS / '决策记录.csv').read_bytes()) if '采纳' in r.get('内容', '') or r.get('环节') in ('缺口处理', '店长确认')]
    ok = (mb.get('gateClicks', 0) == 0 and d.get('accepted') == GAPS and mg['gateItems'] == GAPS and mg['gateClicks'] == 1
          and mg['aiAdopted'] == GAPS and abs(mg['adoptRate'] - 1.0) < 1e-9)
    record('T12', '人工闸门指标：店长操作次数、AI 采纳率',
           '1）店长打开 11-09 这周，智能体出了 3 条缺口建议；先看一次看板。2）店长点“一键采纳全部推荐”。3）再看看板。',
           '采纳前：店长操作 0 次。点一次“一键采纳” 3 件后：处理件数 3、操作次数 1（一键算一次）、AI 建议采纳 3 条、采纳率 100%。',
           '采纳前：操作 %s 次。一键采纳返回：采纳了 %s 条（%s）。采纳后看板：处理件数 %s、操作次数 %s、AI 采纳 %s 条、改选 %s、驳回 %s、采纳率 %.0f%%。决策记录里和采纳相关的行：%d 行。'
           % (mb.get('gateClicks', 0), d.get('accepted'), '、'.join(d.get('appointments') or []), mg['gateItems'], mg['gateClicks'],
              mg['aiAdopted'], mg['aiSwitched'], mg['aiRejected'], mg['adoptRate'] * 100, len(log_rows)),
           ok, '反例：采纳之前看板的操作次数是 0，采纳之后才变成 1——说明这个数确实是按店长的实际操作记的，不是写死的。',
           save('T12_看板_采纳后.json', mg))


def t20(X, ctx):
    d = X.req('/api/desk?store=' + DS, tok=ctx['S'])['data']
    contact = d['todo']['contact']
    notices = ctx['ov1']['notices']
    nid = [n['id'] for n in notices]
    staff_metrics = X.req('/api/metrics?store=S01', tok=ctx['S'])
    ok = sorted(contact) == sorted(nid) and len(contact) == GAPS and staff_metrics.get('_http') == 403
    record('T20', '客服登录能看到要联系的顾客',
           '用客服身份登录 S01，打开客服工作台；同时用店长身份看这一周要发的改约通知。另外让客服去打开经营看板。',
           '客服“要联系”的名单 = 店长那边待发的改约通知名单（采纳了 3 条建议，就是 3 个人）；客服打不开经营看板（只有店长能看）。',
           '客服要联系 %d 人：%s。店长那边待发通知 %d 条：%s。两边一致：%s。客服打开经营看板 → HTTP %s：%s'
           % (len(contact), '、'.join(contact), len(nid), '、'.join(nid), '是' if sorted(contact) == sorted(nid) else '否',
              staff_metrics.get('_http'), staff_metrics.get('error', '')),
           ok, '反例：客服去开经营看板被拒（403），说明身份权限确实在起作用。', save('T20_客服工作台.json', d))


def fmt_slot(s):
    d, t = s.split('|')
    return '%s %s %s' % (wd(d), d[5:], t)


def t16(X, ctx):
    notices = ctx['ov1']['notices']
    appts = {a['id']: a for a in ctx['ov1']['appointments']}
    bad, lines = [], []
    for n in notices:
        d0, t0 = n['from'].split('|')
        want = ['%s %s %s' % (wd(d0), d0[5:], t0), n['proj']] + [fmt_slot(o) for o in (n.get('opts') or [])]
        miss = [w for w in want if w not in n['text']]
        if miss:
            bad.append('%s 缺：%s' % (n['id'], '、'.join(miss)))
        lines.append('%s（顾客 %s）：%s' % (n['id'], n['c'], n['text'][:90] + ('…' if len(n['text']) > 90 else '')))
    ok = not bad and len(notices) == GAPS
    n0 = notices[0]
    record('T16', '改约通知的文字写得对',
           '取出这一周 3 条改约通知。对每一条，用它背后的数据（原预约时间、项目、给顾客的几个可选时段）自己拼出应该出现的字样，再去通知文字里找。',
           '每条通知都写了：原来约的星期 + 日期 + 时间、项目名称、给顾客的每一个可选时段（星期 + 日期 + 时间段）。',
           '3 条里有问题的：%s。\n例：%s 原约 %s（%s），通知原文：“%s”'
           % ('无' if not bad else '；'.join(bad), n0['id'], n0['from'].replace('|', ' '), n0['proj'], n0['text']),
           ok, '这项检查是拿数据去对文字：如果通知里把时段写错（比如写成别的日期），对应的字样就找不到，会直接列在“有问题的”里。',
           save('T16_改约通知原文.txt', '\n'.join(lines)))


def t17_part1(X, ctx):
    M, S = ctx['M'], ctx['S']
    pub = X.req('/api/publish', {'store': DS, 'confirm': True}, M)
    first = ctx['ov1']['notices'][0]['id']
    early = X.req('/api/reply', {'store': DS, 'id': first, 'answer': '1'}, S)
    ok = (not pub.get('ok')) and (not early.get('ok'))
    ctx['t17a'] = '还没联系顾客时去发布 → %s：%s\n没点“已联系顾客”就记 %s 的回复 → %s：%s' % (
        '发布成功（不对）' if pub.get('ok') else '被拦下', (pub.get('error') or pub.get('output') or '')[:160],
        first, '记上了（不对）' if early.get('ok') else '被拦下', (early.get('error') or '')[:120])
    ctx['t17a_ok'] = ok


def t21(X, ctx):
    M, S = ctx['M'], ctx['S']
    notices = ctx['ov1']['notices']
    done, moved, errs = [], [], []
    for n in notices:
        s1 = X.req('/api/notice/sent', {'store': DS, 'id': n['id']}, S)
        if not s1.get('ok'):
            errs.append('%s 标记已联系失败：%s' % (n['id'], s1.get('error')))
            continue
        ans = '1' if n.get('opts') else 'yes'
        r = X.req('/api/reply', {'store': DS, 'id': n['id'], 'answer': ans}, S)
        if not r.get('ok') and ans == '1':
            ans = 'yes'
            r = X.req('/api/reply', {'store': DS, 'id': n['id'], 'answer': ans}, S)
        if not r.get('ok'):
            errs.append('%s 记回复失败：%s' % (n['id'], r.get('error')))
            continue
        done.append(n['id'])
    ov = X.overview(M)
    ctx['ov2'] = ov
    appts = {a['id']: a for a in ov['appointments']}
    week_days = {a['date'] for a in ctx['ov1']['appointments'] if a.get('date')}   # 这一周的日期（取本周预约的日期）
    carry_file = X.prog / '结果' / '顺延清单.csv'
    carry_rows = {r.get('预约编号') or r.get('原预约编号'): r for r in csv_rows(carry_file.read_bytes())} if carry_file.exists() else {}
    for n in notices:
        if n['id'] in done and n.get('opts'):
            d1, t1 = n['opts'][0].split('|')
            a = appts.get(n['id'], {})
            if d1 in week_days:      # 本周内改约：班表里就排在顾客选的时段
                hit = a.get('date') == d1 and (a.get('occ') or '').startswith(t1.split('–')[0])
                moved.append('%s：顾客选第 1 个时段 %s → 现在排在 %s %s（%s）%s' % (
                    n['id'], fmt_slot(n['opts'][0]), a.get('date', '?')[5:], a.get('occ', '?'), a.get('res', '?'), '✓' if hit else '✗ 对不上'))
            else:                    # 顺延到下周：这一周标“已顺延”，并记进顺延清单，等下周的表导入时加进去
                hit = a.get('res') == '已顺延' and n['id'] in carry_rows
                moved.append('%s：顾客同意顺延到 %s（下周）→ 这周标“%s”，顺延清单里%s %s' % (
                    n['id'], fmt_slot(n['opts'][0]), a.get('res', '?'), '有' if n['id'] in carry_rows else '没有', '✓' if hit else '✗ 对不上'))
    bad_move = [m for m in moved if '✗' in m]
    k = ov['kpi']
    ok = not errs and not bad_move and len(done) == GAPS and k.get('pending') == 0
    ctx['first_moved'] = done[0] if done else None
    record('T21', '客服记下顾客回复，这单就按顾客选的时间排上',
           '客服对 3 位顾客逐个：先点“已联系顾客”，再记顾客的回复（有可选时段的选第 1 个；顺延的选“同意”）。然后看班表里每一单现在排在哪。',
           '3 单都能记上；本周改约的，班表里就排在顾客选的时段；顺延到下周的，这周标“已顺延”并记进顺延清单；等顾客回复的数量变成 0。',
           '记上 %d 单，出错：%s。\n%s\n现在：已排上 %s、顺延 %s、等顾客回复 %s、客服记下待店长核对 %s'
           % (len(done), '无' if not errs else '；'.join(errs), '\n'.join(moved), k.get('assigned'), k.get('carried'), k.get('pending'), k.get('deskUnacked')),
           ok, '每一单都拿“顾客选的时段”去和“班表里实际排的时间”比，对不上会标 ✗。',
           save('T21_记回复后的班表.json', [{'id': a['id'], 'date': a['date'], 'occ': a.get('occ'), 'p': a.get('p'), 'w': a.get('w'), 'res': a.get('res')} for a in ov['appointments']]))


def t22(X, ctx):
    M, S = ctx['M'], ctx['S']
    target = ctx.get('first_moved')
    pre_ack = X.req('/api/desk/ack', {'store': DS}, M)          # 先把 3 单全部核对通过：这时只差“发布”
    noreason = X.req('/api/reject', {'store': DS, 'id': target, 'reason': ''}, M)
    rj = X.req('/api/reject', {'store': DS, 'id': target, 'reason': '自动测试：顾客电话里说的时间和记的不一样'}, M)
    pub_blocked = X.req('/api/publish', {'store': DS, 'confirm': True}, M)
    d = X.req('/api/desk?store=' + DS, tok=S)['data']
    back = target in (d['todo'].get('contact') or []) or target in (d['todo'].get('reply') or [])
    s1 = X.req('/api/notice/sent', {'store': DS, 'id': target}, S)
    r1 = X.req('/api/reply', {'store': DS, 'id': target, 'answer': '1'}, S)
    if not r1.get('ok'):
        r1 = X.req('/api/reply', {'store': DS, 'id': target, 'answer': 'yes'}, S)
    pub_before_ack = X.req('/api/publish', {'store': DS, 'confirm': True}, M)   # 客服重新记下了，但店长还没再确认
    blk2 = pub_before_ack.get('error') or pub_before_ack.get('output') or ''
    ack = X.req('/api/desk/ack', {'store': DS}, M)
    blk = (pub_blocked.get('error') or pub_blocked.get('output') or '')
    others_in_msg = [i for i in re.findall(r'A\d{4}', blk) if i != target]
    ok = (pre_ack.get('ok') and (not noreason.get('ok')) and not rj.get('error') and (not pub_blocked.get('ok')) and target in blk
          and not others_in_msg and back and r1.get('ok') and (not pub_before_ack.get('ok')) and target in blk2 and '还没确认' in blk2
          and target in (ack.get('acked') or []))
    record('T22', '店长驳回 → 退回客服重新记 → 店长再核对',
           '先把 3 单客服记录全部核对通过（这时只差点“发布”）。然后店长驳回 %s：先不写理由试一次，再写理由驳回。驳回后去发布；看客服工作台；客服重新联系、重新记回复；店长再确认。' % target,
           '不写理由被拦；写了理由能驳回；驳回后发布被拦，而且拦的原因只点名 %s（其他单都已核对，不可能是它们挡的）；这单回到客服待办；客服重新记下后，店长没再确认之前发布还是被拦（理由是“客服记下的处理你还没确认”）；店长再确认的正好是 %s。' % (target, target),
           '先全部核对 → %s\n不写理由驳回 → %s：%s\n写理由驳回 → %s\n驳回后发布 → %s：%s\n客服工作台里有 %s：%s\n客服重新联系 → %s；重新记回复 → %s\n客服重新记下后、店长再确认前去发布 → %s：%s\n店长再确认 → %s（确认的是：%s）'
           % (pre_ack.get('message'), '被拦下' if not noreason.get('ok') else '驳回成功（不对）', (noreason.get('error') or '')[:60], '成功' if not rj.get('error') else '失败：' + rj['error'][:80],
              '被拦下' if not pub_blocked.get('ok') else '发布成功（不对）', (pub_blocked.get('error') or pub_blocked.get('output') or '')[:120],
              target, '有' if back else '没有', '成功' if s1.get('ok') else s1.get('error'), '成功' if r1.get('ok') else r1.get('error'),
              '被拦下' if not pub_before_ack.get('ok') else '发布成功（不对：店长还没再确认）', blk2[:150], ack.get('message'), '、'.join(ack.get('acked') or []) or '无'),
           ok, '三个反例：不写理由驳回被拦；驳回后发布被拦；客服重新记下但店长没再确认时发布被拦。整个过程在一分钟内完成，正好能检验“同一分钟里重新记的也算新记录”。', save('T22_驳回后客服工作台.json', d))


def t17_part2(X, ctx):
    M = ctx['M']
    X.req('/api/desk/ack', {'store': DS}, M)
    pub = X.req('/api/publish', {'store': DS, 'confirm': True}, M)
    ov = X.overview(M)
    ctx['ov3'] = ov
    ok = ctx.get('t17a_ok') and pub.get('ok') and ov.get('published')
    record('T17', '没联系顾客不能记回复、没处理完不能发布；处理完才能发布',
           '1）一键采纳后、客服还没联系顾客时，店长去发布；客服没点“已联系顾客”就去记回复。2）客服把 3 位顾客都联系、记下，店长全部确认后，再发布。',
           '第 1 步两件事都被拦下；第 2 步发布成功，这一周变成“已发布 V1”。',
           '%s\n全部处理完后发布 → %s；现在状态：%s（已发布：%s）'
           % (ctx.get('t17a', ''), '成功' if pub.get('ok') else '失败：' + (pub.get('error') or pub.get('output') or '')[:200], ov.get('status'), ov.get('published')),
           ok, '同一个“发布”动作，没处理完时被拦、处理完后成功——说明拦住它的确实是“还没处理完”。',
           save('T17_发布输出.txt', pub.get('output') or json.dumps(pub, ensure_ascii=False)))


def t29(X, ctx):
    a = X.agent(ctx['M'], 'S01', W)
    run = a.get('run') or {}
    said = [st.get('detail', '') for st in run.get('steps', []) if st.get('kind') == 'say']
    last = said[-1] if said else ''
    k = (ctx.get('ov3') or {}).get('kpi') or {}
    topics = a.get('topics') or []
    stale = [m['text'] for m in (a.get('chat') or []) if '等你确认' in m.get('text', '') or '还没确认' in m.get('text', '')]
    ok = (last.startswith('已发布 V') and ('%d 单里 %d 单' % (k.get('total', -1), k.get('assigned', -1))) in last
          and a.get('topic') is None and topics and '已发布' in topics[-1].get('summary', '') and not stale
          and not [p for p in a.get('proposals', []) if p.get('status') == 'open'])
    record('T29', '确认、发布之后，智能体补一句结论并结束这件事（不再挂着旧的“等你确认”）',
           '接着 T17：店长全部确认客服记录并发布 V1 之后，打开这一周的智能体页，看最新一条结论、当前话题和对话。',
           '最新结论是“已发布 V1：44 单里 N 单排在本周……”，数字和班表一致；当前这件事已经结束、折成一行“已发布 V1”的摘要；对话里不再有“等你确认 / 还没确认”；没有挂着的待确认卡片。',
           '最新结论：%s\n当前话题：%s\n已结束的话题：%s\n对话里残留的“等你确认”：%s\n挂着的待确认：%d 张'
           % (last, a.get('topic'), '；'.join('%s → %s' % (t.get('title'), t.get('summary')) for t in topics) or '无',
              '无' if not stale else '；'.join(stale), len([p for p in a.get('proposals', []) if p.get('status') == 'open'])),
           ok, '12-19 截图里的问题：顶部写着“已发布”，下面还挂着“有 3 件事等你确认”。这项专门盯这个。', '')


def t28(X, ctx):
    import openpyxl
    M = ctx['M']
    wk = '2026-11-23'
    f = X.inbox / 'S01' / 'S01_11-23周预约表.xlsx'
    orig = f.read_bytes()
    wb = openpyxl.load_workbook(f); ws = wb.active
    victim, keep = None, None
    for r in ws.iter_rows(min_row=2):
        if r[0].value and r[3].value:
            victim, keep = r[0].value, r[3].value
            r[3].value = None
            break
    wb.save(f)
    weeks = X.req('/api/weeks?store=S01', tok=M).get('weeks') or []
    row = next((w for w in weeks if w.get('week') == wk), None)
    a = X.agent(M, 'S01', wk)
    blk = (a.get('block') or [{}])[0]
    run = X.req('/api/agent/run', {'store': 'S01', 'week': wk, 'trigger': 'auto'}, M)
    blocked = (not run.get('started')) and victim in (run.get('reason') or '')
    f.write_bytes(orig)
    _, a2 = X.run_agent(M, 'S01', wk)
    k2 = a2.get('kpi') or {}
    ok = (row is not None and row.get('status') == '表有问题，先暂停' and victim in ''.join(blk.get('errors') or [])
          and '缺少项目' in ''.join(blk.get('errors') or []) and blocked and not a2.get('block') and k2.get('total', 0) > 0)
    record('T28', '违规表：删掉一单的项目 → 这一周仍在周列表里、整周暂停并写明哪一行；改好后自动重排',
           '在收件箱里把 11-23 那周预约表中 %s 的项目删掉（这一周之前没导入过）。看周列表、智能体页，再让智能体开工；然后把表改回原样，再让智能体开工。' % victim,
           '周列表里 11-23 这一周还在，状态写“表有问题，先暂停”；智能体页写明是哪一行缺项目；让智能体开工被拒；表改好后，这一周自动读表排班。',
           '周列表：%s\n智能体页的问题：%s\n让智能体开工 → %s\n改回原样后：%s'
           % (('%s · %s' % (row.get('label'), row.get('status'))) if row else '这一周不在列表里',
              '；'.join(blk.get('errors') or []) or '无', run.get('reason') or json.dumps(run, ensure_ascii=False)[:120],
              '暂停解除，排出 %s 单（已排上 %s、缺口 %s）' % (k2.get('total'), k2.get('assigned'), k2.get('gaps')) if not a2.get('block') else '还在暂停'),
           ok, '12-19 发现：没导入过的周遇到坏表，会直接从周列表里消失，违规测试做不了。反例：改回原样后暂停解除，说明拦住它的确实是“缺项目”。', '')


def dl(X, tok, fname, ds=DS, kind='result'):
    return X.req('/api/download?store=%s&kind=%s&file=%s' % (ds, kind, fname), tok=tok, raw=True)


def t18(X, ctx):
    M = ctx['M']
    names = ['决策记录.csv', '已发布_V1_周排班.csv', '已发布_V1_预约分配.csv']
    lines, ok, files = [], True, {}
    for n in names:
        code, data, hdr = dl(X, M, n)
        bom = data[:3] == b'\xef\xbb\xbf'
        try:
            txt = data.decode('utf-8-sig'); dec = True
        except Exception:
            txt, dec = '', False
        rows = list(csv.reader(io.StringIO(txt))) if dec else []
        good = code == 200 and bom and dec and len(rows) > 1
        ok = ok and good
        files[n] = data
        ev = save('T18_' + n, data) if code == 200 else ''
        lines.append('%s：HTTP %s，开头有 BOM（Excel 认得中文）：%s，能按 UTF-8 读：%s，%d 行（含表头），表头：%s'
                     % (n, code, '是' if bom else '否', '是' if dec else '否', len(rows), '、'.join(rows[0][:8]) if rows else '—'))
    code2, data2, _ = dl(X, M, '../../数据/门店设置.csv')
    code3, data3, _ = X.req('/api/download?store=%s&file=决策记录.csv' % DS, raw=True)
    ok = ok and code2 != 200 and code3 != 200
    ctx['files'] = files
    record('T18', '三个 CSV 都能下载，Excel 打开不乱码',
           '店长在“留痕与下载”下载决策记录、周排班表、预约分配三个文件；另外试两个不该成功的：用“../”去下载程序外面的文件、不登录直接下载。',
           '三个文件都能下载、开头有 BOM（这样 Excel 直接打开中文不乱码）、内容能正常读；两个反例都被拒绝。',
           '\n'.join(lines) + '\n反例 1：下载 ../../数据/门店设置.csv → HTTP %s（%s）\n反例 2：不登录下载 → HTTP %s'
           % (code2, '被拒绝' if code2 != 200 else '居然下载到了', code3),
           ok, '反例：越界路径、未登录下载都被拒绝。', '下载的原文件在 ' + 'T18_*.csv（证据文件夹）')


def t19(X, ctx):
    ov = ctx['ov3']
    files = ctx['files']
    alloc = csv_rows(files['已发布_V1_预约分配.csv'])
    roster = csv_rows(files['已发布_V1_周排班.csv'])
    logr = csv_rows(files['决策记录.csv'])
    page = {a['id']: a for a in ov['appointments']}
    idcol = next((c for c in (alloc[0].keys() if alloc else []) if '预约' in c and '编号' in c), None)
    pcol = next((c for c in (alloc[0].keys() if alloc else []) if '员工' in c or '接待' in c), None)
    mism = []
    for r in alloc:
        a = page.get(r.get(idcol, ''))
        if not a:
            mism.append('%s 页面上没有' % r.get(idcol))
        elif pcol and a.get('p') and r.get(pcol) and a['p'] not in r[pcol]:
            mism.append('%s 文件里接待 %s，页面上是 %s' % (r[idcol], r[pcol], a['p']))
    staff_page = sorted(s['id'] for s in ov['staff'])
    rcol = next((c for c in (roster[0].keys() if roster else []) if '员工' in c), None)
    staff_file = sorted({(r.get(rcol) or '')[:3] for r in roster if r.get(rcol)})
    pubrow = [r for r in logr if r.get('环节') == '发布']
    assigned_page = len([a for a in ov['appointments'] if a.get('p')])
    ok = alloc and not mism and staff_file == staff_page and pubrow
    record('T19', '下载的内容和页面上的一致',
           '把 T18 下载的三个文件逐行和页面数据比：预约分配里每一单的接待员工 vs 页面班表；周排班里的员工 vs 页面员工；决策记录里有没有“发布”这一行。',
           '预约分配每一单都在页面上、接待员工一致；周排班的员工 = 页面员工；决策记录里有发布 V1。',
           '预约分配 %d 行（页面上有接待员工的 %d 单），对不上的：%s\n周排班里的员工：%s；页面员工：%s\n决策记录共 %d 行，其中“发布”：%s'
           % (len(alloc), assigned_page, '无' if not mism else '；'.join(mism[:5]), '、'.join(staff_file), '、'.join(staff_page),
              len(logr), '；'.join(r.get('内容', '')[:60] for r in pubrow) or '没有'),
           ok, '逐单比对：文件里任何一单的接待员工和页面不同，都会列出来。', '')


def t9(X, ctx):
    m = X.req('/api/metrics?store=S01', tok=ctx['M'])['data']
    ctx['metrics'] = m
    wk = next(w for w in m['weeks'] if w['dataset'] == DS)
    fate = wk['fate']
    ov = ctx['ov3']
    ids = [i for v in fate.values() for i in v]
    dup = sorted({i for i in ids if ids.count(i) > 1})
    allids = sorted(a['id'] for a in ov['appointments'] if not a['id'].startswith('N'))
    missing = sorted(set(allids) - set(ids))
    page_carried = sorted(a['id'] for a in ov['appointments'] if a.get('res') == '已顺延')
    page_moved_time = []
    k = ov['kpi']
    cu = wk['customer']
    checks = [
        ('各去向加起来 = 本周预约', len(ids), k['total']),
        ('“原时间排上”人数 = 看板满足率里的分子', len(fate['原时间排上']), cu['atOrig']),
        ('“顺延到以后”= 页面上标“已顺延”的单', sorted(fate['顺延到以后']), page_carried),
        ('“还没处理完”= 0（已经发布）', len(fate['还没处理完']), 0),
        ('满足率 = 原时间排上 ÷ 本周预约', round(cu['satisfy'], 4), round(cu['atOrig'] / cu['total'], 4)),
    ]
    bad = [c for c in checks if c[1] != c[2]]
    ok = not bad and not dup and not missing
    record('T9', '看板数字和班表对得上',
           '发布 V1 后，取经营看板这一周的“每张预约去哪了”（原时间排上 / 换人 / 本周改时间 / 顺延 / 取消 / 还没处理完），和班表页面上每一单的状态逐一比。',
           '每张预约只归一类、一张不漏；各类加起来 = 44；顺延的单和页面一致；满足率按“原时间排上 ÷ 本周预约”算得对。',
           '\n'.join('%s：看板 %s ／ 自己算 %s %s' % (c[0], c[1], c[2], '✓' if c[1] == c[2] else '✗') for c in checks)
           + '\n重复归类的：%s；漏掉的：%s\n各去向人数：%s' % ('无' if not dup else '、'.join(dup), '无' if not missing else '、'.join(missing),
                                                       '，'.join('%s %d' % (kk, len(v)) for kk, v in fate.items())),
           ok, '每一项都是“看板给的数”对“从班表自己数出来的数”。', save('T9_看板这一周.json', {k2: wk[k2] for k2 in ('fate', 'customer', 'baseline')}))


def t10(X, ctx):
    m = ctx['metrics']
    wk = next(w for w in m['weeks'] if w['dataset'] == DS)
    cost = wk['cost']
    P = {p['key']: float(p['value']) for p in m['params']}
    hourly_aud = 12 * P['aud_wage'] / (52 * 44)
    hourly_cso = 12 * P['cso_wage'] / (52 * 44)
    # 自己按“成本单价依据”的公式算每类事件的单价（不调用系统的计算函数）
    mine = {
        'shift': (P['coord_min'] / 60 * hourly_aud + P['ot_hours'] * hourly_aud * P['ot_mult'], 0.0),
        'recall': (P['recall_days'] * 12 * P['aud_wage'] / (52 * P['days_week']) + P['coord_min'] / 60 * hourly_aud, 0.0),
        'move': (P['handover_min'] / 60 * hourly_aud + P['notify_min'] / 60 * hourly_cso, 0.0),
        'rebook': (P['call_min'] / 60 * hourly_cso, P['noshow_uplift'] * P['slot_value'] * (1 - P['refill']) + P['churn_rebook'] * P['cac_usd'] * P['fx']),
        'carry': (P['call_min'] / 60 * hourly_cso, P['noshow_uplift'] * P['slot_value'] * (1 - P['refill']) + P['churn_carry'] * P['cac_usd'] * P['fx']),
        'cancel': (0.0, P['slot_value'] * (1 - P['refill']) + P['churn_cancel'] * P['cac_usd'] * P['fx']),
    }
    lines, bad = [], []
    for k2, (b, r) in mine.items():
        sp = m['prices'][k2]
        same = abs(sp['base'] - round(b, 2)) < 0.011 and abs(sp['risk'] - round(r, 2)) < 0.011
        if not same:
            bad.append(k2)
        lines.append('%s：自己算 基础 S$%.2f + 风险 S$%.2f ／ 看板 基础 S$%.2f + 风险 S$%.2f %s' % (sp['name'], b, r, sp['base'], sp['risk'], '✓' if same else '✗'))
    cnt = cost['counts']
    base = sum(cnt.get(k2, 0) * mine[k2][0] for k2 in mine)
    risk = sum(cnt.get(k2, 0) * mine[k2][1] for k2 in mine)
    wts = cost['weights']
    weighted = (cnt.get('shift', 0) + cnt.get('recall', 0)) * wts['shift'] + cnt.get('move', 0) * wts['move'] + (cnt.get('rebook', 0) + cnt.get('carry', 0) + cnt.get('cancel', 0)) * wts['rebook']
    tot_ok = abs(base - cost['base']) < 0.02 and abs(risk - cost['risk']) < 0.02 and abs(base + risk - cost['amount']) < 0.02
    ok = not bad and tot_ok
    record('T10', '看板成本算式对得上（自己从工资和参数重算）',
           '从看板给的原始参数（月薪中位数、通话分钟、爽约率、获客成本、汇率……）出发，按“成本单价依据.md”里的公式，自己算出 6 类事件的单价，再乘看板给的各类事件次数，和看板的基础成本、风险估算、合计比。',
           '6 类单价都和看板一致（差 ≤ S$0.01）；基础成本、风险估算、合计也一致。',
           '时薪：听力师 S$%.2f、客服 S$%.2f（12 × 月薪 ÷ (52 × 44)）\n%s\n本周事件次数：%s\n合计：自己算 基础 S$%.2f + 风险 S$%.2f = S$%.2f ／ 看板 S$%.2f + S$%.2f = S$%.2f %s\n（参考：权重分 自己算 %g ／ 看板 %g）'
           % (hourly_aud, hourly_cso, '\n'.join(lines), '，'.join('%s %s' % (k2, v) for k2, v in cnt.items()), base, risk, base + risk,
              cost['base'], cost['risk'], cost['amount'], '✓' if tot_ok else '✗', weighted, cost['weighted']),
           ok, '单价是从工资和参数重新推出来的，不是抄看板的数；任何一个公式或参数写错，对应那一行就会出现 ✗。',
           save('T10_看板成本与参数.json', {'cost': cost, 'prices': m['prices'], 'params': m['params']}))


def t11(X, ctx):
    m = ctx['metrics']
    wk = next(w for w in m['weeks'] if w['dataset'] == DS)
    sc = wk['cost']['scenarios']
    P = {p['key']: float(p['value']) for p in m['params']}
    cnt = wk['cost']['counts']
    keys = list(sc.keys())
    amt = {k2: (v.get('amount') if isinstance(v, dict) else v) for k2, v in sc.items()}
    order_ok = amt.get('low', 0) <= amt.get('default', 0) <= amt.get('high', 0)
    default_ok = abs((amt.get('default') or 0) - wk['cost']['amount']) < 0.02
    # 低风险情景：流失概率全为 0 → 自己算
    hc = 12 * P['cso_wage'] / (52 * 44)
    low_rebook = P['call_min'] / 60 * hc + P['noshow_uplift'] * P['slot_value'] * (1 - P['refill'])
    low_carry = low_rebook
    low_cancel = P['slot_value'] * (1 - P['refill'])
    ha = 12 * P['aud_wage'] / (52 * 44)
    low_other = (cnt.get('shift', 0)) * (P['coord_min'] / 60 * ha + P['ot_hours'] * ha * P['ot_mult']) + cnt.get('move', 0) * (P['handover_min'] / 60 * ha + P['notify_min'] / 60 * hc) \
        + cnt.get('recall', 0) * (P['recall_days'] * 12 * P['aud_wage'] / (52 * P['days_week']) + P['coord_min'] / 60 * ha)
    low_mine = low_other + cnt.get('rebook', 0) * low_rebook + cnt.get('carry', 0) * low_carry + cnt.get('cancel', 0) * low_cancel
    low_ok = abs(low_mine - (amt.get('low') or 0)) < 0.05
    ok = order_ok and default_ok and low_ok
    record('T11', '看板三种风险情景',
           '取看板的低 / 默认 / 高三种风险情景金额；自己按“低风险 = 三个流失概率都取 0”重算低风险金额。',
           '低 ≤ 默认 ≤ 高；默认情景 = 看板上的合计；低风险金额和自己算的一致。（在页面上改参数后重算，是浏览器里算的，需要你亲手试，见人工验证清单。）',
           '情景：%s\n低 ≤ 默认 ≤ 高：%s；默认 = 合计 S$%.2f：%s；低风险 自己算 S$%.2f ／ 看板 S$%.2f %s'
           % ('，'.join('%s S$%.2f' % (k2, amt[k2]) for k2 in keys), '是' if order_ok else '否', wk['cost']['amount'], '是' if default_ok else '否',
              low_mine, amt.get('low') or 0, '✓' if low_ok else '✗'),
           ok, '', save('T11_风险情景.json', sc))


def t13(X, ctx):
    M = ctx['M']
    src = X.inbox / 'S01' / 'S01_11-16周预约表.xlsx'
    data = src.read_bytes()
    pv = X.req('/api/import/preview', {'filename': src.name, 'base': 'S01', 'data': b64(data)}, M)
    logf = X.prog / '数据' / '导入记录.csv'
    before = len(csv_rows(logf.read_bytes())) if logf.exists() else 0
    cm = X.req('/api/import/commit', {'filename': src.name, 'base': 'S01', 'data': b64(data)}, M)
    rows = csv_rows(logf.read_bytes()) if logf.exists() else []
    newrow = rows[-1] if len(rows) > before else {}
    ds2 = 'S01-' + (pv.get('week_start') or '').replace('-', '')
    det = X.prog / '数据' / ds2 / '预约明细.csv'
    det_rows = csv_rows(det.read_bytes()) if det.exists() else []
    n_det = len(det_rows)
    carried_in = [r['预约编号'] for r in det_rows if r.get('时长来源') == '上周顺延']
    from_file = n_det - len(carried_in)
    ok = pv.get('ok') and pv.get('count') == from_file and cm.get('ok', True) and not cm.get('error') and newrow.get('状态') == '手动导入' and n_det > 0
    ctx['ds_import'] = ds2
    ctx['import_rows'] = read_inbox_rows(X, src)
    record('T13', '导入页面：正常表 → 预览 → 确认导入 → 留导入记录',
           '店长用“导入预约表”选 S01_11-16周预约表.xlsx：先预览，再确认导入；然后看 数据/导入记录.csv 和导进去的预约明细。',
           '预览通过、显示是哪一周、多少张；确认导入后，导入记录多一行“手动导入”；预约明细 = 表里的张数 + 上一周顺延过来的单（系统自动加进来）。',
           '预览：通过=%s，这一周 %s，%s 张，错误 %s\n确认导入：%s\n导入记录：之前 %d 行 → 现在 %d 行，新的一行：%s\n%s 预约明细：共 %d 张 = 表里来的 %d 张 + 上周顺延过来的 %d 张（%s）'
           % (pv.get('ok'), pv.get('week_start'), pv.get('count'), pv.get('errors') or '无', '成功' if not cm.get('error') else cm.get('error'),
              before, len(rows), json.dumps(newrow, ensure_ascii=False), ds2, n_det, from_file, len(carried_in), '、'.join(carried_in) or '无'),
           ok, '', save('T13_预览结果.json', pv))


def t14(X, ctx):
    M = ctx['M']
    rows = [dict(r) for r in ctx['import_rows']]
    victim = rows[2]['预约编号']
    rows[2]['项目'] = ''
    rows[2]['预计时长分钟'] = ''
    bad = to_csv_bytes(rows)
    logf = X.prog / '数据' / '导入记录.csv'
    before = len(csv_rows(logf.read_bytes()))
    det = X.prog / '数据' / ctx['ds_import'] / '预约明细.csv'
    h0 = hashlib.sha256(det.read_bytes()).hexdigest()
    pv = X.req('/api/import/preview', {'filename': '坏表_缺项目.csv', 'base': 'S01', 'data': b64(bad)}, M)
    cm = X.req('/api/import/commit', {'filename': '坏表_缺项目.csv', 'base': 'S01', 'data': b64(bad)}, M)
    after = len(csv_rows(logf.read_bytes()))
    h1 = hashlib.sha256(det.read_bytes()).hexdigest()
    ok = (not pv.get('ok')) and any(victim in e for e in pv.get('errors') or []) and (not cm.get('ok', True) or cm.get('error')) and after == before and h0 == h1
    record('T14', '导入页面：坏表在预览时就被拒收，一条都不写',
           '把 11-16 那张表的第 3 张（%s）的“项目”和“预计时长分钟”清空，存成 CSV，先预览、再硬点确认导入。' % victim,
           '预览不通过、错误里点名 %s；硬点确认也被拒；导入记录不多一行；已经导入的预约明细一个字节都不变。' % victim,
           '预览：通过=%s，错误：%s\n确认导入：%s\n导入记录：%d 行 → %d 行；预约明细的指纹（SHA-256）前后：%s… / %s…（%s）'
           % (pv.get('ok'), '；'.join(pv.get('errors') or []), cm.get('error') or ('成功（不对）' if cm.get('ok') else cm), before, after, h0[:12], h1[:12], '没变' if h0 == h1 else '变了！'),
           ok, '用文件指纹证明“一个字节都没写”。', save('T14_坏表.csv', bad))


def t15(X, ctx):
    M = ctx['M']
    rows = [dict(r) for r in ctx['import_rows']]
    victim = rows[0]['预约编号']
    old_reg = rows[0]['登记时间']
    rows[0]['登记时间'] = '2026-11-08 08:08'
    newb = to_csv_bytes(rows)
    det = X.prog / '数据' / ctx['ds_import'] / '预约明细.csv'
    hist = det.parent / '历史预约表'
    hb = sorted(p.name for p in hist.iterdir()) if hist.exists() else []
    cm = X.req('/api/import/commit', {'filename': 'S01_11-16周预约表_改了登记时间.csv', 'base': 'S01', 'data': b64(newb)}, M)
    cur = {r['预约编号']: r for r in csv_rows(det.read_bytes())}
    ha = sorted(p.name for p in hist.iterdir()) if hist.exists() else []
    newh = sorted(set(ha) - set(hb))
    old_in_hist = False
    for n in newh:
        try:
            old_in_hist = old_in_hist or any(r.get('预约编号') == victim and r.get('登记时间') == old_reg for r in csv_rows((hist / n).read_bytes()))
        except Exception:
            pass
    logr = csv_rows((X.prog / '数据' / '导入记录.csv').read_bytes())
    ok = not cm.get('error') and cur.get(victim, {}).get('登记时间') == '2026-11-08 08:08' and newh and old_in_hist
    record('T15', '导入页面：同一周导入新版本 → 替换并保留旧版',
           '把 11-16 那张表第 1 张（%s）的登记时间从 %s 改成 2026-11-08 08:08，再导入一次（同一周）。' % (victim, old_reg),
           '导入成功；现在的预约明细里 %s 的登记时间是新的；“历史预约表”里多一份旧版，旧版里还是 %s。' % (victim, old_reg),
           '导入：%s\n现在 %s 的登记时间：%s\n历史预约表新增：%s；旧版里 %s 的登记时间还是 %s：%s\n导入记录最后两行：%s'
           % ('成功' if not cm.get('error') else cm.get('error'), victim, cur.get(victim, {}).get('登记时间'), '、'.join(newh) or '没有',
              victim, old_reg, '是' if old_in_hist else '否', ' ｜ '.join('%s %s %s' % (r.get('时间'), r.get('文件名'), r.get('状态')) for r in logr[-2:])),
           ok, '', '')


def state_hash(X, ds):
    p = X.prog / '结果' / ds / 'state.json'
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else ''


def t23(X, ctx):
    M2 = X.login('manager', 'S02')
    h_before = state_hash(X, DS)
    log_before = (X.prog / '结果' / DS / '决策记录.csv').read_bytes()
    _, a2 = X.run_agent(M2, 'S02', W)
    X.req('/api/agent/decide_all', {'store': 'S02', 'week': W}, M2)
    h_after = state_hash(X, DS)
    log_after = (X.prog / '结果' / DS / '决策记录.csv').read_bytes()
    s02 = X.prog / '结果' / 'S02-20261109' / 'state.json'
    k2 = (a2 or {}).get('kpi') or {}
    ok = s02.exists() and h_before == h_after and log_before == log_after and k2.get('total')
    record('T23', '多门店：S02 排班不影响 S01',
           'S01 的 11-09 已经发布后，换 S02 店长登录，让智能体排 S02 的 11-09 并一键采纳；前后比 S01 的排班文件和决策记录。',
           'S02 有了自己的排班（结果/S02-20261109/）；S01 的排班文件、决策记录前后完全一样（文件指纹不变）。',
           'S02：预约 %s、排上 %s、缺口 %s，排班文件存在：%s\nS01 排班文件指纹 前 %s… / 后 %s…（%s）；S01 决策记录 %s'
           % (k2.get('total'), k2.get('assigned'), k2.get('gaps'), '是' if s02.exists() else '否', h_before[:12], h_after[:12],
              '没变' if h_before == h_after else '变了！', '没变' if log_before == log_after else '变了！'),
           ok, '用文件指纹证明 S01 一个字节都没被动。', '')


def t24_default(X, ctx):
    M1 = ctx['M']
    r_agent = X.req('/api/agent/run', {'store': 'S02', 'week': W, 'trigger': 'manual'}, M1)
    r_metric = X.req('/api/metrics?store=S02', tok=M1)
    r_stores = X.req('/api/stores', tok=M1)
    r_own = X.req('/api/metrics?store=S01', tok=M1)
    blocked = r_agent.get('_http') in (401, 403) and r_metric.get('_http') in (400, 401, 403)
    only_own = [x.get('id') for x in r_stores.get('stores', [])] == ['S01']
    own_ok = r_own.get('ok') and not r_own.get('_http')
    record('T24', '多门店：默认设置下，S01 登录不能操作 S02（同店隔离）',
           '按默认设置起系统（不设任何开关，和双击启动、Render 部署一样）。用 S01 店长登录：去让智能体排 S02、去看 S02 的经营看板、看门店下拉框里有哪些店；再看自己 S01 的看板。',
           '排 S02、看 S02 看板都被拒；门店下拉框里只有 S01；看自己 S01 的看板正常。',
           '排 S02 → HTTP %s：%s\n看 S02 看板 → HTTP %s：%s\n门店下拉框里的店：%s\n看自己 S01 的看板 → %s'
           % (r_agent.get('_http'), r_agent.get('error'), r_metric.get('_http'), r_metric.get('error'),
              '、'.join(x.get('id', '') for x in r_stores.get('stores', [])), '正常' if own_ok else r_own),
           blocked and only_own and own_ok, '正例（自己的店能用）+ 反例（别的店被拒）一起看；对照见 T24b。', '')


def t24_strict(Y):
    M1 = Y.login('manager', 'S01')
    r_agent = Y.req('/api/agent/run', {'store': 'S02', 'week': W, 'trigger': 'manual'}, M1)
    r_stores = Y.req('/api/stores', tok=M1)
    can = r_agent.get('ok') and not r_agent.get('_http')
    ids = [x.get('id') for x in r_stores.get('stores', [])]
    record('T24b', '多门店（对照）：关掉同店隔离后，就能跨店操作——说明拦住跨店的确实是这个开关',
           '另起一个系统，启动时专门设 PAIBAN_STRICT_STORE=0（关掉隔离）。用 S01 店长登录去排 S02，看门店下拉框。',
           '关掉后能排 S02、下拉框里有三家店——和 T24 正好相反，说明 T24 里的“被拒”确实是同店隔离起的作用。',
           '排 S02 → %s\n门店下拉框里的店：%s' % ('成功' if can else '被拒 HTTP %s：%s' % (r_agent.get('_http'), r_agent.get('error')), '、'.join(ids)),
           can and len(ids) == 3, '', '')


def t25(X, ctx):
    M = ctx['M']
    f = X.inbox / 'S01' / 'S01_11-09周预约表.xlsx'
    rows = read_inbox_rows(X, f)
    rows[0]['登记时间'] = '2026-11-01 01:01'
    mine = X.inbox / 'S01' / 'S01_11-09周预约表_店长改过.csv'
    mine.write_bytes(to_csv_bytes(rows))
    inbox_before = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (X.inbox / 'S01').iterdir()}
    r = X.req('/api/demo/reset', {'store': 'S01'}, M)
    inbox_after = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (X.inbox / 'S01').iterdir()}
    bak = X.prog / (r.get('backup') or '_none_')
    has_bak = (bak / '预约表收件箱' / 'S01' / mine.name).exists()
    data_reset = not (X.prog / '数据' / DS).exists()
    ok = r.get('ok') and inbox_before == inbox_after and has_bak and data_reset
    record('T25', '“恢复演示初始状态”不碰收件箱里的表',
           '往收件箱放一张店长自己改过的表（S01_11-09周预约表_店长改过.csv），记下收件箱里每个文件的指纹；店长点“恢复演示初始状态”；再看收件箱和备份。',
           '收件箱里的文件一个不少、一个字节不变；备份里留了一份收件箱；之前的排班数据被挪走（不是删除）。',
           '恢复：%s，备份在 %s\n收件箱文件 前 %d 个 / 后 %d 个，指纹全部一致：%s\n备份里有店长改过的那张：%s；11-09 的旧排班已挪走：%s'
           % ('成功' if r.get('ok') else r, r.get('backup'), len(inbox_before), len(inbox_after), '是' if inbox_before == inbox_after else '否',
              '是' if has_bak else '否', '是' if data_reset else '否'),
           ok, '用文件指纹证明收件箱没被换。', '')


def t1(X, ctx):
    M = ctx['M']
    log = csv_rows((X.prog / '结果' / DS / '决策记录.csv').read_bytes())
    stages = []
    for r in log:
        if not stages or stages[-1][0] != r.get('环节'):
            stages.append([r.get('环节'), r.get('时间'), 1, r.get('内容', '')[:70]])
        else:
            stages[-1][2] += 1
    need = ['导入', '排班', '缺口处理', '改约通知', '店长核对', '发布']
    seen = [st[0] for st in stages]
    order_ok = all(n in seen for n in need) and seen.index('导入') < seen.index('排班') < seen.index('缺口处理') < seen.index('发布')
    pubs = sorted(p.name for p in (X.prog / '结果' / DS).glob('已发布_V1_*.csv'))
    ops = X.prog / '结果' / DS / '店长操作.json'
    ops_txt = ops.read_text(encoding='utf-8') if ops.exists() else ''
    ov = ctx.get('ov3') or X.overview(M)
    ok = order_ok and len(pubs) >= 2 and ov.get('published') and '一键' in ops_txt
    record('T1', '主流程跑通（一次干净的完整链路，留痕齐全）',
           '在一个全新的临时系统里（演示初始状态，没有任何旧数据，不混 12-01 的运行记录）：店长登录 → S01、11-09 这周 → 智能体读表排班 → 一键采纳 11 条缺口建议 → 客服登录、逐个“已联系”并记下顾客回复（其中一单被店长驳回后重记）→ 店长核对 → 发布。',
           '发布成 V1；这一周自己的「决策记录.csv」里按顺序出现：导入 → 排班 → 缺口处理 → 改约通知 → 店长核对 → 发布；两份“已发布_V1”文件都在；店长操作记录里有“一键采纳”。',
           '现在状态：%s（已发布：%s）\n决策记录按环节（环节｜第一条的时间｜条数｜第一条内容开头）：\n%s\n已发布文件：%s\n店长操作记录里有“一键采纳”：%s'
           % (ov.get('status'), ov.get('published'), '\n'.join('  %s｜%s｜%d 条｜%s' % tuple(st) for st in stages), '、'.join(pubs), '是' if '一键' in ops_txt else '否'),
           ok, '所有记录都来自这一次全新运行（临时文件夹从演示初始数据起），不再借用 12-01 的旧运行记录作对照；中间“没处理完不能发布”“驳回重记”分别由 T17、T22 验证。',
           save('T1_决策记录_本次运行.csv', (X.prog / '结果' / DS / '决策记录.csv').read_bytes()))


def t3(Z):
    import openpyxl
    f = Z.inbox / 'S01' / 'S01_11-09周预约表.xlsx'
    wb = openpyxl.load_workbook(f)
    ws = wb.active
    head = [c.value for c in ws[1]]
    ci, cd, cp = head.index('预约编号'), head.index('预计时长分钟'), head.index('项目')
    row = next(r for r in ws.iter_rows(min_row=2) if r[ci].value == 'A0001')
    old_dur, proj = row[cd].value, row[cp].value
    row[cd].value = None
    wb.save(f)                                   # 像店长在 WPS 里删掉那一格、保存
    std = next(r['标准时长分钟'] for r in csv.DictReader(open(Z.prog / '数据' / 'S01' / '项目口径.csv', encoding='utf-8-sig')) if r['项目'] == proj)
    M = Z.login('manager', 'S01')
    a_before = Z.agent(M, 'S01', W)
    inbox_before = [(x['file'], x.get('imported')) for x in (a_before.get('inbox') or []) if x.get('week') == W]
    _, a = Z.run_agent(M, 'S01', W)              # 店长打开这一周 → 智能体自己读表、排班
    k = a.get('kpi') or {}
    dur = a.get('durfill') or {}
    rows = dur.get('rows') or []
    inbox_after = [(x['file'], x.get('imported')) for x in (a.get('inbox') or []) if x.get('week') == W]
    det = {r['预约编号']: r for r in csv_rows((Z.prog / '数据' / DS / '预约明细.csv').read_bytes())}
    a1 = det.get('A0001', {})
    log1 = csv_rows((Z.prog / '结果' / DS / '决策记录.csv').read_bytes())
    fill_rows = [r for r in log1 if r.get('环节') == '数据补全']
    acked_before = dur.get('acked')
    ack = Z.req('/api/durfill/ack', {'store': 'S01', 'week': W}, M)
    a2 = Z.agent(M, 'S01', W)
    log2 = csv_rows((Z.prog / '结果' / DS / '决策记录.csv').read_bytes())
    ack_rows = [r for r in log2 if r.get('环节') == '店长核对' and '补的时长' in r.get('内容', '')]
    ok = (bool(a.get('run')) and [r['id'] for r in rows] == ['A0001'] and str(a1.get('预计时长分钟')) == str(std)
          and a1.get('时长来源') == '按项目口径补' and acked_before is None and len(fill_rows) == 1 and '待店长核对' in fill_rows[0]['内容']
          and ack.get('ok') and (a2.get('durfill') or {}).get('acked') and len(ack_rows) == 1
          and inbox_before and inbox_before[-1][1] is False and inbox_after and inbox_after[-1][1] is True)
    record('T3', '数据缺失：只清空 A0001 的时长 → 照常排、黄色提示、店长核对后变绿、决策记录两行',
           '在全新临时系统里，打开收件箱的原表 S01_11-09周预约表.xlsx，只把 A0001 的“预计时长分钟”删空（原来是 %s，项目“%s”），保存。店长登录、打开 11-09 这周，让智能体读表；看提示；店长点“我已核对”；再看决策记录。' % (old_dur, proj),
           '能导入、照常排班（44 张）；智能体页出黄色提示“A0001 没填时长，按%s标准 %s 分钟补上”，此时还没核对；点“我已核对”后变绿并记下核对时间；决策记录里先有一行“数据补全（待店长核对）”，核对后再多一行“店长核对”；收件箱这张表读之前标“还没读”、读之后标“已读取”。' % (proj, std),
           '读表前收件箱：%s\n智能体结论：%s\n预约 %s 张、已排上 %s、缺口 %s\n系统列出“按标准时长补的”单：%s；A0001 在排班数据里的时长 = %s 分钟，时长来源 = %s\n核对前状态：acked = %s（黄色）\n决策记录·数据补全：%s\n店长点“我已核对” → %s，核对时间 %s（变绿）\n决策记录·店长核对：%s\n读表后收件箱：%s'
           % (inbox_before, (a.get('run') or {}).get('final', ''), k.get('total', k.get('appts', '?')), k.get('assigned', '?'), k.get('gaps', '?'),
              '、'.join('%s（%s %s %s，补 %s 分钟）' % (r['id'], r['date'], r['t'], r['proj'], r['dur']) for r in rows) or '无',
              a1.get('预计时长分钟'), a1.get('时长来源'), acked_before,
              '｜'.join('%s %s' % (r['时间'], r['内容']) for r in fill_rows) or '（没有）', '成功' if ack.get('ok') else ack,
              (a2.get('durfill') or {}).get('acked'), '｜'.join('%s %s' % (r['时间'], r['内容']) for r in ack_rows) or '（没有）', inbox_after),
           ok, '核对前 acked 是空、决策记录只有“数据补全”一行；点了“我已核对”才出现核对时间和“店长核对”一行——说明不是静默写入。这次严格按清单原定的 A0001 测（之前手测用的是 A0010）。',
           save('T3_决策记录.csv', (Z.prog / '结果' / DS / '决策记录.csv').read_bytes()))


def t27(X, ctx):
    M = ctx['M']
    ses = X.req('/api/session', tok=M)
    a0 = ctx['a0']
    run = a0.get('run') or {}
    steps = run.get('steps') or []
    kinds = sorted({st.get('kind', '') for st in steps})
    tools = [st.get('title', '') for st in steps if st.get('kind') == 'tool']
    props = a0.get('proposals') or []
    llm_on = (ses.get('llm') or {}).get('on')
    final = run.get('final', '')
    ok = (llm_on is False and '排好了' in final and len(props) == GAPS and (X.prog / '数据' / DS).exists()
          and any('读' in t or '预约表' in t for t in tools))
    record('T27', 'AI 不可用（不接大模型）时，系统照样能读表、排班、出建议',
           '启动时故意不给任何大模型 Key（DeepSeek、通义、火山都去掉），店长登录，打开 11-09 这周，让智能体开工。',
           '登录信息里显示“没接大模型”；智能体按固定流程照样完成：读收件箱的预约表 → 排班 → 给 3 个缺口各出一条建议，交店长确认。',
           '登录信息 llm = %s\n智能体的结论：%s\n这一轮用到的工具步骤：%s\n交给店长确认的建议：%d 条\n生成的排班数据文件夹 数据/%s 存在：%s'
           % (json.dumps(ses.get('llm'), ensure_ascii=False), final, '；'.join(tools), len(props), DS, '是' if (X.prog / '数据' / DS).exists() else '否'),
           ok, '这项和其余所有测试本来就都在“不接大模型”下跑——其余 20 多项能过，本身就说明没 AI 时整个系统可用；这一项专门把“没接”这件事和固定流程的产出摆出来。网页截图见 测试记录/截图/T27_*.png。',
           save('T27_不接AI_智能体这一轮.json', {'session': ses, 'run': run, 'proposals': props}))


def t26(X, ctx):
    M = ctx['M']
    cases = [('E01周四请假', '缺“全天/上午/下午”', lambda q: '全天' in q and '上午' in q and '下午' in q),
             ('周四请假', '缺“是谁”', lambda q: '哪位员工' in q),
             ('E01下周一请假', '日期不在这一周', lambda q: '哪一天' in q and '11-09' in q),
             ('E09周四全天请假', '本店没有这个员工', lambda q: '没有员工 E09' in q)]
    lines, oks = [], []
    sch_before = (X.prog / '结果' / DS / '班表.csv').read_bytes() if (X.prog / '结果' / DS / '班表.csv').exists() else b''
    for text, why, chk in cases:
        _, a = X.run_agent(M, 'S01', W, trigger='message', text=text)
        q = (a.get('question') or {}).get('text') or ''
        props = a.get('proposals') or []
        new_plan = any(p.get('action') == 'apply_plan' for p in props)
        ok = bool(q) and chk(q) and not new_plan
        oks.append(ok)
        lines.append('店长说：“%s”（%s）\n  → 智能体反问：%s\n  → 选项按钮：%s\n  → 有没有自己拿主意出方案：%s　%s'
                     % (text, why, q or '（没有反问）', '、'.join((a.get('question') or {}).get('options') or []) or '无',
                        '有（不对）' if new_plan else '没有', '✅' if ok else '❌'))
    sch_after = (X.prog / '结果' / DS / '班表.csv').read_bytes() if (X.prog / '结果' / DS / '班表.csv').exists() else b''
    unchanged = sch_before == sch_after
    # 这一周还没排就报变动
    _, b = X.run_agent(M, 'S01', '2026-12-07', trigger='message', text='E01 周四全天请假')
    fin = (b.get('run') or {}).get('final', '')
    ok5 = '还没排班' in fin
    lines.append('（另一周 12-07，收件箱里没表、还没排班）店长说：“E01 周四全天请假”\n  → 智能体回答：%s　%s' % (fin, '✅' if ok5 else '❌'))
    lines.append('四次反问前后，班表文件一个字节没变：%s' % ('是' if unchanged else '否'))
    ok = all(oks) and ok5 and unchanged
    record('T26', '缺信息时反问、不乱猜（不接大模型，按固定流程）',
           '不接大模型，店长在对话框里说四句信息不全或有错的话：只说“E01周四请假”（没说全天还是半天）、只说“周四请假”（没说是谁）、“E01下周一请假”（不在这一周）、“E09周四全天请假”（本店没有 E09）；再到一周还没排班的 12-07 报一个变动。',
           '每一句都先反问店长、给出可点的选项，不自己猜一个值去算方案，班表一个字都不改；没排班的那周直说“还没排班”，不回“没理解”。',
           '\n'.join(lines), ok,
           '反例：自检里故意去掉“信息不全就先问”这一步，这项就会变成不通过（见报告末尾自检表）。接了 DeepSeek 时的同类反问截图见 测试记录/截图/T26_*.png。',
           '')


# ------------------------------------------------------------------ 报告
def write_report():
    OUT_DIR.mkdir(exist_ok=True)
    n_ok = sum(1 for r in RESULTS if r['ok'])
    order = lambda r: (int(re.sub(r'\D', '', r['id']) or 0), r['id'])
    rs = sorted(RESULTS, key=order)
    lines = ['# 12 月测试版 · 自动测试报告', '',
             '运行时间：%s　｜　结果：**%d / %d 通过**' % (dt.datetime.now().strftime('%Y-%m-%d %H:%M'), n_ok, len(RESULTS)), '',
             '每次运行都在临时文件夹里从「演示初始数据」起一个全新的系统，不接 DeepSeek（按固定流程），像店长、客服在网页上点按钮一样调用网页接口；'
             '你的 数据 / 结果 / 预约表收件箱 没有被碰。原始证据在 `测试记录/%s/`。' % EVID.name, '',
             '| 编号 | 测什么 | 结果 |', '|---|---|---|']
    lines += ['| %s | %s | %s |' % (r['id'], r['title'], '✅ 通过' if r['ok'] else '❌ 不通过') for r in rs]
    lines += ['', '---', '']
    for r in rs:
        lines += ['## %s %s　%s' % (r['id'], r['title'], '✅ 通过' if r['ok'] else '❌ 不通过'), '',
                  '**怎么测的**：' + r['how'], '', '**应该看到**：' + r['expect'], '', '**实际看到**：', '', '```', r['actual'], '```', '']
        if r['counter']:
            lines += ['**为什么说明真的测了**：' + r['counter'], '']
        if r['evidence']:
            lines += ['**证据**：`%s`' % r['evidence'], '']
    if SELF:
        lines += ['## 自检：故意把系统改坏，测试能不能抓到', '',
                  '在另外的临时副本里，每次故意改坏程序的一处，再跑一遍测试。如果测试是真的在测，对应那一项就应该从“通过”变成“不通过”。', '',
                  '| 故意改坏了什么 | 应该抓到它的测试 | 结果 |', '|---|---|---|']
        lines += ['| %s | %s | %s |' % (x['name'], x['tid'], '抓到了 ✅（这项变成不通过）' if x['caught'] else '没抓到 ❌') for x in SELF]
        for x in SELF:
            lines += ['', '**%s** —— %s 在改坏后的系统上看到的：' % (x['name'], x['tid']), '', '```', x['detail'][:1500], '```']
        lines += ['']
    p = OUT_DIR / ('自动测试报告_%s.md' % STAMP)
    p.write_text('\n'.join(lines), encoding='utf-8')
    print('\n%d / %d 通过。报告：%s' % (n_ok, len(RESULTS), p))


if __name__ == '__main__':
    main()
    if '--不自检' not in sys.argv:
        self_check()
    write_report()

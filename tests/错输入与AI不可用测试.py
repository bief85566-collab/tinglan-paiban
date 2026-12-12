#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""听澜排班 · 错输入 & AI 不可用 场景测试（12-12 加）

怎么跑：python3 tests/错输入与AI不可用测试.py
做了什么：和「十二月自动测试」一样，在临时文件夹里从演示初始状态起全新的系统，像网页一样调接口，不碰你的数据。
  E 组（错输入）：预约表填错、店长说的话不全/有错、客服记错、身份和口令错。
  N 组（AI 不可用）：不给 Key、给了 Key 但大模型服务连不上、每日调用次数用完、客服助手没有大模型。
每一项按“输入 / 系统输出 / 人确认（应该看到什么）/ 结论”记，报告写到 ../测试记录/错输入与AI不可用测试_<时间>.md
"""
import base64, datetime as dt, hashlib, importlib.util, json, os, shutil, socket, subprocess, sys, tempfile, time
import urllib.error, urllib.parse, urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('e2e', HERE / '十二月自动测试.py')
E2E = importlib.util.module_from_spec(spec); spec.loader.exec_module(E2E)
SRC, W, DS = E2E.SRC, E2E.W, E2E.DS
OUT_DIR = E2E.OUT_DIR
STAMP = dt.datetime.now().strftime('%Y%m%d_%H%M')
EVID = OUT_DIR / ('错输入与AI不可用证据_' + STAMP)
R = []


class Sys(E2E.Sys):
    """同一个临时系统，只是可以多给几个环境变量（比如假的大模型 Key、连不上的地址）"""
    def __init__(self, extra_env=None, usage=None):
        self.tmp = Path(tempfile.mkdtemp(prefix='tinglan_err_'))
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
        if usage is not None:
            (self.prog / '结果' / '大模型调用计数.json').write_text(json.dumps(usage), encoding='utf-8')
        s = socket.socket(); s.bind(('127.0.0.1', 0)); self.port = s.getsockname()[1]; s.close()
        env = {k: v for k, v in os.environ.items() if k not in ('DEEPSEEK_API_KEY', 'DASHSCOPE_API_KEY', 'ARK_API_KEY', 'PAIBAN_LLM_API_KEY',
                                                                 'PAIBAN_LLM_BASE_URL', 'PAIBAN_LLM_MODEL', 'PAIBAN_LLM_DAILY_LIMIT', 'PAIBAN_STRICT_STORE')}
        env.update(PAIBAN_INBOX=str(self.inbox), PAIBAN_LOGIN_CODE='11', PAIBAN_LLM_TIMEOUT='5')
        env.update(extra_env or {})
        self.log = open(self.tmp / '服务日志.txt', 'w')
        self.p = subprocess.Popen([sys.executable, 'web/app.py', '--port', str(self.port)], cwd=self.prog, env=env,
                                  stdout=self.log, stderr=subprocess.STDOUT)
        for _ in range(100):
            try:
                urllib.request.urlopen('http://127.0.0.1:%d/api/health' % self.port, timeout=2); break
            except Exception:
                time.sleep(0.2)


def rec(tid, group, title, inp, out, expect, ok, note=''):
    R.append(dict(id=tid, group=group, title=title, inp=inp, out=out, expect=expect, ok=bool(ok), note=note))
    print('%s %s  %s' % ('✅' if ok else '❌', tid, title))


def guard(tid, group, title, fn):
    try:
        fn()
    except Exception as e:
        import traceback
        rec(tid, group, title, '（测试运行出错）', '%s\n%s' % (e, traceback.format_exc()[-500:]), '—', False)


def save(name, data):
    EVID.mkdir(parents=True, exist_ok=True)
    (EVID / name).write_text(data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, indent=1), encoding='utf-8')
    return '测试记录/%s/%s' % (EVID.name, name)


def b64(b):
    return base64.b64encode(b).decode()


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else ''


# ------------------------------------------------------------------ E 组：错输入
def e_table(X, M):
    """E1–E4：预约表里各种填错，导入预览就拒收，一条都不写"""
    src = X.inbox / 'S01' / 'S01_11-16周预约表.xlsx'
    rows0 = E2E.read_inbox_rows(X, src)
    logf = X.prog / '数据' / '导入记录.csv'
    cases = [
        ('E1', '预约表缺项目和时长', lambda r: r[2].update({'项目': '', '预计时长分钟': ''}), 2),
        ('E2', '预约表开始时间写错（25:99）', lambda r: r[3].update({'开始时间': '25:99'}), 3),
        ('E3', '预约表项目名不认识（“洗牙”）', lambda r: r[4].update({'项目': '洗牙', '预计时长分钟': ''}), 4),
        ('E4', '预约表日期不是日期（“下周三”）', lambda r: r[5].update({'日期': '下周三'}), 5),
    ]
    for tid, title, bad, idx in cases:
        rows = [dict(r) for r in rows0]
        bad(rows)
        victim = rows[idx]['预约编号']
        data = E2E.to_csv_bytes(rows)
        n0 = len(E2E.csv_rows(logf.read_bytes())) if logf.exists() else 0
        pv = X.req('/api/import/preview', {'filename': tid + '.csv', 'base': 'S01', 'data': b64(data)}, M)
        cm = X.req('/api/import/commit', {'filename': tid + '.csv', 'base': 'S01', 'data': b64(data)}, M)
        n1 = len(E2E.csv_rows(logf.read_bytes())) if logf.exists() else 0
        errs = pv.get('errors') or []
        named = any(victim in e for e in errs)
        ok = (not pv.get('ok')) and named and not cm.get('ok', False) and n1 == n0
        rec(tid, '错输入', title,
            '店长导入一张 11-16 周的表，其中 %s 这一行被改坏（%s）；先预览，再硬点“确认导入”。' % (victim, title.replace('预约表', '')),
            '预览：%s；错误：%s\n确认导入：%s\n导入记录：%d 行 → %d 行'
            % ('通过（不对）' if pv.get('ok') else '不通过', '；'.join(errs)[:220] or '无', cm.get('error') or ('成功（不对）' if cm.get('ok') else '被拒'), n0, n1),
            '预览就拒收，错误里点名 %s 和哪一格错了；确认导入也被拒；一条都不写进系统。' % victim, ok)


def e_inbox_pause(X, M):
    """E5：收件箱里放一张坏表 → 这一周整周暂停，采纳 / 发布都被服务端拒绝"""
    week2 = '2026-11-23'
    p = X.inbox / 'S01' / 'S01_11-23周预约表.xlsx'
    rows = E2E.read_inbox_rows(X, p)
    rows[0]['项目'] = ''; rows[0]['预计时长分钟'] = ''
    victim = rows[0]['预约编号']
    p.unlink()
    (X.inbox / 'S01' / 'S01_11-23周预约表.csv').write_bytes(E2E.to_csv_bytes(rows))
    r, a = X.run_agent(M, 'S01', week2)
    ov = X.req('/api/overview?store=S01-20261123', tok=M)
    txt = (r.get('reason') or '') + ' ' + (ov.get('empty') or '')
    dec = X.req('/api/agent/decide_all', {'store': 'S01', 'week': week2}, M)
    pub = X.req('/api/publish', {'store': 'S01-20261123', 'confirm': True}, M)
    paused = ('暂停' in txt) and (victim in txt)
    blocked = (not dec.get('ok', True) or dec.get('error') or '暂停' in json.dumps(dec, ensure_ascii=False)) and not pub.get('ok')
    rec('E5', '错输入', '收件箱里的预约表有错 → 这一周整周暂停',
        '把 11-23 周收件箱里的表改坏（%s 缺项目、缺时长），店长打开这一周让智能体开工；再去点“一键采纳”和“发布”。' % victim,
        '智能体页：%s\n一键采纳：%s\n发布：%s'
        % ('智能体没开工，回答：%s｜班表页：%s' % ((r.get('reason') or '')[:120], (ov.get('empty') or '')[:60]) if paused else txt[:200], (dec.get('error') or dec.get('reason') or json.dumps(dec, ensure_ascii=False))[:160],
           (pub.get('error') or pub.get('output') or '')[:160] if not pub.get('ok') else '发布成功（不对）'),
        '不读表、不排班、不出缺口建议，页面写明哪一行缺什么；采纳和发布都被服务端拒绝。', paused and blocked)


def e_manager_words(X, M):
    """E6：店长说的话不全或有错 → 先反问，不自己猜"""
    cases = [('E01周四请假', '没说全天还是半天'), ('周四请假', '没说是谁'), ('E09周四全天请假', '本店没有 E09'),
             ('E01下周一请假', '日期不在这一周'), ('E01 周八全天请假', '没有“周八”')]
    lines, oks = [], []
    sch = X.prog / '结果' / DS / '班表.csv'
    h0 = sha(sch)
    for text, why in cases:
        _, a = X.run_agent(M, 'S01', W, trigger='message', text=text)
        q = (a.get('question') or {}).get('text') or ''
        fin = (a.get('run') or {}).get('final', '')
        new_plan = any(p.get('action') == 'apply_plan' for p in (a.get('proposals') or []))
        ok = bool(q or ('不' in fin and '理解' not in fin)) and not new_plan
        oks.append(ok)
        lines.append('“%s”（%s）→ %s %s' % (text, why, (q or fin)[:90], '✅' if ok else '❌'))
    unchanged = sha(sch) == h0
    rec('E6', '错输入', '店长说的话不全或有错 → 先反问，不乱猜',
        '不接大模型，店长在对话框里说 5 句不全或有错的话。', '\n'.join(lines) + '\n班表文件前后一字节没变：%s' % ('是' if unchanged else '否'),
        '每句都先反问或说明哪里不对，不自己猜一个值去出方案；班表不变。', all(oks) and unchanged)


def e_staff(X, M, S):
    """E7–E9：客服记错"""
    X.req('/api/agent/decide_all', {'store': 'S01', 'week': W}, M)
    ov = X.overview(M)
    n = ov['notices'][0]
    nid = n['id']
    early = X.req('/api/reply', {'store': DS, 'id': nid, 'answer': '1'}, S)
    rec('E7', '错输入', '客服还没联系顾客就记回复',
        '客服没点“已联系顾客”，直接给 %s 记“顾客选第 1 个”。' % nid,
        '记回复：%s' % ('记上了（不对）' if early.get('ok') else '被拒：' + (early.get('error') or '')[:120]),
        '被拒，提示先联系顾客。', not early.get('ok'))
    X.req('/api/notice/sent', {'store': DS, 'id': nid}, S)
    nopt = len(n.get('options') or n.get('slots') or []) or 3
    wrong = X.req('/api/reply', {'store': DS, 'id': nid, 'answer': str(nopt + 2)}, S)
    st = X.overview(M)
    still = any(x['id'] == nid for x in st.get('notices') or [])
    rec('E8', '错输入', '客服记了一个不存在的选项（第 %d 个，只给了 %d 个）' % (nopt + 2, nopt),
        '联系顾客后，客服给 %s 记“顾客选第 %d 个”。' % (nid, nopt + 2),
        '记回复：%s；这单还在待处理名单里：%s' % ('记上了（不对）' if wrong.get('ok') else '被拒：' + (wrong.get('error') or '')[:120], '是' if still else '否'),
        '被拒，这单的状态不变。', (not wrong.get('ok')) and still)
    ghost = X.req('/api/reply', {'store': DS, 'id': 'A0999', 'answer': '1'}, S)
    rec('E9', '错输入', '客服记了一个不存在的预约编号（A0999）',
        '客服给 A0999 记“顾客选第 1 个”。', '记回复：%s' % ('记上了（不对）' if ghost.get('ok') else '被拒：' + (ghost.get('error') or '')[:120]),
        '被拒。', not ghost.get('ok'))


def e_auth(X, S):
    """E10：口令错、身份越权"""
    bad = X.req('/api/login', {'role': 'manager', 'store': 'S01', 'code': '00'})
    pub = X.req('/api/publish', {'store': DS, 'confirm': True}, S)
    mx = X.req('/api/metrics?store=S01', tok=S)
    ok = (not bad.get('token')) and (not pub.get('ok')) and (not mx.get('ok', False) or mx.get('_http') == 403)
    rec('E10', '错输入', '口令错 / 客服越权去发布、看经营看板',
        '用错误口令登录；用客服身份去点“发布”、打开经营看板。',
        '错口令登录：%s\n客服发布：%s\n客服看看板：%s' % (bad.get('error') or ('登录成功（不对）' if bad.get('token') else bad),
                                              (pub.get('error') or '')[:100] if not pub.get('ok') else '发布成功（不对）',
                                              'HTTP %s %s' % (mx.get('_http', 200), (mx.get('error') or '')[:60])),
        '三件事都被拒。', ok)


# ------------------------------------------------------------------ N 组：AI 不可用
def snapshot(a):
    k = a.get('kpi') or {}
    props = sorted(str(p.get('appointment') or p.get('target') or '') + ':' + str(p.get('choice') or p.get('action') or '') for p in a.get('proposals') or [])
    return k, props


def n_case(tid, title, how, extra_env=None, usage=None, base=None):
    X = Sys(extra_env=extra_env, usage=usage)
    try:
        M = X.login('manager', 'S01')
        ses = X.req('/api/session', tok=M)
        t0 = time.time()
        _, a = X.run_agent(M, 'S01', W)
        sec = time.time() - t0
        run = a.get('run') or {}
        mode = run.get('mode', '')
        warn = [st.get('text', '') or st.get('title', '') for st in run.get('steps') or [] if st.get('ok') is False]
        kpi, props = snapshot(a)
        same = base is None or (props == base[1] and kpi.get('gaps') == base[0].get('gaps'))
        ok = '固定流程' in mode and len(props) == 11 and same and '排好了' in (run.get('final') or '')
        rec(tid, 'AI 不可用', title, how,
            '登录信息 llm=%s\n这一轮的模式：%s；提示：%s\n结果：预约 %s / 已排上 %s / 缺口 %s，交店长确认的建议 %d 条，用时 %.1f 秒%s\n结论：%s'
            % (json.dumps(ses.get('llm'), ensure_ascii=False), mode, '；'.join(warn)[:160] or '无', kpi.get('total'), kpi.get('assigned'), kpi.get('gaps'),
               len(props), sec, '' if base is None else '；和“不给 Key”那次的建议逐条%s' % ('一致' if same else '不一致！'), run.get('final', '')[:120]),
            '页面标明没用上大模型、改按固定流程；照样读表 → 排班 → 11 条缺口建议交店长确认；结果和不接 AI 时一样，不卡住、不报错。', ok,
            save(tid + '_智能体这一轮.json', {'session': ses, 'run': run, 'kpi': kpi, 'proposals': a.get('proposals')}))
        return kpi, props, X, M
    except Exception:
        X.stop(); raise


def n_desk(X, M):
    """N4：客服助手没有大模型 → 本地规则也能听懂“A000x 顾客选第 2 个”，并且要客服点确认才记"""
    S = X.login('staff', 'S01')
    X.req('/api/agent/decide_all', {'store': 'S01', 'week': W}, M)
    ov = X.overview(M)
    nid = ov['notices'][0]['id']
    X.req('/api/notice/sent', {'store': DS, 'id': nid}, S)
    r = X.req('/api/desk/chat', {'store': DS, 'text': '%s 顾客选第 2 个' % nid}, S)
    d = r.get('data') or r
    txt = json.dumps(d, ensure_ascii=False)
    staged = d.get('proposals') or d.get('staged') or d.get('actions') or []
    before = X.overview(M)
    still = any(x['id'] == nid for x in before.get('notices') or [])
    ok = (nid in txt) and ('本地规则' in txt or '固定' in txt or bool(staged)) and still
    rec('N4', 'AI 不可用', '客服助手没有大模型',
        '不接大模型，客服对助手说“%s 顾客选第 2 个”。' % nid,
        '助手回答：%s\n整理成待确认的动作：%s\n客服点确认前，这单还在待处理：%s'
        % (str(d.get('answer') or d.get('text') or '')[:160], json.dumps(staged, ensure_ascii=False)[:160] or '无', '是' if still else '否'),
        '按本地规则听懂是哪位顾客、选第几个，整理成待确认，客服点确认才记。', ok, save('N4_客服助手.json', d))


def main():
    print('E 组：错输入……')
    X = Sys()
    try:
        M, S = X.login('manager', 'S01'), X.login('staff', 'S01')
        X.run_agent(M, 'S01', W)
        guard('E1-4', '错输入', '预约表填错', lambda: e_table(X, M))
        guard('E5', '错输入', '收件箱坏表整周暂停', lambda: e_inbox_pause(X, M))
        guard('E6', '错输入', '店长说的话不全或有错', lambda: e_manager_words(X, M))
        guard('E7-9', '错输入', '客服记错', lambda: e_staff(X, M, S))
        guard('E10', '错输入', '口令错 / 越权', lambda: e_auth(X, S))
    finally:
        X.stop()
    print('N 组：AI 不可用……')
    base = None
    try:
        k, p, X1, M1 = n_case('N1', '不给大模型 Key', '启动时不给任何大模型 Key，店长打开 11-09 这周让智能体开工。')
        base = (k, p)
        try:
            guard('N4', 'AI 不可用', '客服助手没有大模型', lambda: n_desk(X1, M1))
        finally:
            X1.stop()
    except Exception as e:
        rec('N1', 'AI 不可用', '不给大模型 Key', '—', str(e), '—', False)
    for tid, title, how, env, usage in [
        ('N2', '给了 Key，但大模型服务连不上（模拟 DeepSeek 宕机）', '启动时给一个 DeepSeek Key，但把接口地址指到一个没人监听的端口（http://127.0.0.1:9/v1），超时 5 秒；店长让智能体开工。',
         {'DEEPSEEK_API_KEY': 'sk-test-not-real', 'PAIBAN_LLM_BASE_URL': 'http://127.0.0.1:9/v1'}, None),
        ('N3', '今天的大模型调用次数已用完', '给 Key，并把每日上限设为 5 次、今天已经用了 5 次；店长让智能体开工。',
         {'DEEPSEEK_API_KEY': 'sk-test-not-real', 'PAIBAN_LLM_BASE_URL': 'http://127.0.0.1:9/v1', 'PAIBAN_LLM_DAILY_LIMIT': '5'},
         {'day': (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=8)).strftime('%Y-%m-%d'), 'n': 5, 'limit': 5})]:
        try:
            _, _, Xn, _ = n_case(tid, title, how, env, usage, base)
            Xn.stop()
        except Exception as e:
            rec(tid, 'AI 不可用', title, how, str(e), '—', False)
    write()


def write():
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    n_ok = sum(r['ok'] for r in R)
    L = ['# 错输入 & AI 不可用 场景测试报告', '',
         '时间：%s　程序：测试版最新代码（12-12 界面修改后）　方式：临时系统、不碰真实数据、像网页一样调接口' % dt.datetime.now().strftime('%Y-%m-%d %H:%M'), '',
         '**结果：%d / %d 通过**' % (n_ok, len(R)), '',
         '| 编号 | 类别 | 测什么 | 结论 |', '|---|---|---|---|']
    L += ['| %s | %s | %s | %s |' % (r['id'], r['group'], r['title'], '✅ 通过' if r['ok'] else '❌ 不通过') for r in R]
    for r in R:
        L += ['', '## %s %s（%s）' % (r['id'], r['title'], r['group']), '', '**输入**：' + r['inp'], '', '**系统输出**：', '', '```', r['out'], '```', '',
              '**应该看到（人确认）**：' + r['expect'], '', '**结论**：' + ('✅ 通过' if r['ok'] else '❌ 不通过')] + (['', '证据：`%s`' % r['note']] if r['note'] else [])
    p = OUT_DIR / ('错输入与AI不可用测试_%s.md' % STAMP)
    p.write_text('\n'.join(L) + '\n', encoding='utf-8')
    (EVID / '结果.json').parent.mkdir(parents=True, exist_ok=True)
    (EVID / '结果.json').write_text(json.dumps(R, ensure_ascii=False, indent=1), encoding='utf-8')
    print('\n%d / %d 通过。报告：%s' % (n_ok, len(R), p))


if __name__ == '__main__':
    main()

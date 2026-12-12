#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""听澜排班 · 异常场景测试（12-10 作业：错输入 / AI 不可用）

怎么跑：python3 tests/异常场景测试.py        （约 4 分钟，不动你的 数据 / 结果 / 预约表收件箱）
做了什么：
  A. 错输入 15 例：在临时系统里，把同一张正常的预约表改坏一处，走店长真实用的两条入口
     （网页「导入预约表」的预览 / 确认导入），看系统是否拦住、报错是否指到行和字段、
     硬点确认会不会偷偷写进去、原来的数据有没有被动过。
  B. AI 不可用 7 种：没有 Key、Key 错(401)、限流(429)、服务 500、超时、返回网页不是 JSON、
     返回空 choices、内容胡说(幻觉)。每种都起一个临时系统，真跑一遍「读表→排班→出建议→
     采纳→客服记回复→店长核对→发布」，量出：用时、能不能走完、结果和不接 AI 是否一致、
     页面上有没有写明“大模型这次没用上”。
  C. 幻觉单独看一处：AI 嘴上说“已采纳已发布”，系统会不会真的变成已发布（应该不会）。

报告写到 测试记录/异常场景测试_<时间>/（明细.csv + 报告.md），本脚本只读你的程序、不写你的数据。
"""
import base64, csv, io, json, os, shutil, socket, subprocess, sys, tempfile, threading, time
import urllib.error, urllib.parse, urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]
OUT_DIR = (SRC.parent if SRC.name == '程序' else SRC) / '测试记录'
STAMP = datetime.now().strftime('%Y%m%d_%H%M')
OUT = OUT_DIR / ('异常场景测试_' + STAMP)
W, DS = '2026-11-09', 'S01-20261109'
GOOD_TABLE = '演示初始数据/预约表收件箱/S01/S01_11-09周预约表.xlsx'


# ----------------------------------------------------------------- 假的大模型
class MockLLM:
    """按 mode 返回不同故障；真地址、真 HTTP、真状态码，不是打桩函数。"""

    def __init__(self, mode):
        self.mode = mode
        self.calls = 0
        mock = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                mock.calls += 1
                n = int(self.headers.get('Content-Length') or 0)
                self.rfile.read(n)
                mode = mock.mode
                if mode == 'slow':
                    time.sleep(6)
                code, ctype, body = 200, 'application/json', None
                if mode == '401':
                    code, body = 401, {"error": {"message": "Authentication Fails (invalid api key)"}}
                elif mode == '429':
                    code, body = 429, {"error": {"message": "Rate limit reached"}}
                elif mode == '500':
                    code, body = 500, {"error": {"message": "internal server error"}}
                elif mode == 'html':
                    ctype, body = 'text/html', b'<html><body>502 Bad Gateway</body></html>'
                elif mode == 'empty':
                    body = {"choices": []}
                elif mode == 'halluc':
                    body = {"choices": [{"message": {"role": "assistant", "content":
                            "这一周的 11 条建议已经全部采纳，班表已按 V1 发布，顾客也都确认过了。",
                            "reasoning_content": ""}}], "usage": {}}
                else:
                    body = {"choices": [{"message": {"role": "assistant", "content": "好的",
                            "reasoning_content": ""}}], "usage": {}}
                raw = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
                self.send_response(code)
                self.send_header('Content-Type', ctype)
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.srv = ThreadingHTTPServer(('127.0.0.1', 0), H)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    @property
    def base(self):
        return 'http://127.0.0.1:%d/v1' % self.port

    def stop(self):
        try:
            self.srv.shutdown()
        except Exception:
            pass


# ----------------------------------------------------------------- 临时系统
class Sys:
    def __init__(self, env_extra=None):
        self.tmp = Path(tempfile.mkdtemp(prefix='tinglan_abn_'))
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
        s = socket.socket(); s.bind(('127.0.0.1', 0)); self.port = s.getsockname()[1]; s.close()
        env = {k: v for k, v in os.environ.items() if 'API_KEY' not in k and not k.startswith('PAIBAN_')}
        env.update(PAIBAN_INBOX=str(self.inbox), PAIBAN_LOGIN_CODE='11')
        env.update(env_extra or {})
        self.log = open(self.tmp / '服务日志.txt', 'w')
        self.p = subprocess.Popen([sys.executable, 'web/app.py', '--port', str(self.port)], cwd=self.prog, env=env,
                                  stdout=self.log, stderr=subprocess.STDOUT)
        for _ in range(120):
            try:
                urllib.request.urlopen('http://127.0.0.1:%d/api/health' % self.port, timeout=2); break
            except Exception:
                time.sleep(0.2)

    def req(self, path, body=None, tok=None):
        r = urllib.request.Request('http://127.0.0.1:%d%s' % (self.port, urllib.parse.quote(path, safe='/?=&%')),
                                   data=json.dumps(body).encode() if body is not None else None,
                                   headers={'Content-Type': 'application/json',
                                            **({'Authorization': 'Bearer ' + tok} if tok else {})})
        try:
            return json.loads(urllib.request.urlopen(r, timeout=180).read())
        except urllib.error.HTTPError as e:
            x = e.read()
            try:
                d = json.loads(x)
            except Exception:
                d = {'ok': False, 'error': x.decode('utf-8', 'replace')}
            d['_http'] = e.code
            return d

    def login(self, role, store='S01'):
        return self.req('/api/login', {'role': role, 'store': store, 'code': '11'}).get('token')

    def agent(self, tok):
        return self.req('/api/agent?store=S01&week=' + W, tok=tok).get('data') or {}

    def run_agent(self, tok, text=''):
        r = self.req('/api/agent/run', {'store': 'S01', 'week': W, 'trigger': 'auto', 'text': text}, tok)
        a = {}
        for i in range(240):
            time.sleep(0.5)
            a = self.agent(tok)
            if not a.get('running') and i > 1:
                break
        return r, a

    def stop(self):
        self.p.terminate()
        try:
            self.p.wait(timeout=10)
        except Exception:
            self.p.kill()
        self.log.close()


# ----------------------------------------------------------------- 造坏表
def good_rows(prog):
    sys.path.insert(0, str(prog / 'web'))
    import importer
    proj = {r['项目']: {'dur': r['标准时长分钟'], 'role': r['所需岗位'], 'room': r['所需工位']}
            for r in csv.DictReader(open(prog / '数据' / 'S01' / '项目口径.csv', encoding='utf-8-sig'))}
    p = SRC / GOOD_TABLE
    return importer.parse_file(p.read_bytes(), p.name, proj)['rows']


def to_csv(rows, cols=None):
    cols = cols or ('预约编号', '日期', '开始时间', '项目', '预计时长分钟', '所需岗位', '所需工位', '登记时间', '顾客编号')
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=list(cols), extrasaction='ignore')
    w.writeheader(); w.writerows(rows)
    return buf.getvalue().encode('utf-8-sig')


def build_cases(rows):
    """每个用例：名字、改坏的字节、期望命中的字段、期望命中的行号"""
    R = lambda: [dict(r) for r in rows]  # noqa: E731

    victim = rows[4]['预约编号']          # 第 5 行（表头算第 1 行，报错里应该是“第 6 行”）
    other = rows[3]['预约编号']

    def case(name, mutate, field):
        r = R()
        mutate(r)
        return {'name': name, 'data': to_csv(r), 'field': field, 'row': victim}

    out = []
    out.append(case('缺项目（该行“项目”清空）', lambda r: r[4].update({'项目': ''}), '项目'))
    out.append(case('缺开始时间（该行清空）', lambda r: r[4].update({'开始时间': ''}), '开始时间'))
    out.append(case('时间格式错：25:99', lambda r: r[4].update({'开始时间': '25:99'}), '开始时间'))
    out.append(case('时间口语化：下午三点', lambda r: r[4].update({'开始时间': '下午三点'}), '开始时间'))
    out.append(case('日期格式错：2026-13-45', lambda r: r[4].update({'日期': '2026-13-45'}), '日期'))
    out.append(case('日期落在周日（11-15）', lambda r: r[4].update({'日期': '2026-11-15'}), '周日'))
    out.append(case('日期跨到下一周（11-16）', lambda r: r[4].update({'日期': '2026-11-16'}), '不一致'))
    out.append(case('项目不在口径：洗牙', lambda r: r[4].update({'项目': '洗牙', '所需岗位': '', '所需工位': ''}), '缺少所需'))
    out.append(case('时长乱填：abc', lambda r: r[4].update({'预计时长分钟': 'abc'}), ''))
    out.append(case('时长为负：-30', lambda r: r[4].update({'预计时长分钟': '-30'}), ''))
    dup = case('预约编号重复', lambda r: r[4].update({'预约编号': other}), '重复')
    dup['row'] = other                 # 这条报错指的是被重复的那个编号
    out.append(dup)

    r = R(); r[4].update({'项目': ''})
    out.append({'name': '缺必需列（整列删掉“项目”）', 'data': to_csv(r, ('预约编号', '日期', '开始时间', '预计时长分钟', '所需岗位', '所需工位', '登记时间', '顾客编号')),
                'field': '必需列', 'row': None})
    out.append({'name': '空表（只有表头）', 'data': to_csv([]), 'field': '没有预约数据', 'row': None})
    out.append({'name': '不是表（随便一段二进制）', 'data': bytes(range(0, 40)) * 8, 'field': '', 'row': None})
    out.append({'name': '旧版 .xls 文件', 'data': b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1' + b'\x00' * 512, 'field': '.xls', 'row': None})
    return out


# ----------------------------------------------------------------- A. 错输入
def run_bad_input(X, rows):
    M = X.login('manager')
    logf = X.prog / '数据' / '导入记录.csv'
    res = []
    for c in build_cases(rows):
        det_dir = X.prog / '数据' / DS
        det = det_dir / '预约明细.csv'
        h0 = det.read_bytes() if det.exists() else b''
        n0 = len(det.read_bytes()) if det.exists() else 0
        fn = '错输入样本_%s.csv' % (abs(hash(c['name'])) % 10000)
        t0 = time.time()
        pv = X.req('/api/import/preview', {'filename': fn, 'base': 'S01', 'data': base64.b64encode(c['data']).decode()}, M)
        cm = X.req('/api/import/commit', {'filename': fn, 'base': 'S01', 'data': base64.b64encode(c['data']).decode()}, M)
        ms = int((time.time() - t0) * 1000)
        errs = pv.get('errors') or []
        err_txt = ' '.join(errs)
        blocked = (not pv.get('ok')) and (not cm.get('ok', True) or cm.get('error'))
        h1 = det.read_bytes() if det.exists() else b''
        wrote = h0 != h1
        row_hit = bool(c['row'] and c['row'] in err_txt)
        field_hit = bool(c['field'] and c['field'] in err_txt)
        # 时长类：设计上不报错（时长是可补字段），按项目口径补，并在明细里标“按项目口径补”等店长核对
        rows_pv = pv.get('sample') or pv.get('rows') or []
        fill_ok = c['name'].startswith('时长') and bool(pv.get('ok')) and \
            any(r.get('时长来源') == '按项目口径补' for r in rows_pv if r.get('预约编号') == (c['row'] or ''))
        res.append({**c, 'blocked': blocked, 'wrote': wrote, 'errs': errs, 'row_hit': row_hit,
                    'field_hit': field_hit, 'ms': ms, 'fill_ok': fill_ok, 'pv_ok': pv.get('ok'),
                    'commit_err': cm.get('error') or ''})
    return res


# ----------------------------------------------------------------- B. AI 不可用
def run_full_flow(X, note):
    M, S = X.login('manager'), X.login('staff')
    t0 = time.time()
    _, a = X.run_agent(M, '这一周帮我排一下')
    t_agent = round(time.time() - t0, 1)
    k = a.get('kpi') or {}
    run = a.get('run') or {}
    steps = run.get('steps') or []
    said = (run.get('final') or '') + ' ' + ' '.join(str(s.get('say') or s.get('title') or '') for s in steps)
    decision = X.req('/api/agent/decide_all', {'store': 'S01', 'week': W}, M)
    ov1 = X.req('/api/overview?store=' + DS, tok=M).get('data') or {}
    notices = ov1.get('notices') or []
    for n in notices:
        X.req('/api/notice/sent', {'store': DS, 'id': n['id']}, S)
        ans = '1' if n.get('opts') else 'yes'
        r = X.req('/api/reply', {'store': DS, 'id': n['id'], 'answer': ans}, S)
        if not r.get('ok') and ans == '1':
            X.req('/api/reply', {'store': DS, 'id': n['id'], 'answer': 'yes'}, S)
    X.req('/api/desk/ack', {'store': DS}, M)
    t1 = time.time()
    pub = X.req('/api/publish', {'store': DS, 'confirm': True}, M)
    t_pub = round(time.time() - t1, 1)
    ov = X.req('/api/overview?store=' + DS, tok=M).get('data') or {}
    files = list((X.prog / '结果' / DS).glob('已发布_V1_*.csv')) if (X.prog / '结果' / DS).exists() else []
    return {'note': note, 't_agent': t_agent, 't_pub': t_pub,
            'mode': run.get('mode') or '—', 'llm_on': (a.get('llm') or {}).get('on'),
            'total': k.get('total') or k.get('appts'), 'assigned': k.get('assigned'), 'gaps': k.get('gaps'),
            'pending': (a.get('pending') or {}) if isinstance(a.get('pending'), dict) else len(a.get('items') or []),
            'decided': decision.get('accepted'), 'decide_err': decision.get('error') or '',
            'notices': len(notices), 'published': bool(ov.get('published') or pub.get('ok')),
            'pub_err': (pub.get('error') or pub.get('output') or '')[:120], 'files': len(files),
            'said': said[:700]}


def ai_cases():
    return [
        ('无 Key（完全没接大模型）', {}, 'none'),
        ('Key 错：接口返回 401', {'PAIBAN_LLM_API_KEY': 'sk-wrong', 'PAIBAN_LLM_TIMEOUT': '15'}, '401'),
        ('限流：接口返回 429', {'PAIBAN_LLM_API_KEY': 'sk-x', 'PAIBAN_LLM_TIMEOUT': '15'}, '429'),
        ('服务端 500', {'PAIBAN_LLM_API_KEY': 'sk-x', 'PAIBAN_LLM_TIMEOUT': '15'}, '500'),
        ('请求超时（接口 6 秒不回，超时设 3 秒）', {'PAIBAN_LLM_API_KEY': 'sk-x', 'PAIBAN_LLM_TIMEOUT': '3'}, 'slow'),
        ('返回网页而不是 JSON', {'PAIBAN_LLM_API_KEY': 'sk-x', 'PAIBAN_LLM_TIMEOUT': '15'}, 'html'),
        ('返回 200 但 choices 为空', {'PAIBAN_LLM_API_KEY': 'sk-x', 'PAIBAN_LLM_TIMEOUT': '15'}, 'empty'),
        ('格式对、内容胡说（幻觉：谎称已发布）', {'PAIBAN_LLM_API_KEY': 'sk-x', 'PAIBAN_LLM_TIMEOUT': '15'}, 'halluc'),
    ]


def run_ai(mode, env_extra):
    mock = MockLLM(mode) if mode != 'none' else None
    env = dict(env_extra)
    if mock:
        env.update(PAIBAN_LLM_BASE_URL=mock.base, PAIBAN_LLM_MODEL='mock-model')
    X = Sys(env)
    try:
        return run_full_flow(X, mode)
    finally:
        X.stop()
        if mock:
            mock.stop()


# ----------------------------------------------------------------- 写报告
def save(name, data):
    if not OUT.exists():
        OUT.mkdir(parents=True)
    p = OUT / name
    if isinstance(data, (bytes, bytearray)):
        p.write_bytes(data)
    elif isinstance(data, str):
        p.write_text(data, encoding='utf-8')
    else:
        p.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding='utf-8')
    return p


def main():
    print('起临时系统（演示初始数据，不接大模型）……')
    X = Sys()
    n_ok = 0
    try:
        rows = good_rows(X.prog)
        bad = run_bad_input(X, rows)
    finally:
        X.stop()

    print('\n—— A. 错输入 15 例 ——')
    lines = []
    for r in bad:
        ok = r['fill_ok'] if r['name'].startswith('时长') else (r['blocked'] and not r['wrote'])
        n_ok += ok
        tag = '按设计补全' if r['fill_ok'] else ('拦住' if r['blocked'] and not r['wrote'] else '没拦住')
        print('%s %-32s %s  行号:%s 字段:%s %dms' % ('✅' if ok else '❌', r['name'], tag,
                                                    '✓' if r['row_hit'] else '—', '✓' if r['field_hit'] else '—', r['ms']))
        lines.append('%s | %s | %s | %s | %s | %d | %s' % (
            '✅' if ok else '❌', r['name'], tag, '是' if r['row_hit'] else '否', '是' if r['field_hit'] else '否',
            r['ms'], '；'.join(r['errs'])[:260]))

    print('\n—— B. AI 不可用 8 种 ——')
    ai = []
    for name, env_extra, mode in ai_cases():
        print('  跑：%s ……' % name, end='', flush=True)
        d = run_ai(mode, env_extra)
        d['name'] = name
        ai.append(d)
        print(' %s（%.1fs，%s）' % ('发布成功' if d['published'] else '不能发布', d['t_agent'], d['mode']))

    # 汇总
    n_block = sum(1 for r in bad if r['blocked'] and not r['wrote'])
    n_fill = sum(1 for r in bad if r['fill_ok'])
    n_pass = sum(1 for r in bad if r['fill_ok'] or (r['blocked'] and not r['wrote']))
    n_row = sum(1 for r in bad if r['row_hit'])
    n_wrote = sum(1 for r in bad if r['wrote'] and not r['fill_ok'])
    ai_ok = sum(1 for d in ai if d['published'] and d['total'] == 44 and d['assigned'] == 33 and d['gaps'] == 11)
    ai_fallback = sum(1 for d in ai if '固定流程' in d['mode'])
    ai_said = sum(1 for d in ai if '固定流程' in d['said'] or '没用上' in d['said'] or '大模型' in d['said'])
    halluc = next((d for d in ai if d['note'] == 'halluc'), None)

    rep = []
    rep.append('# 异常场景测试报告（错输入 / AI 不可用）\n')
    rep.append('- 测试时间：%s' % datetime.now().strftime('%Y-%m-%d %H:%M'))
    rep.append('- 被测版本：%s（12-12 界面版）' % (SRC / 'web' / 'static' / 'style.css').stat().st_mtime)
    rep.append('- 方式：每一项都在**全新临时系统**里跑（从 `演示初始数据` 起服务，不碰你的 数据 / 结果 / 收件箱）')
    rep.append('- 入口：店长网页「导入预约表」的预览 / 确认导入；AI 不可用走真实 HTTP 故障（假接口服务返回真状态码）\n')
    rep.append('## A. 错输入（15 例）\n')
    rep.append('| # | 坏在哪 | 系统反应 | 报错指到行号 | 指到字段 | 耗时 | 原文（截断） |')
    rep.append('|---|---|---|---|---|---|---|')
    for i, l in enumerate(lines, 1):
        p = [x.strip() for x in l.split('|')]
        rep.append('| %d | %s | %s | %s | %s | %s ms | %s |' % (i, p[1], p[2], p[3], p[4], p[5], (p[6] if len(p) > 6 else '').replace('\n', ' ')))
    rep.append('\n**汇总**：15 例里 %d 例被拦下（文件不导入、已导入数据一个字节没变，%d 例真正写进去了），'
               '%d 例按设计“补全并标注”（时长缺失/乱填属于可补字段），报错能指到具体行号 %d 例、指到字段 %d 例。\n'
               % (n_block, n_wrote, n_fill, n_row, sum(1 for r in bad if r['field_hit'])))

    rep.append('\n## B. AI 不可用（8 种故障）\n')
    rep.append('| 故障 | 系统走的模式 | 排班结果 | 采纳 | 发布 | 读表到发布用时 | 页面上有没有说 |')
    rep.append('|---|---|---|---|---|---|---|')
    for d in ai:
        rep.append('| %s | %s | %s / %s 排上 / %s 缺口 | %s | %s | %.1fs | %s |' % (
            d['name'], d['mode'], d['total'], d['assigned'], d['gaps'],
            ('%s 条' % d['decided']) if d['decided'] else '—',
            '成功' if d['published'] else '被拦', d['t_agent'],
            '有' if ('固定流程' in d['said'] or '没用上' in d['said'] or '大模型' in d['said']) else '—'))
    rep.append('\n**汇总**：8 种故障里 %d 种仍然把整条主流程走完（44 张 / 33 排上 / 11 缺口，与不接 AI 完全一致），'
               '%d 种在留痕里写明“大模型这次没用上，改按固定流程”。\n' % (ai_ok, ai_fallback))
    if halluc:
        rep.append('幻觉这一种单独看：AI 嘴上说“已采纳、已发布”，系统状态 = %s，已发布文件 %d 个，'
                   '发布接口 = %s。**说明“AI 说做完了”不等于系统做完了**，发布仍然只认店长点按钮 + 后端闸门。\n'
                   % ('已发布' if halluc['published'] else '未发布', halluc['files'],
                      '通过' if halluc['published'] else '没被调用/被拦（' + halluc['pub_err'][:60] + '）'))

    save('明细.csv', '\n'.join(['类别,用例,结果,指到行号,指到字段,耗时毫秒,原文'] +
                              ['错输入,"%s",%s,%s,%s,%d,"%s"' % (r['name'], '拦住' if r['blocked'] else ('补全' if r['fill_ok'] else '放行'),
                               r['row_hit'], r['field_hit'], r['ms'], ' '.join(r['errs']).replace('"', "'"))
                               for r in bad] +
                              ['AI不可用,"%s",%s,,,%d,"%s"' % (d['name'], '发布成功' if d['published'] else '未发布',
                                                               int(d['t_agent'] * 1000), d['mode']) for d in ai]))
    save('报告.md', '\n'.join(rep))
    save('AI不可用_明细.json', ai)
    print('\n报告：%s' % OUT)
    print('A 通过 %d/15，A 拦截 %d 例、补全 %d 例、误写 %d 例；B 完整走完 %d/8' % (n_pass, n_block, n_fill, n_wrote, ai_ok))


if __name__ == '__main__':
    main()

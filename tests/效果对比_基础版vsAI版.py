#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""效果对比：基础版本（系统按规则初排）vs AI 处理后版本 —— 3 家店 × 4 周 = 12 个样本周

基础版本：程序按“先约先得”第一次排出的 V1 草稿，缺口不处理（排不上的就是排不上）。
AI 处理后：智能体给每个缺口出处理建议 → 店长一键采纳 → 客服联系顾客、记下回复（假设顾客都选第 1 个时段 / 同意）→ 店长核对 → 发布。
不接大模型（固定流程），每次结果一样；数字全部取自系统看板接口 /api/metrics，和网页上看到的是同一份。
"""
import datetime as dt, importlib.util, json, subprocess, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('e2e', HERE / '十二月自动测试.py')
E2E = importlib.util.module_from_spec(spec); spec.loader.exec_module(E2E)
OUT = E2E.OUT_DIR
WEEKS = ['2026-11-09', '2026-11-16', '2026-11-23', '2026-11-30']


def run_store(X, store):
    M, S = X.login('manager', store), X.login('staff', store)
    out = []
    for w in WEEKS:
        ds = '%s-%s' % (store, w.replace('-', ''))
        t0 = time.time()
        _, a = X.run_agent(M, store, w)
        t_plan = time.time() - t0
        k0 = a.get('kpi') or {}
        n_prop = len(a.get('proposals') or [])
        X.req('/api/agent/decide_all', {'store': store, 'week': w}, M)
        ov = X.overview(M, ds)
        answered, unanswered = 0, 0
        for n in ov.get('notices') or []:
            X.req('/api/notice/sent', {'store': ds, 'id': n['id']}, S)
            r = X.req('/api/reply', {'store': ds, 'id': n['id'], 'answer': '1' if n.get('opts') else 'yes'}, S)
            if not r.get('ok'):
                r = X.req('/api/reply', {'store': ds, 'id': n['id'], 'answer': 'yes'}, S)
            answered += bool(r.get('ok')); unanswered += not r.get('ok')
        X.req('/api/desk/ack', {'store': ds}, M)
        pub = X.req('/api/publish', {'store': ds, 'confirm': True}, M)
        t_all = time.time() - t0
        chk = subprocess.run([sys.executable, 'paiban.py', 'check', ds], cwd=X.prog, capture_output=True, text=True, timeout=60)
        m = X.req('/api/metrics?store=' + ds, tok=M).get('data') or {}
        wk = next((x for x in m.get('weeks') or [] if x.get('week') == w), (m.get('weeks') or [{}])[-1])
        out.append({'store': store, 'week': w, 'kpi0': k0, 'proposals': n_prop, 'answered': answered, 'unanswered': unanswered,
                    'published': bool(pub.get('ok')), 'pub_err': (pub.get('error') or '')[:120], 't_plan': round(t_plan, 1), 't_all': round(t_all, 1), 'check': (chk.stdout + chk.stderr)[-600:], 'check_rc': chk.returncode, 'metrics': wk})
        print(store, w, 'base gaps', k0.get('gaps'), 'published', pub.get('ok'))
    return out


def main():
    X = E2E.Sys(strict=False)
    try:
        rows = []
        for s in ('S01', 'S02', 'S03'):
            rows += run_store(X, s)
    finally:
        X.stop()
    OUT.mkdir(parents=True, exist_ok=True)
    p = OUT / ('效果对比原始数据_%s.json' % dt.datetime.now().strftime('%Y%m%d_%H%M'))
    p.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding='utf-8')
    print('原始数据：', p)


if __name__ == '__main__':
    main()

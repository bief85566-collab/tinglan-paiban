#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Harness 智能体 → 网页工作台 的桥（只写“待确认”，不写班表）

用途：店长/客服在 Harness 窗口里说话，智能体用这个脚本把“要人拍板的事”
放进网页的待确认卡片；真正写班表、记回复、发布的，仍然是网页上人点的那一下。

常用：
  python3 agent_cli.py weeks --store S01
  python3 agent_cli.py show  --dataset S01-20261109
  python3 agent_cli.py propose --dataset S01-20261109 --resolve A0006|r1|程序推荐改约
  python3 agent_cli.py propose --dataset S01-20261109 --apply-plan A|按程序推荐 --event "leave E02 周四 全天"
  python3 agent_cli.py propose --dataset S01-20261109 --publish|本周的单都处理完了
  python3 agent_cli.py notice --dataset S01-20261109 --id A0006
  python3 agent_cli.py desk-reply --dataset S01-20261109 --id A0006 --answer 1
  python3 agent_cli.py desk-reply --dataset S01-20261109 --id A0001 --answer pref --said "下周二下午两三点" --dates 2026-11-17 --from 14:00 --to 16:00

这个脚本永远不调用 resolve / apply / reply / publish / reject。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shlex
import subprocess
import sys
import uuid

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import web.app as A          # noqa: E402
import web.agent as AG       # noqa: E402

AG.setup(A)


def now() -> str:
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _run_plain(args: list[str]) -> tuple[int, str]:
    """跑只读命令：故意不带“人工确认”闸门变量，桥自己也改不了班表。"""
    env = dict(os.environ)
    env.pop("PAIBAN_HUMAN_CONFIRMED", None)
    proc = subprocess.run([sys.executable] + args, cwd=ROOT, capture_output=True, text=True, env=env)
    return proc.returncode, ((proc.stdout or "") + (proc.stderr or "")).strip()


def _desk_ctx(store: str, week: str, ds: str):
    data = {"proposals": [], "runs": [], "chat": [], "declined": {}, "_staged": [], "_checks": []}
    run = {"id": "cli", "trigger": "cli", "text": "", "steps": [], "mode": "Harness 智能体"}
    return AG.DeskCtx(store, week, ds, run, data)


def fail(msg: str, code: int = 2):
    print(json.dumps({"ok": False, "error": msg}, ensure_ascii=False, indent=2))
    sys.exit(code)


def resolve_ds(args) -> tuple[str, str, str]:
    """返回 (门店, 周一日期, 数据集)。--dataset 优先，其次 --store + --week。"""
    if getattr(args, "dataset", None):
        ds = args.dataset.strip()
        if not re.match(r"^S0[1-3]-\d{8}$", ds):
            fail("数据集编号要像 S01-20261109")
        store = ds[:3]
        week = A._dataset_week(ds)
        if not week:
            fail("这个数据集里没有预约明细：%s" % ds)
        return store, week, ds
    store = (args.store or "").strip().upper()
    if store not in A.BASE_STORES:
        fail("门店编号只能是 S01 / S02 / S03")
    week = (args.week or "").strip()
    if not week:
        # 没写周：用这一周（有数据的那一周）；再不行用下周
        week = A._dataset_week(store) or A.next_monday()
    try:
        dt.date.fromisoformat(week)
    except ValueError:
        fail("周一只写 YYYY-MM-DD，比如 2026-11-09")
    return store, week, A.dataset_for(store, week)


def cmd_weeks(args):
    store = (args.store or "").strip().upper()
    if store not in A.BASE_STORES:
        fail("门店编号只能是 S01 / S02 / S03")
    out = A.list_weeks(store)
    print(json.dumps({"store": store, "default": out["default"],
                      "weeks": [{"week": w["week"], "dataset": w["dataset"], "label": w["label"], "status": w["status"], "tag": w.get("tag", "")}
                                for w in out["weeks"]]}, ensure_ascii=False, indent=2))


def _parse_items(args) -> list[dict]:
    items: list[dict] = []
    if args.items:
        text = args.items
        if os.path.exists(text):
            text = open(text, encoding="utf-8").read()
        try:
            raw = json.loads(text)
        except json.JSONDecodeError as e:
            fail("--items 不是合法 JSON：%s" % e)
        items += raw if isinstance(raw, list) else [raw]
    for spec in args.resolve or []:
        parts = spec.split("|")
        if len(parts) < 2:
            fail("--resolve 要写成 编号|选项|理由，比如 A0006|r1|程序推荐")
        items.append({"action": "resolve", "appointment": parts[0].strip().upper(), "choice": parts[1].strip(), "why": parts[2].strip() if len(parts) > 2 else ""})
    for spec in args.apply_plan or []:
        parts = spec.split("|")
        items.append({"action": "apply_plan", "plan": parts[0].strip().upper(), "why": parts[1].strip() if len(parts) > 1 else ""})
    for why in args.publish or []:
        items.append({"action": "publish", "why": why.strip()})
    for spec in args.reimport or []:
        parts = spec.split("|")
        items.append({"action": "reimport", "file": parts[0].strip(), "why": parts[1].strip() if len(parts) > 1 else ""})
    return items


def cmd_propose(args):
    store, week, ds = resolve_ds(args)
    if not (A.ROOT / "结果" / ds / "state.json").exists():
        fail("这一周还没排班。先让店长在网页上点“开始排这一周”，或由店长说一句“排这一周”，再提交建议。")
    items = _parse_items(args)
    if not items:
        fail("没有建议可提交。用 --resolve / --apply-plan / --publish / --reimport，或 --items JSON")

    data = AG.load(ds)
    run = {"id": uuid.uuid4().hex[:8], "trigger": "harness", "start": now(), "text": "", "steps": [], "mode": "Harness 智能体"}
    ctx = AG.Ctx(store, week, ds, run, data)

    # 缺口建议要用到这一周最新的可选做法；程序重新算一遍，不靠模型记忆
    if any(x.get("action") == "resolve" for x in items):
        code, out = _run_plain(["paiban.py", "gaps", ds])
        if code != 0:
            fail("读缺口失败：%s" % out[:300])
        data["lastGaps"] = AG.parse_gaps(out)

    # 临时变动的方案：程序重新算一遍，拿到【检验】和每个方案的成本
    if any(x.get("action") == "apply_plan" for x in items):
        if not args.event:
            fail("提交 apply_plan 时要带 --event，比如 --event \"leave E02 周四 全天\"")
        code, out = _run_plain(["paiban.py", "event", ds] + shlex.split(args.event))
        if code != 0:
            fail("算方案失败：%s" % out[:400])
        ev = AG.parse_plans(out)
        m = re.search(r"^临时变动：(.+)$", out, re.M)
        ev["label"] = m.group(1).strip() if m else "临时变动"
        if not ev["plans"]:
            fail("程序没有给出方案：%s" % out[:400])
        data["lastEvent"] = ev

    r = AG.t_propose(ctx, items)
    if r["added"]:
        data["chat"] = (data.get("chat") or []) + [{"role": "assistant", "text": "已提交 %d 件待店长确认。" % r["added"], "time": now()}]
    AG.save(ds, data)
    opens = [p for p in data["proposals"] if p.get("status") == "open"]
    print(json.dumps({
        "ok": not r["errors"],
        "added": r["added"],
        "errors": r["errors"],
        "open": [{"id": p["id"], "kind": p["kind"], "title": AG._prop_title(p)} for p in opens],
        "where": "网页 → 排班智能体首页 → “待你确认”",
    }, ensure_ascii=False, indent=2))
    sys.exit(0 if not r["errors"] else 1)


def cmd_show(args):
    store, week, ds = resolve_ds(args)
    data = AG.load(ds)
    props = [p for p in data.get("proposals", []) if p.get("status") == "open"]
    log = AG.desk_log(ds)
    desk = [m for m in log.get("messages", []) if m.get("staged") and m.get("status") == "open"]
    try:
        k = A.overview(ds)["kpi"]
    except Exception:
        k = {}
    print(json.dumps({
        "dataset": ds,
        "kpi": k,
        "managerOpen": [{"id": p["id"], "kind": p["kind"], "title": AG._prop_title(p), "time": p.get("time")} for p in props],
        "deskOpen": [{"id": m["id"], "time": m.get("t"), "text": m.get("text"), "items": [x.get("label") for x in m.get("staged", [])]} for m in desk],
    }, ensure_ascii=False, indent=2))


def cmd_notice(args):
    store, week, ds = resolve_ds(args)
    pend = A.pending_replies(ds)
    i = (args.id or "").strip().upper()
    r = next((x for x in pend if x["id"] == i), None)
    if not r:
        fail("%s 不在这一周要联系顾客的名单里" % i)
    print(json.dumps({"id": i, "customer": r.get("c"), "text": AG._engine().notice_text(r)}, ensure_ascii=False, indent=2))


def cmd_desk_reply(args):
    store, week, ds = resolve_ds(args)
    i = (args.id or "").strip().upper()
    if not i:
        fail("要写是哪一位：--id A0004")
    ans = str(args.answer or "").strip()
    if ans == "yes":
        ans = "1"
    if ans not in ("1", "2", "3", "no", "wait", "pref"):
        fail("--answer 只能是 1 / 2 / 3 / no / wait / pref")
    item = {"id": i, "answer": ans, "said": args.said or "", "pref": args.pref or args.said or "",
            "insist": bool(args.insist)}
    if args.dates:
        item["dates"] = [x.strip() for x in args.dates.split(",") if x.strip()]
    for k in ("from", "to", "at"):
        v = getattr(args, k)
        if v:
            item[k] = v
    if args.anytime:
        item["anytime"] = True

    pend = A.pending_replies(ds)
    if not pend:
        fail("这一周现在没有要联系顾客的单。先把店长的处理建议采纳，缺口交给客服后才会出现。")
    problems: list[str] = []
    clean = A.clean_replies([item], pend, problems)
    if not clean:
        log = AG.desk_log(ds)
        bl = log.setdefault("blocked", {})
        for x in problems:
            m = re.match(r"^(A\d{4})：(.+)$", x)
            if m:
                bl[m.group(1)] = m.group(2)[:80]
        AG._desk_save(ds, log)
        print(json.dumps({"ok": False, "staged": 0, "problems": problems,
                          "hint": "这一单没有整理进确认框。把原因和能约的时间告诉客服，请客服当场问顾客；顾客坚持再加 --insist。"},
                         ensure_ascii=False, indent=2))
        sys.exit(1)

    sent = {r["id"]: r.get("sent") for r in pend}
    staged = [dict(c, type="reply", needContact=not sent.get(c["id"])) for c in clean if not (c.get("warn") and not c.get("insist"))]
    skipped = [c for c in clean if c.get("warn") and not c.get("insist")]
    if not staged:
        print(json.dumps({"ok": False, "staged": 0, "problems": problems, "skipped": [c["id"] for c in skipped],
                          "hint": "顾客说的时间约不上，先问顾客换不换；顾客坚持再加 --insist 照记。"}, ensure_ascii=False, indent=2))
        sys.exit(1)

    log = AG.desk_log(ds)
    lines = []
    if problems:
        lines.append("要先问清楚：\n" + "\n".join("· " + x for x in problems))
    lines.append("下面 %d 件待你核对，点“确认”才记下。" % len(staged))
    if any(x.get("needContact") for x in staged):
        lines.append("还没标“已联系”的，确认时会先记为已联系（先联系、后记回复）。")
    text = "\n".join(lines)
    am = {"id": uuid.uuid4().hex[:8], "role": "assistant", "text": text, "t": now(),
          "source": "Harness 智能体", "steps": ["读技能：记录顾客回复", "程序核对顾客说的时间"], "staged": staged, "status": "open"}
    # 同一位顾客只保留最新一张待确认卡：旧的同一单撤掉，避免客服点两次记两遍
    new_ids = {s["id"] for s in staged}
    for old in log.get("messages") or []:
        if old.get("status") == "open" and old.get("staged"):
            keep = [x for x in old["staged"] if x.get("id") not in new_ids]
            if len(keep) != len(old["staged"]):
                old["staged"] = keep
                if not keep:
                    old["status"] = "cancelled"
    log["messages"] = (log.get("messages") or []) + [am]
    bl = log.setdefault("blocked", {})
    for x in problems:
        m = re.match(r"^(A\d{4})：(.+)$", x)
        if m:
            bl[m.group(1)] = m.group(2)[:80]
    for s in staged:
        bl.pop(s["id"], None)
    AG._desk_save(ds, log)
    print(json.dumps({
        "ok": True, "staged": len(staged), "problems": problems,
        "items": [{"id": x["id"], "customer": x.get("customer"), "label": x["label"], "meaning": x.get("meaning"),
                   "check": x.get("check"), "needContact": x.get("needContact")} for x in staged],
        "where": "网页 → 客服助手 → 待核对卡片 → 点“确认”",
    }, ensure_ascii=False, indent=2))


def cmd_desk_show(args):
    store, week, ds = resolve_ds(args)
    log = AG.desk_log(ds)
    msgs = [m for m in log.get("messages", []) if m.get("staged")]
    print(json.dumps({"dataset": ds, "messages": [{"id": m["id"], "status": m.get("status"), "source": m.get("source"),
                                                   "text": m.get("text"), "items": [x.get("label") for x in m.get("staged", [])]}
                                                  for m in msgs[-10:]]}, ensure_ascii=False, indent=2))


def cmd_start(args):
    """只在这一周还没排过时用：从收件箱读表、排出 V1 草稿。店长明确说“排这一周”才运行。"""
    store, week, ds = resolve_ds(args)
    if (A.ROOT / "结果" / ds / "state.json").exists():
        fail("这一周已经排过草稿。要重新导入/重排，请在网页上操作，或先让店长确认覆盖。")
    if args.file:
        f = A.INBOX / store / args.file
    else:
        cands = [x for x in A.inbox_files(store) if x.get("week") == week and x.get("ok")]
        if not cands:
            fail("收件箱里没有 %s 这一周能读的表。把表放进 预约表收件箱/%s/，或在网页“导入预约表”上传。" % (week, store))
        f = A.INBOX / store / cands[-1]["file"]
    if not f.exists():
        fail("找不到收件箱里的文件：%s" % f.name)
    raw = f.read_bytes()
    res = A._importer().parse_file(raw, f.name, A._projects(store))
    if not res.get("ok"):
        fail("这张表读不懂：%s" % "；".join(res.get("errors", [])[:3]))
    if res.get("week_start") != week:
        fail("这张表是 %s 那一周，不是 %s" % (res.get("week_start"), week))
    out = A.import_week(store, res, f.name, raw, "Harness 智能体按店长要求导入")
    if not out.get("ok"):
        fail("导入失败：%s" % out.get("error"))
    k = A.overview(ds)["kpi"]
    print(json.dumps({"ok": True, "dataset": ds, "file": f.name, "label": out.get("label"), "count": out.get("count"), "kpi": k},
                     ensure_ascii=False, indent=2))


def cmd_calendar(args):
    store, week, ds = resolve_ds(args)
    print(json.dumps(AG.desk_calendar(ds), ensure_ascii=False, indent=2))


def cmd_check(args):
    store, week, ds = resolve_ds(args)
    ctx = _desk_ctx(store, week, ds)
    dates = [x.strip() for x in (args.dates or "").split(",") if x.strip()]
    kw = {}
    for k in ("from", "to", "at"):
        v = getattr(args, k)
        if v:
            kw[k] = v
    if args.anytime:
        kw["anytime"] = True
    r = AG.d_check_time(ctx, appointment=(args.id or "").upper(), said=args.said or "", dates=dates, **kw)
    r["note"] = "只查不记；要记下，请用 agent_cli.py desk-reply ..."
    print(json.dumps(r, ensure_ascii=False, indent=2))


def cmd_rules(args):
    store, week, ds = resolve_ds(args)
    ctx = _desk_ctx(store, week, ds)
    r = AG.d_rules(ctx, args.keyword or "")
    if args.keyword:
        r["rules"] = r["rules"][:12]
    print(json.dumps(r, ensure_ascii=False, indent=2))


def cmd_progress(args):
    store, week, ds = resolve_ds(args)
    print(json.dumps(AG.desk_progress(ds), ensure_ascii=False, indent=2))


def cmd_mode(args):
    p = A.ROOT / "运行模式.txt"
    if args.what == "harness":
        p.write_text("harness\n", encoding="utf-8")
        print("已切到 Harness 模式：网页只做看板和拍板，对话在 Harness 窗口。")
    elif args.what == "web":
        p.unlink(missing_ok=True)
        print("已切回网页自带智能体模式（需要 API Key 或固定流程）。")
    else:
        print("现在：%s" % ("Harness 模式" if A.harness_mode() else "网页自带智能体模式"))


def main():
    ap = argparse.ArgumentParser(description="Harness 智能体 → 网页工作台的桥")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--store", help="S01 / S02 / S03")
        p.add_argument("--week", help="周一日期 YYYY-MM-DD")
        p.add_argument("--dataset", help="数据集编号，如 S01-20261109")

    p = sub.add_parser("weeks", help="看这家店有哪些周、排到哪一步")
    p.add_argument("--store", required=True)
    p.set_defaults(func=cmd_weeks)

    p = sub.add_parser("start", help="这一周还没排过时：从收件箱读表、排出 V1 草稿")
    common(p)
    p.add_argument("--file", help="收件箱里的文件名；不写就用这一周最新那张")
    p.set_defaults(func=cmd_start)

    p = sub.add_parser("calendar", help="看日历：正在排哪一周、往后几周每天几号、哪天闭店、哪周已导入")
    common(p)
    p.set_defaults(func=cmd_calendar)

    p = sub.add_parser("check", help="只查不记：顾客想要的时间能不能约")
    common(p)
    p.add_argument("--id", required=True)
    p.add_argument("--said", help="顾客原话")
    p.add_argument("--dates", help="翻译后的日期，逗号分隔 YYYY-MM-DD")
    p.add_argument("--from", dest="from", help="最早几点，如 14:00")
    p.add_argument("--to", dest="to", help="最晚几点前做完，如 16:00")
    p.add_argument("--at", help="确切开始时间，如 16:00")
    p.add_argument("--anytime", action="store_true")
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("rules", help="查规则原文")
    common(p)
    p.add_argument("--keyword", help="关键词或规则编号")
    p.set_defaults(func=cmd_rules)

    p = sub.add_parser("progress", help="客服这一周的目标和进度")
    common(p)
    p.set_defaults(func=cmd_progress)

    p = sub.add_parser("show", help="看现在有哪些待确认")
    common(p)
    p.set_defaults(func=cmd_show)

    p = sub.add_parser("propose", help="提交店长要拍板的建议（只写待确认）")
    common(p)
    p.add_argument("--items", help="JSON 数组，或用下面的快捷参数")
    p.add_argument("--resolve", action="append", help="缺口处理：编号|选项|理由")
    p.add_argument("--apply-plan", action="append", help="临时变动方案：A|理由（要配 --event）")
    p.add_argument("--event", help="临时变动的原始说法，如 leave E02 周四 全天")
    p.add_argument("--publish", action="append", help="建议发布：理由")
    p.add_argument("--reimport", action="append", help="重新导入：文件名|理由")
    p.set_defaults(func=cmd_propose)

    p = sub.add_parser("notice", help="生成某位顾客的改约通知文字")
    common(p)
    p.add_argument("--id", required=True)
    p.set_defaults(func=cmd_notice)

    p = sub.add_parser("desk-reply", help="客服整理顾客回复，放进待确认卡片")
    common(p)
    p.add_argument("--id", required=True, help="预约编号 A0004 或顾客编号 C026")
    p.add_argument("--answer", required=True, help="1/2/3/no/wait/pref")
    p.add_argument("--said", help="顾客原话（pref 时）")
    p.add_argument("--dates", help="翻译后的日期，逗号分隔 YYYY-MM-DD")
    p.add_argument("--from", dest="from", help="最早几点，如 14:00")
    p.add_argument("--to", dest="to", help="最晚几点前做完，如 16:00")
    p.add_argument("--at", help="确切开始时间，如 16:00")
    p.add_argument("--anytime", action="store_true", help="顾客说几点都行")
    p.add_argument("--pref", help="方便时间的文字说法（没有 dates 时用）")
    p.add_argument("--insist", action="store_true", help="程序说约不上、顾客仍坚持这个时间")
    p.set_defaults(func=cmd_desk_reply)

    p = sub.add_parser("desk-show", help="看客服这边有哪些待确认卡片")
    common(p)
    p.set_defaults(func=cmd_desk_show)

    p = sub.add_parser("mode", help="切换 运行模式：harness / web")
    p.add_argument("what", choices=["harness", "web", "show"])
    p.set_defaults(func=cmd_mode)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()

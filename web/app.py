#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""听澜 · 门店排班工作台（本地网页版）

只依赖 Python 自带库：
  python3 web/app.py --port 8899
浏览器打开 http://127.0.0.1:8899

后端只做三件事：
  1. 读 结果/<门店>/state.json 给前端展示；
  2. 把改班、改约、发布等操作转交 paiban.py；
  3. 把一句话转交 nl_assistant.py，再交给 paiban.py 重排。
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import csv
import datetime as dt
import json
import os
import re
import secrets
import subprocess
import io
import shutil
import sys
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
WEB = Path(__file__).resolve().parent
STATIC = WEB / "static"
PY = sys.executable
BASE_STORES = ("S01", "S02", "S03")
DATA = ROOT / "数据"
IMPORT_LOG = DATA / "导入记录.csv"
ARCHIVE = ROOT / "版本档案"
# 预约表收件箱：默认在程序文件夹里；设了 PAIBAN_INBOX 就读那个文件夹（12 月测试版用它把收件箱放到最外层）
INBOX = Path(os.environ["PAIBAN_INBOX"]) if os.environ.get("PAIBAN_INBOX") else ROOT / "预约表收件箱"
DEMO_INIT = ROOT / "演示初始数据"
DEMO_BACKUP = ROOT / "演示重置备份"
IMPORT_RE = re.compile(r"^S0[1-3]-\d{8}(-\d+)?$")
SESSIONS: dict[str, dict] = {}
LOGIN_CODE = os.environ.get("PAIBAN_LOGIN_CODE", "11")
# 规则 I1 同店隔离：登录哪家店就只能看、只能改哪家店（侧栏不再能切店）。默认打开。
# 演示时默认关着，方便一个人在三家店之间切换。
STRICT_STORE = os.environ.get("PAIBAN_STRICT_STORE", "1") != "0"     # 12-05 起默认打开；要临时关掉（演示时切店）设 PAIBAN_STRICT_STORE=0


def harness_mode() -> bool:
    """项目根目录的 运行模式.txt 里写 harness 时：网页只做看板和拍板，对话交给 Harness 窗口里的智能体。"""
    try:
        return (ROOT / "运行模式.txt").read_text(encoding="utf-8").strip().lower() in ("harness", "1", "智能体")
    except Exception:
        return False


def _store_allowed(sess: dict, store) -> bool:
    return not STRICT_STORE or not store or str(store)[:3] == sess.get("store")


class AuthError(Exception):
    pass


# ---------------------------------------------------------------------------
# 数据读取
# ---------------------------------------------------------------------------

def _read_csv(path: Path) -> list[dict]:
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def _child_env() -> dict:
    """网页进程是唯一能执行“改班表/记录”的地方：人点了确认，才给子进程带上这个闸门变量。
    智能体在 Harness 里直接跑 paiban.py 时没有它，只能提交“待确认”。"""
    env = dict(os.environ)
    env["PAIBAN_HUMAN_CONFIRMED"] = "1"
    return env


def _run(args: list[str]) -> tuple[int, str]:
    proc = subprocess.run([PY] + args, cwd=str(ROOT), capture_output=True, text=True, env=_child_env())
    return proc.returncode, ((proc.stdout or "") + (proc.stderr or "")).strip()


def _run_json(args: list[str]) -> tuple[int, str, str]:
    proc = subprocess.run([PY] + args, cwd=str(ROOT), capture_output=True, text=True, env=_child_env())
    return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()


def _state_path(store: str) -> Path:
    return ROOT / "结果" / store / "state.json"


def _unscheduled_msg(store: str) -> str:
    """还没排班时，说清楚门店里现在放的是哪份预约表。"""
    if not (DATA / store).is_dir():
        base, _, raw = store.partition("-")
        wk = "%s-%s-%s" % (raw[:4], raw[4:6], raw[6:8]) if len(raw) >= 8 else ""
        try:
            hit = next((x for x in inbox_files(base) if x.get("week") == wk and x.get("ok")), None)
        except Exception:
            hit = None
        if hit:
            return "%s %s 这一周的表在收件箱里：%s。点“用这份预约排出 V1 草稿”，会先导入再排。" % (
                base, _week_range(wk) if wk else "", hit["file"])
        return "%s %s 这一周还没有预约表。把表放进“预约表收件箱/%s”，智能体会自己读。" % (base, _week_range(wk) if wk else "", base)
    f = DATA / store / "预约明细.csv"
    try:
        rows = _read_csv(f)
    except Exception:
        rows = []
    if not rows:
        return "门店里还没有预约表，先导入一份。"
    days = sorted({r.get("日期", "") for r in rows if r.get("日期")})
    hist = DATA / store / "历史预约表"
    src = "最近导入的" if hist.exists() and any(hist.iterdir()) else "系统自带的模拟"
    return "门店里现在放着一份%s预约表：%s 至 %s，共 %d 张，还没有排班。可以直接用它排出第一版，也可以先导入你自己的预约表。" % (
        src, days[0][5:], days[-1][5:], len(rows))


def read_state(store: str) -> dict:
    if store not in BASE_STORES and not IMPORT_RE.match(store):
        raise ValueError("门店编号不对")
    path = _state_path(store)
    if not path.exists():
        raise FileNotFoundError(_unscheduled_msg(store))
    return json.loads(path.read_text(encoding="utf-8"))


def _shift_hours(store: str) -> dict:
    path = ROOT / "数据" / store / "班次定义.csv"
    try:
        return {r["班次"]: float(r["工时"]) for r in _read_csv(path)}
    except Exception:
        return {"全班": 7, "早班": 4, "中班": 4}


def _staff_roles(store: str) -> dict:
    path = ROOT / "数据" / store / "员工.csv"
    try:
        return {r["员工编号"]: r.get("岗位", "") for r in _read_csv(path)}
    except Exception:
        return {}


def _status_text(st: dict) -> str:
    if st.get("published") and not st.get("dirty"):
        return "已发布 V%s" % st.get("pubVer")
    if st.get("published"):
        return "V%s 草稿 · 已发布 V%s" % (st.get("ver"), st.get("pubVer"))
    return "V%s 草稿 · 未发布" % st.get("ver")


def overview(store: str) -> dict:
    st = read_state(store)
    cur = st["cur"]
    days = sorted(cur["s"].keys())
    staff_ids = list(cur["s"][days[0]].keys()) if days else []
    roles = _staff_roles(store)
    shift_hours = _shift_hours(store)

    # 直接用排班程序自己的工时口径，避免前端另算一套。
    sat_close, close = 750, 1050
    settings = {}
    try:
        import sys as _sys
        if str(ROOT) not in _sys.path:
            _sys.path.insert(0, str(ROOT))
        import paiban as engine
        store_data = engine.load_store(store)
        hours = {e["id"]: engine.hours_cur(store_data, cur, e["id"]) for e in store_data["staff"]}
        sat_close = store_data.get("satClose", sat_close)
        close = store_data.get("close", close)
        settings = store_data.get("settings") or {}
    except Exception:
        hours = {sid: 0.0 for sid in staff_ids}
        for day in days:
            for sid, shift in cur["s"][day].items():
                hours[sid] = hours.get(sid, 0.0) + shift_hours.get(shift, 0)

    appts = sorted(cur["a"], key=lambda a: (a["date"], a["t"]))
    board = {}
    for day in days:
        board[day] = {}
        for sid in staff_ids:
            cell_appts = [a for a in appts if a["date"] == day and a.get("p") == sid]
            board[day][sid] = {
                "shift": cur["s"][day].get(sid, "休息"),
                "leave": ("上午请假" if lv[0][0] < 810 else "下午请假") if (lv := [x for x in cur.get("uw", {}).get(day + sid, []) if len(x) > 2 and x[2] == "请假"]) else "",
                "appts": [
                    {"id": a["id"], "occ": a.get("occ", ""), "proj": a.get("proj", ""),
                     "res": a.get("res", ""), "w": a.get("w", ""), "c": a.get("c", ""), "carry": _carry_txt(a)}
                    for a in cell_appts
                ],
            }

    gaps = [
        {"id": a["id"], "date": a["date"], "wd": a["wd"], "occ": a.get("occ", ""),
         "proj": a.get("proj", ""), "customer": a.get("c", ""), "why": a.get("why", ""), "carry": _carry_txt(a),
         "pref": a.get("pref") if isinstance(a.get("pref"), str) else "", "carryInfo": carry_info(a)}
        for a in appts if a.get("res") == "缺口"
    ]
    pending = [a["id"] for a in appts if a.get("res") == "待顾客确认"]
    waitlist = [
        {"id": a["id"], "date": a["date"], "wd": a["wd"], "occ": a.get("occ", ""),
         "proj": a.get("proj", ""), "customer": a.get("c", "")}
        for a in appts if a.get("res") == "候补"
    ]

    log = []
    log_path = ROOT / "结果" / store / "决策记录.csv"
    if log_path.exists():
        log = _read_csv(log_path)[-30:]

    return {
        "store": store,
        "status": _status_text(st),
        "ver": st.get("ver"),
        "pubVer": st.get("pubVer"),
        "published": bool(st.get("published")),
        "dirty": bool(st.get("dirty")),
        "days": [{"date": d, "wd": cur.get("wd", {}).get(d, "") or _wd(d), "holiday": _holiday(store, d)} for d in days],
        "staff": [{"id": s, "role": roles.get(s, ""), "hours": hours.get(s, 0)} for s in staff_ids],
        "shifts": {d: dict(cur["s"][d]) for d in days},
        "board": board,
        "appointments": appts,
        "kpi": {
            "total": len(appts),
            "assigned": sum(1 for a in appts if a.get("res") not in ("缺口", "已取消", "候补", "已顺延") and a.get("p")),
            "carried": sum(1 for a in appts if a.get("res") == "已顺延"),
            "cancelled": sum(1 for a in appts if a.get("res") == "已取消"),
            "waitlist": len(waitlist),
            "gaps": len(gaps),
            "pending": len(pending),
            "toInform": len([r for r in st.get("rebook", []) if r.get("kind") == "inform" and r.get("id") not in pending]),
            "deskUnacked": len([r for r in _safe(lambda: desk_records(st, store), []) if not r.get("acked")]),
        },
        "gaps": gaps,
        "waitlist": waitlist,
        "carriedList": _carried_list(store, appts, st),
        "carriedIn": [dict(carry_info(a), id=a["id"], customer=a.get("c", ""), proj=a.get("proj", ""), wd=a.get("wd", ""), date=a.get("date", ""), occ=a.get("occ", ""))
                      for a in appts if a.get("carry")],
        "incoming": _incoming(store, days),
        "notices": [dict(n, **{"sent": notice_status(store).get(n.get("id"), {}).get("sent", ""), "text": _ntext(n),
                               # 这一单不再给顾客的时间（店长驳回过、顾客拒绝过），客服打电话时心里有数
                               "declinedSlots": ["%s %s %s" % (_wd(x.split("|")[0]), x.split("|")[0][5:], x.split("|")[1][:5])
                                                 for a in cur["a"] if a["id"] == n.get("id") for x in (a.get("declined") or []) if "|" in x]})
                    for n in st.get("rebook", [])],
        "noticeLog": [r for r in log if r.get("环节") == "改约通知"][-12:],
        "deskDone": _safe(lambda: desk_records(st, store), []),
        "pendingEvent": st.get("pending"),
        "log": log,
        "versions": sorted(st.get("VERS", {}).keys(), key=int),
        "settings": {"weekCap": settings.get("weekCap", 44), "cost": settings.get("cost", {}), "area": settings.get("area", "")},
        "closing": {
            "sat": "%02d:%02d" % (sat_close // 60, sat_close % 60),
            "weekday": "%02d:%02d" % (close // 60, close % 60),
        },
    }


def _ntext(n: dict) -> str:
    """通知文字统一由程序生成（网页、客服助手、命令行同一套）"""
    try:
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        import paiban as P
        return P.notice_text(n)
    except Exception:
        return ""


def metrics(store: str) -> dict:
    """经营看板：只读，指标全部由 paiban.dashboard 算（模拟数据，金额为估算）。"""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    import paiban as P
    return P.dashboard(store)


def _safe(fn, dflt):
    try:
        return fn()
    except Exception:
        return dflt


def _wd(date_str: str) -> str:
    import datetime as dt
    return "周" + "一二三四五六日"[dt.date.fromisoformat(date_str).weekday()]


# ---------------------------------------------------------------------------
# 业务动作
# ---------------------------------------------------------------------------

def _require_manager(role: str):
    if role != "manager":
        raise PermissionError("只有店长可以执行这个操作")


def action_schedule(body: dict, role: str) -> dict:
    """门店还没排过班时，按先约先得排出 V1 草稿（已有班表的不覆盖）。
    如果这一周的表还在收件箱里、没导入，先自动导入再排——空页面的绿色按钮就点这一下。"""
    _require_manager(role)
    store = str(body.get("store", ""))
    if store not in BASE_STORES and not IMPORT_RE.match(store):
        raise ValueError("门店编号不对")
    if _state_path(store).exists():
        raise ValueError("这家门店已经排过班了")
    if not (DATA / store).is_dir() and store not in BASE_STORES:
        base, _, raw = store.partition("-")
        wk = "%s-%s-%s" % (raw[:4], raw[4:6], raw[6:8]) if len(raw) >= 8 else ""
        hit = next((x for x in inbox_files(base) if x.get("week") == wk and x.get("ok")), None)
        if hit:
            f = INBOX / base / hit["file"]
            rawbytes = f.read_bytes()
            res = _importer().parse_file(rawbytes, f.name, _projects(base))
            if not res.get("ok"):
                raise ValueError("这张表读不懂：" + "；".join(res.get("errors", [])[:3]))
            out = import_week(base, res, f.name, rawbytes, "店长从空页面导入并排班")
            if not out.get("ok"):
                raise ValueError(out.get("error") or "导入失败")
            return {"ok": True, "output": "已从收件箱导入 %s，并排出 V1 草稿（%d 张预约）。" % (hit["file"], out.get("count") or 0)}
    code, out = _run(["paiban.py", "schedule", store])
    return {"ok": code == 0, "output": out}


def action_resolve(body: dict, role: str) -> dict:
    _require_manager(role)
    store, appt, choice = body.get("store"), body.get("id"), body.get("choice")
    if choice not in ("keep", "r1", "r2", "r3", "next", "skip", "back"):
        raise ValueError("处理方式不对")
    code, out = _run(["paiban.py", "resolve", store, appt, choice])
    return {"ok": code == 0, "output": out}


def _require_frontdesk(role: str):
    if role != "staff":
        raise PermissionError("改约通知由客服处理，店长这里只同步查看进度")


def _notice_path(store: str) -> Path:
    return ROOT / "结果" / store / "通知进度.json"


def notice_status(store: str) -> dict:
    """客服对每条改约通知的处理进度（谁、什么时候发出），店长端据此同步显示。"""
    p = _notice_path(store)
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    except Exception:
        return {}


def _append_log(store: str, part: str, text: str):
    """和 paiban.py 的决策记录同一格式，补记网页上的客服动作。"""
    st = read_state(store)
    ver = "V%s%s" % (st.get("ver"), "（已发布）" if st.get("published") and not st.get("dirty") else "（草稿）")
    path = ROOT / "结果" / store / "决策记录.csv"
    new = not path.exists()
    with open(path, "a", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["时间", "环节", "内容", "班表版本"])
        w.writerow([dt.datetime.now().strftime("%Y-%m-%d %H:%M"), part, text, ver])


def _log_import_before_schedule(store: str):
    """排班（schedule --reset）先写了“排班”一行，导入那行只能事后补；把刚补的“导入”挪到这一轮“排班”前面，决策记录按发生顺序读：先导入、再排班。"""
    path = ROOT / "结果" / store / "决策记录.csv"
    try:
        rows = list(csv.reader(open(path, encoding="utf-8-sig")))
        if len(rows) < 3 or rows[-1][1] != "导入":
            return
        imp = rows.pop()
        idx = max(i for i, r in enumerate(rows) if len(r) > 1 and r[1] == "排班")
        rows.insert(idx, imp)
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            csv.writer(f).writerows(rows)
    except Exception:
        pass


def action_notice_sent(body: dict, role: str) -> dict:
    _require_frontdesk(role)
    store, appt = str(body.get("store", "")), str(body.get("id", ""))
    st = read_state(store)
    r = next((x for x in st.get("rebook", []) if x.get("id") == appt), None)
    if not r:
        raise ValueError("%s 没有待发送的改约通知" % appt)
    status = notice_status(store)
    now = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    status[appt] = {"sent": now, "by": "客服"}
    _notice_path(store).write_text(json.dumps(status, ensure_ascii=False, indent=1), encoding="utf-8")
    _append_log(store, "改约通知", "%s 客服已联系顾客 %s（通知已发），等顾客回复" % (appt, r.get("c", "")))
    try:
        _agent()._export_tables(store)
    except Exception:
        pass
    return {"ok": True, "sent": now}


def action_reply(body: dict, role: str) -> dict:
    _require_frontdesk(role)
    store, appt, answer = body.get("store"), body.get("id"), str(body.get("answer") or "")
    if answer not in ("yes", "no", "wait", "1", "2", "3", "pref"):
        raise ValueError("回复只能是：选第 1/2/3 个时段、都不行、愿意候补、顾客说了方便的时间")
    pref = str(body.get("pref") or "").strip()[:60]
    if answer == "pref" and not pref:
        raise ValueError("请写上顾客方便的时间，比如：周三上午")
    if not notice_status(store).get(appt, {}).get("sent"):
        # 规则 W8：先联系顾客，再记顾客选了哪个——没联系过，不可能知道顾客改到什么时候
        raise ValueError("%s 还没标记“已联系顾客”。先把通知发给顾客或打电话联系上，点“已联系顾客”，再记顾客的回复" % appt)
    declined = []
    if answer in ("no", "wait", "pref"):
        try:
            r = next((r for r in read_state(store).get("rebook", []) if r.get("id") == appt), None)
            if r and not r.get("kind"):
                declined = r.get("opts") or [r.get("to")]
        except Exception:
            declined = []
    said = str(body.get("said") or "").strip()[:80]
    code, out = _run(["paiban.py", "reply", store, appt, answer] + ([pref] if answer == "pref" else []) + (["--anyway"] if answer == "pref" and body.get("force") else [])
                     + (["--said", said] if answer == "pref" and said and said != pref else []))
    if code == 0:
        for to in declined:
            try:
                _agent().note_declined(store, appt, to)
            except Exception:
                pass
    if code == 0:
        _after_reply(store, appt, out)
    return {"ok": code == 0, "output": out}


def _after_reply(store: str, appt: str, out: str):
    """记完一条：通知已经结束的，清掉“已发送”标记；再让智能体跟进（不同意的重新给建议，都排好了就提醒店长发布）"""
    if not any(r.get("id") == appt for r in read_state(store).get("rebook", [])):
        status = notice_status(store)
        if appt in status:
            status.pop(appt, None)
            _notice_path(store).write_text(json.dumps(status, ensure_ascii=False, indent=1), encoding="utf-8")
    _agent_followup(store)
    for other in set(re.findall(r"【写入其他周】(\S+)", out or "")):
        _agent_followup(other)       # 写进了以后那周：那周的智能体也跟进一下（比如排不上就提建议）


def _agent_followup(ds: str):
    """客服记录了顾客回复后，让智能体看一眼：不同意的重新给建议，全部处理完就提醒店长发布。"""
    try:
        week = _dataset_week(ds)
        if week:
            return _agent().followup(ds[:3], week)
    except Exception:
        pass
    return ""


def pending_replies(store: str) -> list:
    """客服现在要问顾客的通知：这一周的，加上从别的周约到这周的（src 是记录要写回的那一周）"""
    pend = [dict(r, src=store) for r in read_state(store).get("rebook", [])]
    try:
        seen = {r["id"] for r in pend}
        pend += [r for r in (overview(store).get("incoming") or []) if r.get("id") not in seen]
    except Exception:
        pass
    return pend


def _pref_text(part: str) -> str:
    """一句话里有“哪天 / 几点”的，把顾客说的方便时间那部分留下（去掉编号、“打过电话了”这类话），交给程序去听懂、去查"""
    if not re.search(r"(?:周|星期|礼拜)[一二三四五六日天]|工作日|平日|上午|早上|中午|下午|晚上|\d{1,2}\s*[点:：时]|[一二两三四五六七八九十]\s*点|\d{1,2}\s*[-月/]\s*\d{1,2}|\d{1,2}\s*[号日]|十?[一二三四五六七八九十]\s*号|个月|明天|后天|下周|下下周|这周|本周|原来的?时间|原时间|同一时间", part):
        return ""
    t = re.sub(r"[AC]\d{3,4}", " ", part.upper())
    t = re.sub(r"打过电话了?|打了电话|电话打了|联系上了?|联系过了?|已联系|发了通知|通知发了|已经|坚持|就要|一定要", " ", t)
    t = re.sub(r"^[\s，,]*(顾客|客户|客人)?(他|她)?(说|偏好|比较)*", "", t.strip())
    t = re.sub(r"(比较)?(方便|有空|有时间)?[，,\s]*(你们?|你去|帮忙)?(安排|看着办)?(一下)?吧?[。！!]*$", "", t.strip())
    return re.sub(r"\s+", " ", t).strip(" ，,。;；")


def clean_replies(replies, pend: list, problems=None) -> list:
    """大模型或本地规则理解出来的回复，逐条核对：编号必须在待回复里、选的第几个必须存在、方便的时间必须听得懂"""
    P = None
    try:
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        import paiban as P
    except Exception:
        P = None
    by_c = {r.get("c"): r["id"] for r in pend}
    ids = [r["id"] for r in pend]
    clean, seen = [], set()
    for r in replies or []:
        rid = str(r.get("id") or "").upper()
        if rid not in ids:
            rid = by_c.get(str(r.get("id") or "").upper(), "")
        ans = str(r.get("answer") or "")
        ans = "1" if ans == "yes" else ans
        if rid not in ids or rid in seen or ans not in ("1", "2", "3", "no", "wait", "pref"):
            continue
        p = next(x for x in pend if x["id"] == rid)
        opts = p.get("opts") or [p.get("to")]
        if ans.isdigit() and int(ans) > len(opts):
            continue
        if ans in ("wait", "pref") and p.get("kind") == "back":
            continue
        if p.get("kind") == "ask" and ans not in ("pref", "no"):
            if problems is not None:
                problems.append("%s：这一单是问顾客哪些时间方便，请记顾客说的方便时间（比如“周四下午”），或者顾客不约了" % rid)
            continue
        if p.get("kind") in ("inform", "next") and ans == "wait":
            ans = "no"
        closed_wait = ans == "wait" and p.get("noWait")
        if closed_wait:
            ans = "no"           # 原来那天闭店，候补等不到：按“都不方便”记，智能体会建议顺延或别的做法
        pref = str(r.get("pref") or r.get("said") or "").strip()[:60]
        said = str(r.get("said") or pref).strip()[:80]
        chk = None
        ai = {k: r.get(k) for k in ("dates", "from", "to", "at", "anytime")} if r.get("dates") else None
        if ans == "pref":
            if not pref and not ai:
                continue
            try:
                chk = P.pref_check(p.get("src") or "", rid, said, ai) if P else None     # 大模型翻译好的时间：程序只核对
            except SystemExit:
                chk = None
            if chk and chk.get("understood") and ai:
                pref = chk["canon"]               # 记下的是程序核对过的标准说法；原话另存
            if chk and not chk["understood"]:
                if problems is not None:
                    problems.append("%s：%s" % (rid, chk["msg"]))
                continue
        seen.add(rid)
        if chk and not chk["ok"] and problems is not None and not r.get("insist"):
            problems.append("%s：%s。先问顾客换不换；顾客坚持就说“%s 顾客坚持这个时间”" % (rid, chk["msg"], rid))
        clean.append({"id": rid, "answer": ans, "pref": pref if ans == "pref" else "", "said": said if ans == "pref" else "",
                      "meaning": (chk or {}).get("canon", "") if ans == "pref" else "", "byAI": bool(ai),
                      "src": p.get("src") or "", "customer": p.get("c"),
                      "check": chk["msg"] if chk else "", "warn": bool(chk and not chk["ok"]), "insist": bool(r.get("insist")),
                      "to": opts[int(ans) - 1] if ans.isdigit() else "",
                      "label": reply_label(ans, p, pref) + ("（原来那天公众假期闭店，候补等不到，按都不方便记）" if closed_wait else "")})
    return clean


def understand_replies(body: dict, role: str) -> dict:
    """客服说一句“A0044、A0034 同意了，A0035 不同意”，先理解成一条条回复给客服确认，不直接写。"""
    _require_frontdesk(role)
    store, text = str(body.get("store") or ""), str(body.get("text") or "").strip()
    if not text:
        raise ValueError("先说一句顾客的回复")
    pend = pending_replies(store)
    if not pend:
        return {"ok": True, "replies": [], "unclear": "现在没有在等顾客回复的改约。", "source": ""}
    ids = [r["id"] for r in pend]
    replies, source, note = None, "本地规则", ""
    try:
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        import nl_assistant
        cfg = nl_assistant.llm_config()
    except Exception:
        cfg = None
    if cfg:
        try:
            replies = _llm_replies(cfg, text, pend)
            source = "大模型解析"
        except Exception as e:
            note = str(e)[:80]
            replies = None
    if replies is None:
        replies = _rule_replies(text, pend)
    clean = clean_replies(replies, pend)
    seen = {r["id"] for r in clean}
    left = [i for i in ids if i not in seen]
    unclear = "" if clean else "没听出是哪几单、顾客选了哪个。可以这样说：A0044 选第 2 个，A0035 都不行但愿意候补，A0036 顾客说周四上午方便。"
    return {"ok": True, "replies": clean, "left": left, "unclear": unclear, "source": source, "llmNote": note}


def reply_label(ans: str, p: dict, pref: str = "") -> str:
    opts = p.get("opts") or [p.get("to")]
    if ans == "pref":
        return "按顾客说的方便时间排：能约就直接排，约不上就回到缺口"
    if p.get("kind") == "ask":
        return "顾客不约了，这单取消"
    if p.get("kind") == "inform":
        return "已告诉顾客 %s，顾客说可以" % _slot_cn(opts[0]) if ans.isdigit() else "顾客说这个时间不方便，回到缺口重新想办法"
    if ans.isdigit():
        if p.get("kind") == "back":
            return "按候补的原时间来"
        if p.get("kind") == "next":
            return ("同意约到 %s" if p.get("pref") or p.get("checked") else "同意顺延到下周（班表排好后再告诉确切时间，尽量 %s）") % _slot_cn(opts[0])
        return "同意改到 %s" % _slot_cn(opts[int(ans) - 1]) if len(opts) == 1 else "选第 %s 个：%s" % (ans, _slot_cn(opts[int(ans) - 1]))
    if ans == "wait":
        return "都不方便，愿意候补原时段"
    if p.get("kind") == "next":
        return "不想等到下周"
    return "不再需要，取消" if p.get("kind") == "back" else "给的时段都不方便"


def _slot_cn(v: str) -> str:
    if not v or "|" not in v:
        return v or ""
    d, t = v.split("|", 1)
    return "%s %s %s" % (_wd(d), d[5:], t)


_ORD = {"一": "1", "1": "1", "二": "2", "两": "2", "2": "2", "三": "3", "3": "3"}


def _rule_replies(text: str, pend: list) -> list:
    ids = [r["id"] for r in pend]
    c2id = {r.get("c"): r["id"] for r in pend}
    t = text.upper()
    if re.search(r"(都|全部|全都)(同意|可以|没问题)", text) and not re.search(r"不同意|拒绝|不方便|不行|候补", text):
        return [{"id": i, "answer": "yes"} for i in ids]
    out = []
    # 按标点切成几段，每段里出现的编号跟这段的“同意/不同意”走；“都”字段落适用于前面列出的所有编号
    parts = re.split(r"[，,。；;\n]", t)
    carry, last = [], []
    for part in parts:
        found = re.findall(r"A\d{4}|C\d{3}", part)
        refs = [c2id.get(x, x) for x in found]
        if not refs and not carry and last and re.search(r"候补|等原来|等原时间|原来的时间.{0,4}(等|空)|排队", part):
            # “A0034 都不方便，愿意等原来的时间”：后半句补充说明前一句的那几单
            for o in out:
                if o["id"] in last:
                    o["answer"] = "wait"
            continue
        wait = re.search(r"候补|等原来|等原时间|原来的时间.{0,4}(等|空)|排队", part)
        ordm = re.search(r"第\s*([一二两三123])\s*个|选\s*([一二两三123])(?![0-9号日点])", part)   # “12 号”“十二号”是日期，不是第几个
        pf = _pref_text(part)
        if pf and not ordm and not wait and re.search(r"偏好|方便|有空|有时间|想|希望|能来|可以来|安排|改到|换到|约到|只能|比较好|说|坚持|就要|只要|一定要|非得", part) \
                and not re.search(r"同意|确认|没问题|OK", part):
            last = carry + refs
            for i in last:
                out.append({"id": i, "answer": "pref", "pref": pf, "insist": bool(re.search(r"坚持|就要|一定要", part))})
            carry = []
            continue
        neg = re.search(r"不同意|不可以|不行|拒绝|没同意|不要|不能来|不方便|都不", part)
        pos = re.search(r"同意|可以|行|OK|没问题|确认|选", part)
        if refs and not (neg or pos or wait or ordm):
            carry += refs
            continue
        if wait or ordm or neg or pos:
            if wait:
                ans = "wait"
            elif ordm:
                ans = _ORD.get(next(g for g in ordm.groups() if g), "1")
            else:
                ans = "no" if neg else "yes"
            last = carry + refs
            for i in last:
                out.append({"id": i, "answer": ans})
            carry = []
    return out


def _llm_replies(cfg: dict, text: str, pend: list) -> list:
    import urllib.request
    import nl_assistant
    nl_assistant.llm_tick()
    def line(r):
        opts = r.get("opts") or [r.get("to")]
        if r.get("kind") == "back":
            return "%s：顾客 %s，候补的原时间空出来了：%s（问顾客还来不来）" % (r["id"], r.get("c"), _slot_cn(opts[0]))
        if r.get("kind") == "next":
            return "%s：顾客 %s，这周排不上，问能不能顺延到下周 %s（同意 = \"1\"，不同意 = \"no\"）" % (r["id"], r.get("c"), _slot_cn(opts[0]))
        if r.get("kind") == "ask":
            return "%s：顾客 %s，这周排不开，问顾客哪些时间方便（顾客说了时间 = \"pref\"，顾客不约了 = \"no\"）" % (r["id"], r.get("c"))
        if r.get("kind") == "inform":
            return "%s：顾客 %s，告诉顾客已经排好的时间 %s（顾客说可以 = \"1\"，不方便 = \"no\"，说了别的时间 = \"pref\"）" % (r["id"], r.get("c"), _slot_cn(opts[0]))
        return "%s：顾客 %s，原时间 %s，给顾客的时段：%s" % (r["id"], r.get("c"), _slot_cn(r.get("from")), "；".join("%d. %s" % (k + 1, _slot_cn(x)) for k, x in enumerate(opts)))
    lst = "\n".join(line(r) for r in pend)
    sysmsg = ("你帮听力门店客服记录顾客对改约通知的回复。只能从下面这些待回复的预约里选，不许编造编号：\n%s\n"
              "把客服的话解析成 JSON：{\"replies\":[{\"id\":\"A0044\",\"answer\":\"...\"}]}。answer 只能是："
              "\"1\"/\"2\"/\"3\"（顾客选了第几个时段；只说“同意/可以”就是 \"1\"）、"
              "\"no\"（给的时段都不方便）、\"wait\"（都不方便，但愿意候补原来的时间）、"
              "\"pref\"（顾客说了自己方便的时间，比如“下周四上午”“这周二或周四下午”“11-19 下午”，这时另加字段 \"pref\"，照顾客原话写哪一周（这周/下周/下下周）或几号、星期几、上午/下午/几点，例如 {\"id\":\"A0004\",\"answer\":\"pref\",\"pref\":\"下周四上午\"}；顾客没说哪一周就照原话写，程序会提醒客服再问）。"
              "顾客说了偏好或方便的时间、让门店去安排的，一定是 pref，不是 no。"
              "没提到的预约不要写；听不出顾客选了什么的也不要写。只输出 JSON。") % lst
    payload = {"model": cfg["model"], "temperature": 0, "response_format": {"type": "json_object"},
               "messages": [{"role": "system", "content": sysmsg}, {"role": "user", "content": text}],
               **({"thinking": cfg["thinking"]} if cfg.get("thinking") else {})}
    req = urllib.request.Request(cfg["base_url"] + "/chat/completions", data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                                 headers={"Authorization": "Bearer " + cfg["key"], "Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=cfg.get("timeout", 45)) as r:
        content = json.loads(r.read().decode("utf-8"))["choices"][0]["message"]["content"]
    m = re.search(r"\{.*\}", content, re.S)
    return json.loads(m.group(0)).get("replies", []) if m else []


def action_apply(body: dict, role: str) -> dict:
    _require_manager(role)
    store, plan = body.get("store"), str(body.get("plan", "")).upper()
    if plan not in ("A", "B", "C", "NONE"):
        raise ValueError("方案不对")
    code, out = _run(["paiban.py", "apply", store, plan])
    return {"ok": code == 0, "output": out}


def action_reject(body: dict, role: str) -> dict:
    """店长驳回客服记下的处理（W10）：这单回到没处理完、不能发布，重新找时间后退回给客服；理由必填，建议可写可不写"""
    _require_manager(role)
    store, appt, reason = str(body.get("store") or ""), str(body.get("id") or ""), str(body.get("reason") or "").strip()[:120]
    advice = str(body.get("advice") or "").strip()[:120]
    if not reason:
        raise ValueError("请写一句驳回的理由，客服重新联系顾客时要用")
    # 驳回：这单回到“没处理完”（不能发布），程序重新找时间（驳回的那个时间不再推荐），直接退回给客服重新联系顾客；
    # 客服记下顾客的新回复后，又回到店长“待你确认”，店长再同意，才能发布
    AG = _agent()
    with AG._LOCK:          # 驳回 + 重新交给客服是一件事：中间这一下别让页面刷新时把它当成新缺口去出建议
        AG._RUNNING[store] = "驳回"
    try:
        return _reject_to_desk(store, appt, reason, advice)
    finally:
        with AG._LOCK:
            AG._RUNNING.pop(store, None)


def _reject_to_desk(store, appt, reason, advice):
    code, out = _run(["paiban.py", "reject", store, appt, reason] + (["--advice", advice] if advice else []) + ["--to-gap"])
    how = ""
    if code == 0:
        c1, o1 = _run(["paiban.py", "resolve", store, appt, "r1"])          # 有别的时段：给顾客几个新时段挑
        how = "给顾客几个新时段挑（你驳回的时间不再给）"
        if c1 != 0:
            c1, o1 = _run(["paiban.py", "resolve", store, appt, "ask"])     # 这周找不到别的时段：问顾客哪些时间方便
            how = "这周找不到别的时段，问顾客哪些时间方便"
        if c1 != 0:
            how = "程序没找到能交给客服的做法，这单留在缺口里，请在“待你确认”里处理"
        out += "\n" + o1
        _agent_followup(store)
    msg = ("已驳回 %s（理由：%s）。这单还没处理完、不能发布；已退回给客服重新联系顾客：%s。客服记下顾客的新回复后，会再出现在你的“待你确认”里。" % (appt, reason, how)) if code == 0 else (out.splitlines()[0] if out else "驳回没成功")
    return {"ok": code == 0, "output": out, "message": msg, "followup": ""}


def _log_manager_op(store: str, week: str, kind: str, n: int, what: str = "") -> None:
    """记一笔店长的确认操作（经营看板用来算“人工闸门的工作量”）：一键确认 n 件算 1 次操作。
    只是记录，不影响排班；写失败也不影响确认本身。"""
    try:
        ds = dataset_for(store, week) if week else store
        path = ROOT / "结果" / ds / "店长操作.json"
        ops = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
        ops.append({"time": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "kind": kind, "n": int(n), "what": what[:300]})
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(ops, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:
        pass


def _append_decision(ds: str, point: str, text: str) -> None:
    """往这一周的 决策记录.csv 追加一行（格式和 paiban.py 的 log 一样）"""
    p = ROOT / "结果" / ds / "决策记录.csv"
    try:
        st = read_state(ds)
        ver = "V%d%s" % (st["ver"], "（已发布）" if st["published"] and not st["dirty"] else "（草稿）")
    except Exception:
        ver = ""
    new = not p.exists()
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["时间", "环节", "内容", "班表版本"])
        w.writerow([dt.datetime.now().strftime("%Y-%m-%d %H:%M"), point, text, ver])


def _durfill_path(ds: str):
    return ROOT / "结果" / ds / "补时长核对.json"


def durfill_info(ds: str) -> dict:
    """表里没填时长、按项目口径补上的预约：列出来给店长核对。
    第一次发现时往决策记录写“输入 / 系统处理”，店长点“我已核对”后再写“人确认”。表换了（补的单不同了）就要重新核对。"""
    f = DATA / ds / "预约明细.csv"
    if not f.exists():
        return {"rows": [], "acked": None}
    rows = [{"id": r["预约编号"], "proj": r.get("项目", ""), "dur": r.get("预计时长分钟", ""), "date": r.get("日期", ""), "t": r.get("开始时间", "")}
            for r in _read_csv(f) if r.get("时长来源") == "按项目口径补"]
    if not rows:
        return {"rows": [], "acked": None}
    ids = sorted(r["id"] for r in rows)
    p = _durfill_path(ds)
    try:
        rec = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    except Exception:
        rec = {}
    if rec.get("ids") != ids:      # 新发现（或表换了）：记“输入 / 系统处理”，等店长核对
        what = "；".join("%s（%s %s %s）表里没填预计时长，按项目口径补 %s 分钟（另加准备时间）" % (r["id"], r["date"], r["t"], r["proj"], r["dur"]) for r in rows)
        _append_decision(ds, "数据补全", "输入：%s。系统处理：按项目口径补时长。人确认：待店长核对" % what)
        rec = {"ids": ids, "found": dt.datetime.now().strftime("%Y-%m-%d %H:%M"), "acked": None}
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"rows": rows, "acked": rec.get("acked")}


def durfill_ack(body: dict, role: str) -> dict:
    _require_manager(role)
    ds = dataset_for(str(body.get("store") or ""), str(body.get("week") or ""))
    info = durfill_info(ds)
    if not info["rows"]:
        return {"ok": True, "acked": None}
    p = _durfill_path(ds)
    rec = json.loads(p.read_text(encoding="utf-8"))
    rec["acked"] = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    p.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
    _append_decision(ds, "店长核对", "人确认：按项目口径补的时长已核对（%s）" % "、".join("%s %s %s 分钟" % (r["id"], r["proj"], r["dur"]) for r in info["rows"]))
    _log_manager_op(str(body.get("store") or ""), str(body.get("week") or ""), "核对补时长", len(info["rows"]), "、".join(r["id"] for r in info["rows"]))
    return {"ok": True, "acked": rec["acked"]}


def _ack_path(store: str):
    return ROOT / "结果" / store / "店长核对.json"


def _acks(store: str) -> dict:
    """店长已经核对过的客服记录：{预约编号: 那条记录的时间}。客服之后又记了新的，就要重新核对"""
    try:
        return json.loads(_ack_path(store).read_text(encoding="utf-8")) if store and _ack_path(store).exists() else {}
    except Exception:
        return {}


def unacked_records(store: str) -> list:
    return [r for r in desk_records(read_state(store), store) if not r.get("acked")]


def action_desk_ack(body: dict, role: str) -> dict:
    """店长一键确认客服记下的处理（不同意的先驳回）：确认后才能发布"""
    _require_manager(role)
    store = str(body.get("store") or "")
    recs = desk_records(read_state(store), store)
    want = set(body.get("ids") or [r["id"] for r in recs])
    acks = _acks(store)
    hit = [r for r in recs if r["id"] in want and not r.get("acked")]
    for r in hit:
        acks[r["id"]] = r.get("ackKey") or r.get("at", "")      # 记下“核对的是哪一条记录”（时间 + 序号）
    if hit:
        _log_manager_op(store, "", "一键确认客服记录" if len(hit) > 1 else "确认客服记录", len(hit), "、".join(r["id"] for r in hit))
    _ack_path(store).parent.mkdir(parents=True, exist_ok=True)
    _ack_path(store).write_text(json.dumps(acks, ensure_ascii=False, indent=1), encoding="utf-8")
    if hit:
        try:
            if str(ROOT) not in sys.path:
                sys.path.insert(0, str(ROOT))
            import paiban as P
            P.log(store, read_state(store), "店长核对", "店长确认了客服记下的 %d 单：%s" % (len(hit), "、".join("%s（%s）" % (r["id"], r["result"]) for r in hit)))
        except Exception:
            pass
        said = _agent_followup(store)    # 都确认了：智能体看一眼，这一周处理完了就把“可以发布”放进待你确认
        if not said and not [r for r in desk_records(read_state(store), store) if not r.get("acked")]:
            try:   # 智能体这次没开口：补一句，免得“等店长核对”一直挂着（12-26 修）
                _agent().note_event(store, "客服记下的 %d 单你都确认了（%s），可以发布了。" % (len(hit), "、".join(r["id"] for r in hit)))
            except Exception:
                pass
    return {"ok": True, "acked": [r["id"] for r in hit], "message": "已确认 %d 单客服记下的处理" % len(hit) if hit else "没有要确认的了"}


def desk_records(st: dict, store: str = "") -> list:
    """客服记下的顾客回复里，现在还能被店长驳回的（每单只看最近一条）"""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    import paiban as P
    out, seen = [], set()
    acks = _acks(store or st.get("store", ""))
    log_ = st.get("noticeLog", [])
    for idx in range(len(log_) - 1, -1, -1):
        e = log_[idx]
        i = e.get("id")
        if i in seen or not e.get("replied"):
            continue
        # 核对认的是“哪一条记录”：记录时间只到分钟，同一分钟里驳回后重新记的也是新的一条，要店长再确认（12-05 修）
        key = "%s#%d" % (e.get("replied", ""), idx)
        seen.add(i)
        a = next((x for x in st["cur"]["a"] if x["id"] == i), None)
        if not a or not P.rejectable(st, i):
            continue
        out.append({"id": i, "customer": a.get("c", ""), "proj": a.get("proj", ""), "text": e.get("replyText", ""), "at": e.get("replied", ""), "ackKey": key,
                    "result": P.result_text(a), "res": a.get("res", ""), "acked": bool(acks.get(i)) and acks.get(i) == key})
    return out


def action_publish(body: dict, role: str) -> dict:
    _require_manager(role)
    if not body.get("confirm"):
        raise ValueError("发布需要店长确认")
    store = body.get("store")
    pe = _safe(lambda: (read_state(store).get("pending") or {}).get("label"), "")
    if pe:
        raise ValueError("临时变动“%s”还没定方案：在“待你确认”里采纳一个方案（或标记这件事取消了），再发布。" % pe)
    left = _safe(lambda: unacked_records(store), [])
    if left:
        raise ValueError("还有 %d 单客服记下的处理你还没确认（%s）。先在“客服记下的处理”里点“全部确认”，不同意的点“驳回”退回给客服，再发布。"
                         % (len(left), "、".join(r["id"] for r in left)))
    code, out = _run(["paiban.py", "publish", store, "--confirm"])
    archive = None
    if code == 0:
        try:
            archive = archive_publish(store)
        except Exception:
            archive = None
        try:      # 发布了：补一句结论，并把这件事结束（12-26 修：之前旧的“等你确认”会一直挂着）
            k = overview(store)["kpi"]
            ver = read_state(store).get("pubVer") or read_state(store).get("ver")
            extra = []
            if k.get("carried"):
                extra.append("%d 单递延到下周" % k["carried"])
            if k.get("cancelled"):
                extra.append("%d 单取消" % k["cancelled"])
            txt = "已发布 V%s：%d 单里 %d 单排在本周%s。这件事做完了，有新变动直接告诉我。" % (
                ver, k["total"], k["assigned"], ("，" + "，".join(extra)) if extra else "")
            _agent().note_event(store, txt, close=True, summary="已发布 V%s" % ver)
        except Exception:
            pass
    return {"ok": code == 0, "output": out, "archive": archive}


def llm_status() -> dict:
    if harness_mode():
        return {"on": False, "provider": "", "model": ""}
    for env, name, model in (("PAIBAN_LLM_API_KEY", "自定义", "qwen-plus"), ("DEEPSEEK_API_KEY", "DeepSeek", "deepseek-flash"),
                              ("DASHSCOPE_API_KEY", "通义千问", "qwen-plus"), ("ARK_API_KEY", "火山方舟", "")):
        if os.environ.get(env):
            return {"on": True, "provider": name, "model": os.environ.get("PAIBAN_LLM_MODEL") or model}
    return {"on": False, "provider": "", "model": ""}


def _judge_missing(store: str, intent: dict) -> tuple[str, list]:
    """信息不全时，不替店长猜，直接提醒缺什么，并给几个一点就能补上的按钮。"""
    miss = intent.get("missing") or []
    action, staff, date = intent.get("action"), intent.get("staff"), intent.get("date")
    if intent.get("_amb") == "staff_late":
        return intent.get("clarify", ""), [{"label": "上午请假", "say": "上午请假", "rec": False},
                                           {"label": "下午请假", "say": "下午请假", "rec": False},
                                           {"label": "全天请假", "say": "全天请假", "rec": False}]
    if action == "leave" and set(miss) == {"part"} and intent.get("_half"):
        who = " ".join(x for x in (staff, (_wd(date) + " " + date[5:]) if date else "") if x)
        return "%s请半天假，是上午还是下午？" % (who + " " if who else ""), [
            {"label": o, "say": o, "rec": False} for o in ("上午", "下午")]
    if action == "leave" and set(miss) == {"part"}:
        who = " ".join(x for x in (staff, (_wd(date) + " " + date[5:]) if date else "") if x)
        return "%s请假，是全天、上午还是下午？" % (who + " " if who else ""), [
            {"label": o, "say": o, "rec": False} for o in ("全天", "上午", "下午")]
    if action in ("late", "overrun") and set(miss) == {"minutes"}:
        word = "迟到" if action == "late" else "超时"
        return "%s了多少分钟？" % word, [{"label": "%d 分钟" % m, "say": "%d 分钟" % m, "rec": False} for m in (10, 20, 30, 45)]
    return "", []


def _holiday(store: str, day: str) -> str:
    """这一天是不是公众假期（数据/公众假期.csv，人力部公布），门店设置是闭店还是照常营业"""
    f = DATA / "公众假期.csv"
    if not f.exists():
        return ""
    name = next((r.get("名称", "") for r in csv.DictReader(open(f, encoding="utf-8-sig")) if (r.get("日期") or "") == day), "")
    if not name:
        return ""
    mode = "闭店"
    sf = DATA / "门店设置.csv"
    if sf.exists():
        row = next((r for r in csv.DictReader(open(sf, encoding="utf-8-sig")) if (r.get("门店编号") or "") == (store or "")[:3]), {})
        mode = "照常营业" if row.get("公众假期") == "照常营业" else "闭店"
    return "%s · %s" % (name, mode)


def demo_reset(role: str) -> dict:
    """一键复原：清空排班和记录，重新读收件箱里的预约表。
    现在的 数据 / 结果 / 版本档案 先整体移进 演示重置备份/<时间>/，不删除任何东西。
    预约表收件箱 原样不动（只复制一份进备份留底）：企业放在收件箱里的表就是系统要读的表，复原不会把它换掉。"""
    _require_manager(role)
    if not DEMO_INIT.is_dir():
        raise ValueError("找不到“演示初始数据”文件夹，没法复原")
    ts = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    bak = DEMO_BACKUP / ts
    bak.mkdir(parents=True, exist_ok=False)
    for folder in (DATA, ROOT / "结果", ARCHIVE):
        if folder.exists():
            shutil.move(str(folder), str(bak / folder.name))
    if INBOX.exists():      # 收件箱不动，只留一份底
        shutil.copytree(INBOX, bak / "预约表收件箱")
    DATA.mkdir()
    for s in BASE_STORES:
        shutil.copytree(DEMO_INIT / s, DATA / s)
    # 门店设置、公众假期是配置，不是演示数据：保留店长改过的那份
    for name in ("门店设置.csv", "公众假期.csv"):
        for src in (bak / DATA.name / name, DEMO_INIT / name):
            if src.exists():
                shutil.copy2(src, DATA / name)
                break
    for s in BASE_STORES:
        (INBOX / s).mkdir(parents=True, exist_ok=True)
    (ROOT / "结果").mkdir(exist_ok=True)
    _INBOX_CACHE.clear()
    return {"ok": True, "backup": "演示重置备份/" + ts, "output": ""}


def action_nl(body: dict, role: str) -> dict:
    _require_manager(role)
    if harness_mode():
        raise ValueError("Harness 模式：对话在 Harness 窗口；网页不调用千问或任何外部模型。")
    store, text = body.get("store"), (body.get("text") or "").strip()
    if not text:
        raise ValueError("先说一句话")
    code, out, err = _run_json(["nl_assistant.py", "--store", store, "--say", text, "--json"])
    try:
        intent = json.loads(out)
    except json.JSONDecodeError:
        raise ValueError("解析失败：" + (out or err)[-300:])
    m = re.search(r"大模型解析不可用：(.+?)；改用本地规则", err or "")
    note = m.group(1) if m else ""
    source = intent.get("_source", "本地规则")
    if intent.get("missing"):
        judge, quick = _judge_missing(store, intent)
        return {"ok": False, "need": True, "intent": intent, "source": source, "llmNote": note,
                "clarify": intent.get("clarify") or "信息不全", "judge": judge, "quick": quick}

    args = ["paiban.py", "event", store, intent["action"]]
    action = intent["action"]
    if action == "leave":
        args += [intent["staff"], intent["date"], intent["part"]]
    elif action == "add":
        args += [intent["date"], intent["time"], intent["project"]]
    elif action in ("late", "overrun"):
        args += [intent["appointment"], str(intent["minutes"])]
    elif action == "room":
        args += [intent["room"], intent["date"]]
    elif action == "cancel":
        args += [intent["appointment"]]
    else:
        raise ValueError("没听懂这是哪类变动")

    code, output = _run(args)
    plans, verify, stab = [], "", ""
    for line in output.splitlines():
        if line.startswith("【检验】"):
            verify = line[len("【检验】"):].strip()
            continue
        if line.startswith("【稳不稳】"):
            stab = line[len("【稳不稳】"):].strip()
            continue
        m = re.match(r"方案\s+([A-Z]).*?成本\s+([\d.]+)", line)
        if m:
            content = line.split("内容：", 1)[1].strip() if "内容：" in line else line.strip()
            bad = re.search(r"违反硬规则：([^。]+)", line)
            wt = re.search(r"权重\s+([\d.]+)", line)
            money = re.search(r"估算约 S\$[\d.]+（[^）]*）", line)
            plans.append({
                "key": m.group(1),
                "cost": float(m.group(2)),
                "weight": float(wt.group(1)) if wt else None,
                "money": money.group(0) if money else "",
                "content": content,
                "consent": "需员工同意改班" in line,
                "rec": "← 成本最低" in line,
                "bad": bad.group(1) if bad else "",
            })
    return {
        "ok": code == 0,
        "intent": intent,
        "source": source,
        "llmNote": note,
        "verify": verify,
        "stab": stab,
        "output": output,
        "plans": plans,
    }


def action_nl_apply(body: dict, role: str) -> dict:
    _require_manager(role)
    if harness_mode():
        raise ValueError("Harness 模式：对话在 Harness 窗口；网页不调用千问或任何外部模型。")
    store, plan = body.get("store"), str(body.get("plan", "")).upper()
    if plan not in ("A", "B", "C", "NONE"):
        raise ValueError("方案不对")
    code, out = _run(["paiban.py", "apply", store, plan])
    return {"ok": code == 0, "output": out}


def gap_options(store: str) -> dict:
    code, out = _run(["paiban.py", "gaps", store])
    return {"ok": code == 0, "output": out}


# ---------------------------------------------------------------------------
# 预约表导入（CSV / Excel，按周生成数据集）
# ---------------------------------------------------------------------------

def _importer():
    if str(WEB) not in sys.path:
        sys.path.insert(0, str(WEB))
    import importer
    return importer


def _projects(base: str) -> dict:
    rows = _read_csv(DATA / base / "项目口径.csv")
    return {
        r["项目"]: {
            "dur": int(float(r.get("标准时长分钟") or 0)),
            "role": r.get("所需岗位") or "",
            "room": r.get("所需工位") or "",
        }
        for r in rows
    }


def _agent():
    if str(WEB) not in sys.path:
        sys.path.insert(0, str(WEB))
    import agent
    if agent.A is None:
        agent.setup(sys.modules[__name__])
    return agent


def list_stores() -> list[dict]:
    """门店就三家；每家门店的每一周在周选择器里切换。"""
    return [{"id": s, "label": s + " · 基础门店", "base": True, "week": None} for s in BASE_STORES]


def list_imports() -> list[dict]:
    if not IMPORT_LOG.exists():
        return []
    return _read_csv(IMPORT_LOG)


def _decode_file(body: dict) -> tuple[str, str, bytes]:
    filename = str(body.get("filename") or "")
    base = str(body.get("base") or "S01")
    if base not in BASE_STORES:
        raise ValueError("参考门店只能是 S01 / S02 / S03")
    if not filename.lower().endswith((".csv", ".xlsx")):
        raise ValueError("只支持 .csv 和 .xlsx")
    raw = body.get("data") or ""
    try:
        data = base64.b64decode(raw)
    except Exception:
        raise ValueError("文件内容读取失败")
    if not data:
        raise ValueError("文件是空的")
    return filename, base, data


def import_preview(body: dict) -> dict:
    filename, base, data = _decode_file(body)
    res = _importer().parse_file(data, filename, _projects(base))
    return {
        "ok": res["ok"],
        "errors": res["errors"],
        "format": res["format"],
        "headers": res["headers"],
        "week_start": res["week_start"],
        "weeks": res["weeks"],
        "count": res["count"],
        "sample": res["rows"][:8],
    }


def _week_range(week: str) -> str:
    d = dt.date.fromisoformat(week)
    return "%s 至 %s" % (d.strftime("%m-%d"), (d + dt.timedelta(days=5)).strftime("%m-%d"))


def _monday(d: dt.date) -> dt.date:
    return d - dt.timedelta(days=d.weekday())


def next_monday() -> str:
    """“下周”的周一：排班一般提前排下周。"""
    t = dt.date.today()
    return (_monday(t) + dt.timedelta(days=7)).isoformat()


def _dataset_week(ds: str) -> str | None:
    f = DATA / ds / "预约明细.csv"
    if not f.exists():
        return None
    try:
        days = sorted({r.get("日期", "") for r in _read_csv(f) if r.get("日期")})
        return _monday(dt.date.fromisoformat(days[0])).isoformat() if days else None
    except Exception:
        return None


def dataset_for(store: str, week: str) -> str:
    """每家门店每一周一份数据：自带的那一周就是门店编号本身，其余是 S01-20261109 这样。"""
    if store not in BASE_STORES:
        raise ValueError("门店编号不对")
    dt.date.fromisoformat(week)
    if _dataset_week(store) == week:
        return store
    return "%s-%s" % (store, week.replace("-", ""))


_INBOX_CACHE: dict = {}


def inbox_files(store: str) -> list[dict]:
    """预约表收件箱/<门店>/ 里的表：读出是哪一周、多少张、能不能用。"""
    folder = INBOX / store
    out = []
    if not folder.is_dir():
        return out
    for f in sorted(folder.iterdir()):
        if not f.is_file() or f.name.startswith(("~$", ".")) or f.suffix.lower() not in (".csv", ".xlsx"):
            continue
        stt = f.stat()
        key = (str(f), stt.st_mtime, stt.st_size)
        info = _INBOX_CACHE.get(key)
        if info is None:
            data = f.read_bytes()
            res = _importer().parse_file(data, f.name, _projects(store))
            info = {"file": f.name, "ok": res["ok"], "week": res["week_start"], "count": res["count"],
                    "errors": res["errors"][:3], "sha": hashlib.sha256(data).hexdigest()[:16], "mtime": stt.st_mtime}
            _INBOX_CACHE[key] = info
        item = dict(info)
        if item["week"]:
            src = _source_info(dataset_for(store, item["week"]))
            item["imported"] = bool(src and src.get("sha") == item["sha"])
        out.append(item)
    return out


def inbox_block(store: str, week: str) -> list[dict]:
    """收件箱里这一周最新的那张表通不过检查 → 这一周锁住，返回那张表（文件名 + 问题）；没问题返回 []。
    锁住时：不读表、不排班、不出建议，旧草稿只能看，不能采纳、不能发布；人改好表保存后，系统重新读、重新排。"""
    files = [f for f in inbox_files(store) if f.get("week") == week]
    if not files:
        return []
    latest = max(files, key=lambda f: f.get("mtime", 0))
    return [] if latest["ok"] else [{"file": latest["file"], "errors": latest["errors"]}]


def week_lock_message(store: str, week: str) -> str:
    bad = inbox_block(store, week)
    if not bad:
        return ""
    return "预约表 %s 有问题，这一周先暂停（不排班、不能采纳、不能发布）：%s 改好表保存后，系统会重新读、重新排。" % (
        bad[0]["file"], "".join(bad[0]["errors"][:2]))


# 会让这一周往下走的操作：表有问题时一律拦下
_LOCKED_PATHS = {"/api/agent/run", "/api/agent/decide", "/api/agent/decide_all", "/api/schedule", "/api/resolve",
                 "/api/apply", "/api/publish", "/api/reject", "/api/nl/apply"}


def _check_week_lock(path: str, body: dict) -> None:
    if path not in _LOCKED_PATHS:
        return
    st = str(body.get("store") or "")
    base = st.split("-")[0]
    if base not in BASE_STORES:
        return
    week = str(body.get("week") or "") or (_dataset_week(st) or "")
    if not week:
        return
    msg = week_lock_message(base, week)
    if msg:
        raise ValueError(msg)


def _source_info(ds: str) -> dict | None:
    p = DATA / ds / "来源.json"
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None
    except Exception:
        return None


def list_weeks(store: str) -> dict:
    """周选择器：有数据的周、收件箱里有表的周，再加上“下周”。"""
    if store not in BASE_STORES:
        raise ValueError("门店编号不对")
    weeks: dict[str, dict] = {}
    cands = [store] + sorted(d.name for d in DATA.iterdir() if d.is_dir() and d.name.startswith(store + "-") and IMPORT_RE.match(d.name))
    for ds in cands:
        w = _dataset_week(ds)
        if w and w not in weeks:
            weeks[w] = {"week": w, "dataset": ds}
    inbox = inbox_files(store)
    for it in inbox:   # 表有问题的周也列出来（12-26 修：之前没导入过的周会直接从列表里消失）
        if it["week"] and it["week"] not in weeks:
            weeks[it["week"]] = {"week": it["week"], "dataset": dataset_for(store, it["week"])}
    nm = next_monday()
    this = _monday(dt.date.today()).isoformat()
    weeks.setdefault(nm, {"week": nm, "dataset": dataset_for(store, nm)})
    items = []
    for w in sorted(weeks):
        it = weeks[w]
        try:
            status = _status_text(read_state(it["dataset"]))
        except FileNotFoundError:
            has = any(x["week"] == w and x["ok"] for x in inbox)
            status = "收件箱里有表，还没排" if has else "还没有预约表"
        except Exception:
            status = "数据有问题"
        if inbox_block(store, w):
            status = "表有问题，先暂停"
        tag = "下周" if w == nm else ("本周" if w == this else "")
        new = any(x["week"] == w and x["ok"] and not x.get("imported") for x in inbox)
        items.append(dict(it, label=_week_range(w), status=status, tag=tag, inboxNew=new))
    return {"store": store, "default": nm, "this": this, "weeks": items}


def _carry_rows_all() -> list:
    f = ROOT / "结果" / "顺延清单.csv"
    return list(csv.DictReader(open(f, encoding="utf-8-sig"))) if f.exists() else []


def _week_of(day: str) -> str:
    d = dt.date.fromisoformat(day)
    return (d - dt.timedelta(days=d.weekday())).isoformat()


def _carried_list(store: str, appts: list, st: dict) -> list:
    """这周顺延 / 约到以后的顾客：在以后那周真正排上之前一直列着；排上了才消失"""
    rows, out = _carry_rows_all(), []
    for a in appts:
        if a.get("res") != "已顺延":
            continue
        pend = next((r for r in st.get("rebook", []) if r.get("id") == a["id"]), None)
        to = a.get("nextTo", "")
        item = {"id": a["id"], "wd": a.get("wd", ""), "occ": a.get("occ", ""), "proj": a.get("proj", ""), "customer": a.get("c", ""),
                "to": (pend.get("to") if pend else "") or to, "pref": a.get("pref") if isinstance(a.get("pref"), str) else ""}
        if pend:
            item.update(stage="wait", text="等顾客回复；顾客这周回话就在这周记，下周才回话就在下周的“改约通知”里记")
            out.append(item)
            continue
        c = [r for r in rows if r.get("来自数据集") == store and r.get("原预约编号") == (a.get("orig") or a["id"])]
        r = c[-1] if c else {}
        tds = dataset_for(store[:3], _week_of(r.get("顺延到日期") or to)) if (r.get("顺延到日期") or to) else ""
        if not r or r.get("状态") == "待导入":
            item.update(stage="queued", text="顾客已同意，等 %s 那周导入预约表时自动加进去" % ((r.get("顺延到日期") or to)[5:]))
            out.append(item)
            continue
        nid = r.get("新预约编号", "")
        try:
            b = next((x for x in read_state(tds)["cur"]["a"] if x["id"] == nid), None)
        except Exception:
            b = None
        if b and b.get("res") == "已分配":
            continue                                     # 已经在那周排上：记录完成，不再列出
        item.update(stage="there", text="已进 %s 那周（编号 %s），还没排上，在那周的“排班缺口”里处理" % ((r.get("顺延到日期") or to)[5:], nid), week=_week_of(r.get("顺延到日期") or to))
        out.append(item)
    return out


def _incoming(store: str, days: list) -> list:
    """别的周顺延 / 约到这周、顾客还没回话的通知：在这周的“改约通知”里也能记录顾客回复"""
    if not days:
        return []
    out, base = [], store[:3]
    for p in sorted((ROOT / "结果").glob("*/state.json")):
        ds = p.parent.name
        if ds == store or not (ds == base or ds.startswith(base + "-")):
            continue
        try:
            st = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        for r in st.get("rebook", []):
            if r.get("kind") in ("next", "inform") and (r.get("to") or "")[:10] in days:
                out.append(dict(r, src=ds, sent=notice_status(ds).get(r.get("id"), {}).get("sent", ""), text=_ntext(r)))
    return out


def _carry_txt(a: dict) -> str:
    """上周顺延来的预约，标出原来是哪一单、什么时候、哪位顾客"""
    if not a.get("carry"):
        return ""
    at = a.get("origAt") or ""
    when = "%s %s %s" % (at[5:10], _wd(at[:10]), at[11:]) if len(at) >= 16 else at
    n = int(a.get("carry") or 0)
    pf = a.get("pref") if isinstance(a.get("pref"), str) else ""
    return "上周顺延%s：原 %s（%s，顾客 %s%s）" % ("（第 %d 次）" % n if n > 1 else "", a.get("orig") or "?", when or "原时间不详", a.get("c", ""), "，顾客说%s方便" % pf if pf else "")


def carry_info(a: dict) -> dict:
    """上周顺延来的这一单，在这一周的处置栏里要讲清楚：从哪来、为什么顺延、顾客要求什么（没提要求就写原来的要求）、这一周排上没有"""
    if not a.get("carry"):
        return {}
    at = a.get("origAt") or ""
    when = "%s %s %s" % (at[5:10], _wd(at[:10]), at[11:]) if len(at) >= 16 else (at or "原时间不详")
    pf = a.get("pref") if isinstance(a.get("pref"), str) else ""
    occ_min = a.get("occMin") or ""
    need = "%s，约 %s 分钟（含准备），要%s、%s" % (a.get("proj", ""), occ_min, a.get("role", "") or "对应岗位", a.get("room", "") or "对应工位")
    if pf:
        ask = "顾客说 %s 方便（按这个时间约到这一周）；项目：%s" % (pf, need)
    else:
        ask = "顾客没提别的要求，按原来的要求：%s；原来约 %s，顺延到这一周同一时间（%s %s）" % (need, when, a.get("wd", ""), a.get("t", ""))
    res = a.get("res", "")
    if res == "已分配":
        result, state = "已排上：%s %s %s，%s / %s" % (a.get("date", "")[5:], a.get("wd", ""), a.get("occ", ""), a.get("p", ""), a.get("w", "")), "ok"
    elif res == "缺口":
        result, state = "没排上，进了这一周的缺口：%s" % (a.get("why") or "这个时间已有顾客约了").replace("上周顺延来的：", ""), "gap"
    elif res == "待顾客确认":
        result, state = ("这周原时间也排不上，交给客服问顾客哪些时间方便" if (a.get("ask") or not a.get("p")) else "已给顾客新的时段，等顾客选"), "wait"
    elif res == "已顺延":
        result, state = "这一周也没排上，又顺延了（到 %s）" % (a.get("nextTo", "")[5:] or "以后"), "gap"
    elif res == "已取消":
        result, state = "顾客取消了", "other"
    elif res == "候补":
        result, state = "顾客在候补原时段", "wait"
    else:
        result, state = res, "other"
    return {"from": a.get("orig") or "?", "fromAt": when, "count": int(a.get("carry") or 0),
            "why": a.get("carryWhy") or "上一周排不上，顾客同意顺延（早期记录没写原因）", "ask": ask, "result": result, "state": state}


def _carry_rows(store: str, week: str, ds: str, used: set) -> list:
    """上周顾客同意顺延的预约（结果/顺延清单.csv），日期落在这一周的，自动加进这一周。
    排班时排在那周自己的预约后面，只用剩下的空位（规则 S8：不挤占已约好的顾客）；编号用 A9 开头的新号，原编号另记。"""
    f = ROOT / "结果" / "顺延清单.csv"
    if not f.exists():
        return []
    days = {(dt.date.fromisoformat(week) + dt.timedelta(days=k)).isoformat() for k in range(7)}
    rows = list(csv.DictReader(open(f, encoding="utf-8-sig")))
    out, n = [], 0
    for r in rows:
        if r.get("门店") != store or r.get("顺延到日期") not in days or r.get("状态") not in ("待导入", "已导入"):
            continue
        if r.get("状态") == "已导入" and r.get("来自数据集") == ds:
            continue
        n += 1
        while "A9%03d" % n in used:
            n += 1
        nid = r.get("新预约编号") if r.get("状态") == "已导入" and r.get("新预约编号") else "A9%03d" % n
        used.add(nid)
        r["状态"], r["新预约编号"] = "已导入", nid
        out.append({"预约编号": nid, "日期": r["顺延到日期"], "开始时间": r["开始时间"], "项目": r["项目"], "预计时长分钟": r["预计时长分钟"],
                    "所需岗位": r.get("所需岗位", ""), "所需工位": r.get("所需工位", ""), "登记时间": r["登记时间"], "顾客编号": r["顾客编号"],
                    "时长来源": "上周顺延", "顺延次数": r["顺延次数"], "原预约编号": r["原预约编号"],
                    "原预约时间": "%s %s" % (r.get("原日期", ""), r.get("原时间", "")), "顾客偏好": r.get("顾客偏好", ""),
                    "顺延原因": r.get("顺延原因", "")})
    if out:
        with open(f, "w", encoding="utf-8-sig", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
    return out


def import_week(store: str, res: dict, filename: str, raw: bytes, source: str = "手动导入") -> dict:
    """把一周的预约表放进 门店+这一周 的数据里，并按先约先得排出 V1 草稿。
    同一周再导入会覆盖这一周（旧版本已在版本档案里）；别的周不受影响。"""
    week = res["week_start"]
    ds = dataset_for(store, week)
    target = DATA / ds
    created = not target.exists()
    if created:
        target.mkdir(parents=True)
        for name in ("员工.csv", "工位.csv", "班次定义.csv", "项目口径.csv"):
            shutil.copy2(DATA / store / name, target / name)
    else:
        backfill_archives(ds)
    hist = target / "历史预约表"
    hist.mkdir(parents=True, exist_ok=True)
    ts = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    old = target / "预约明细.csv"
    backup = hist / ("替换前_%s.csv" % ts)
    if old.exists():
        shutil.copy2(old, backup)
    header = ["预约编号", "日期", "开始时间", "项目", "预计时长分钟", "所需岗位", "所需工位", "登记时间", "顾客编号", "时长来源", "顺延次数", "原预约编号", "原预约时间", "顾客偏好", "顺延原因"]
    rows = list(res["rows"]) + _carry_rows(store, week, ds, {r.get("预约编号", "") for r in res["rows"]})
    with open(old, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        for r in rows:
            w.writerow([r.get(k, "") for k in header])
    shutil.copy2(old, hist / ("%s周_%s.csv" % (week.replace("-", ""), ts)))
    code, out = _run(["paiban.py", "schedule", ds, "--reset"])
    if code != 0:
        if created:
            shutil.rmtree(target, ignore_errors=True)
        elif backup.exists():
            shutil.copy2(backup, old)
        return {"ok": False, "error": out or "排班失败"}
    _run(["paiban.py", "inform", ds])     # 从上一周顺延来、当时还不知道确切时间的顾客：排上了就提醒客服告诉他们
    result_dir = ROOT / "结果" / ds
    for f in list(result_dir.glob("已发布_V*.csv")) + list(result_dir.glob("当前版本_V*.csv")):
        try:
            f.unlink()
        except OSError:
            pass
    np = _notice_path(ds)
    if np.exists():
        np.unlink()
    ops = result_dir / "店长操作.json"      # 重新导入、重新排班：店长的确认操作从头记
    if ops.exists():
        ops.unlink()
    _append_log(ds, "导入", "导入新一周预约表：%s，共 %d 张（文件 %s，%s）" % (_week_range(week), res["count"], filename, source))
    _log_import_before_schedule(ds)
    (target / "来源.json").write_text(json.dumps({"file": filename, "sha": hashlib.sha256(raw).hexdigest()[:16], "source": source,
                                                "time": dt.datetime.now().strftime("%Y-%m-%d %H:%M")}, ensure_ascii=False), encoding="utf-8")
    first = not IMPORT_LOG.exists()
    with open(IMPORT_LOG, "a", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        if first:
            w.writerow(["时间", "数据集", "参考门店", "周起始", "文件名", "格式", "行数", "状态"])
        w.writerow([dt.datetime.now().strftime("%Y-%m-%d %H:%M"), ds, store, week, filename, res["format"], res["count"], source])
    return {"ok": True, "store": store, "dataset": ds, "week": week,
            "label": "%s · %s" % (store, _week_range(week)), "count": res["count"], "output": out}


def import_commit(body: dict) -> dict:
    filename, store, data = _decode_file(body)
    res = _importer().parse_file(data, filename, _projects(store))
    if not res["ok"]:
        return {"ok": False, "error": "；".join(res["errors"][:4]), "errors": res["errors"]}
    return import_week(store, res, filename, data, "手动导入")


# ---------------------------------------------------------------------------
# 版本留痕：每次发布归档一份周排班/预约分配
# ---------------------------------------------------------------------------

def _publish_note(store: str, ver: str) -> str:
    log_path = ROOT / "结果" / store / "决策记录.csv"
    if not log_path.exists():
        return ""
    note = ""
    for row in _read_csv(log_path):
        if row.get("环节") == "发布" and str(row.get("内容", "")).startswith("发布 V" + ver):
            note = row.get("内容", "")
    return note


def archive_publish(store: str) -> dict | None:
    """把刚发布的版本复制到 版本档案/<门店>/，文件名带时间，避免版本号复用覆盖。"""
    st = read_state(store)
    ver = str(st.get("pubVer") or st.get("ver") or "")
    if not ver:
        return None
    src = ROOT / "结果" / store
    roster = src / ("已发布_V%s_周排班.csv" % ver)
    assign = src / ("已发布_V%s_预约分配.csv" % ver)
    if not roster.exists():
        return None
    dest = ARCHIVE / store
    dest.mkdir(parents=True, exist_ok=True)
    ts = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    rname = "V%s_%s_周排班.csv" % (ver, ts)
    aname = "V%s_%s_预约分配.csv" % (ver, ts)
    n = 2
    while (dest / rname).exists():
        rname = "V%s_%s-%d_周排班.csv" % (ver, ts, n)
        aname = "V%s_%s-%d_预约分配.csv" % (ver, ts, n)
        n += 1
    shutil.copy2(roster, dest / rname)
    if assign.exists():
        shutil.copy2(assign, dest / aname)
    index = dest / "索引.csv"
    first = not index.exists()
    with open(index, "a", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        if first:
            w.writerow(["时间", "门店", "版本", "周排班文件", "预约分配文件", "说明"])
        w.writerow([dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), store, "V" + ver,
                    rname, aname if assign.exists() else "", _publish_note(store, ver)])
    return {"version": "V" + ver, "roster": rname, "assign": aname}


def _archived_versions(store: str) -> set[str]:
    index = ARCHIVE / store / "索引.csv"
    if not index.exists():
        return set()
    return {r.get("版本", "") for r in _read_csv(index)}


def backfill_archives(store: str) -> None:
    """把已有的 已发布_V*.csv 补进版本档案，避免以后版本号复用覆盖旧文件。"""
    result_dir = ROOT / "结果" / store
    if not result_dir.exists():
        return
    archived = _archived_versions(store)
    dest = ARCHIVE / store
    for roster in sorted(result_dir.glob("已发布_V*_周排班.csv")):
        m = re.match(r"已发布_V(\d+)_周排班.csv", roster.name)
        if not m:
            continue
        ver = "V" + m.group(1)
        if ver in archived:
            continue
        assign = roster.with_name("已发布_V%s_预约分配.csv" % m.group(1))
        dest.mkdir(parents=True, exist_ok=True)
        ts = dt.datetime.fromtimestamp(roster.stat().st_mtime).strftime("%Y%m%d_%H%M%S")
        rname = "%s_%s_周排班.csv" % (ver, ts)
        aname = "%s_%s_预约分配.csv" % (ver, ts)
        n = 2
        while (dest / rname).exists():
            rname = "%s_%s-%d_周排班.csv" % (ver, ts, n)
            aname = "%s_%s-%d_预约分配.csv" % (ver, ts, n)
            n += 1
        shutil.copy2(roster, dest / rname)
        if assign.exists():
            shutil.copy2(assign, dest / aname)
        index = dest / "索引.csv"
        first = not index.exists()
        with open(index, "a", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            if first:
                w.writerow(["时间", "门店", "版本", "周排班文件", "预约分配文件", "说明"])
            w.writerow([dt.datetime.fromtimestamp(roster.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
                        store, ver, rname, aname if assign.exists() else "",
                        _publish_note(store, m.group(1)) or "历史版本"])
        archived.add(ver)


def list_versions(store: str) -> list[dict]:
    backfill_archives(store)
    out = []
    pub = {}
    log_path = ROOT / "结果" / store / "决策记录.csv"
    if log_path.exists():
        for row in _read_csv(log_path):
            if row.get("环节") == "发布":
                m = re.match(r"发布 V(\d+)", row.get("内容", ""))
                if m:
                    pub[m.group(1)] = row
    result_dir = ROOT / "结果" / store
    for roster in sorted(result_dir.glob("已发布_V*_周排班.csv")) if result_dir.exists() else []:
        m = re.match(r"已发布_V(\d+)_周排班.csv", roster.name)
        if not m:
            continue
        ver = m.group(1)
        assign = roster.with_name("已发布_V%s_预约分配.csv" % ver)
        row = pub.get(ver)
        if ("V" + ver) in _archived_versions(store):
            continue
        out.append({
            "version": "V" + ver,
            "time": row.get("时间") if row else "",
            "note": row.get("内容") if row else "历史版本",
            "roster": roster.name,
            "assign": assign.name if assign.exists() else "",
            "kind": "result",
            "archived": False,
        })
    index = ARCHIVE / store / "索引.csv"
    if index.exists():
        for row in _read_csv(index):
            out.append({
                "version": row.get("版本", ""),
                "time": row.get("时间", ""),
                "note": row.get("说明", "") or "归档版本",
                "roster": row.get("周排班文件", ""),
                "assign": row.get("预约分配文件", ""),
                "kind": "archive",
                "archived": True,
            })
    out.sort(key=lambda r: (r.get("time") or "", r.get("version") or ""), reverse=True)
    return out


def _csv_table(path: Path) -> dict | None:
    """读一张 CSV，返回 {head, rows}，给前端直接画表。"""
    if not path or not path.exists() or not path.is_file():
        return None
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        rows = [r for r in csv.reader(f) if any(c.strip() for c in r)]
    if not rows:
        return None
    return {"head": rows[0], "rows": rows[1:]}


def _log_rows(store: str) -> list[dict]:
    path = ROOT / "结果" / store / "决策记录.csv"
    return _read_csv(path) if path.exists() else []


def trail(store: str) -> dict:
    """留痕：按“排班周期”分组。每个已发布版本带上当时的周排班表、预约分配表，
    以及从上一次发布到这一次发布之间的全部操作。最后附上当前未发布的草稿。"""
    if store not in BASE_STORES and not IMPORT_RE.match(store):
        raise ValueError("门店编号不对")
    backfill_archives(store)
    log = _log_rows(store)
    cycles: list[dict] = []
    cur = None
    pending: list[dict] = []
    for r in log:
        part = r.get("环节", "")
        if part == "排班" or cur is None:
            if cur is not None and pending:
                cur["discarded"] = pending            # 没发布就被重新排班替换掉的操作
            cur = {"no": len(cycles) + 1, "start": r.get("时间", ""), "versions": [], "discarded": []}
            cycles.append(cur)
            pending = []
            if part != "排班":
                pending.append(r)
                continue
        if part == "发布":
            m = re.match(r"发布 V(\d+)", r.get("内容", ""))
            cur["versions"].append({
                "version": "V" + (m.group(1) if m else "?"),
                "time": r.get("时间", ""),
                "note": r.get("内容", ""),
                "ops": pending + [r],
            })
            pending = []
        else:
            pending.append(r)

    # 把每个发布版本对上 版本档案 里的 CSV（日志精确到分钟，档案精确到秒）
    index = ARCHIVE / store / "索引.csv"
    arch = _read_csv(index) if index.exists() else []
    used: set[int] = set()
    for cyc in cycles:
        for v in cyc["versions"]:
            pick = None
            for i, a in enumerate(arch):
                if i in used or a.get("版本") != v["version"]:
                    continue
                if (a.get("时间") or "")[:16] == v["time"][:16]:
                    pick = i
                    break
            if pick is None:       # 时间对不上时，取同版本里时间最接近且不早于发布的
                cands = [(i, a) for i, a in enumerate(arch) if i not in used and a.get("版本") == v["version"] and (a.get("时间") or "")[:16] >= v["time"][:16]]
                if cands:
                    pick = min(cands, key=lambda x: x[1].get("时间", ""))[0]
            if pick is not None:
                used.add(pick)
                a = arch[pick]
                v["archivedAt"] = a.get("时间", "")
                v["rosterFile"] = a.get("周排班文件", "")
                v["assignFile"] = a.get("预约分配文件", "")
                v["roster"] = _csv_table(ARCHIVE / store / v["rosterFile"]) if v["rosterFile"] else None
                v["assign"] = _csv_table(ARCHIVE / store / v["assignFile"]) if v["assignFile"] else None
            else:
                v["roster"] = v["assign"] = None

    draft = None
    try:
        st = read_state(store)
        if not st.get("published") or st.get("dirty"):
            res = ROOT / "结果" / store
            draft = {
                "version": "V%s" % st.get("ver"),
                "ops": pending,
                "roster": _csv_table(res / "当前草稿_周排班.csv"),
                "assign": _csv_table(res / "当前草稿_预约分配.csv"),
                "status": _status_text(st),
            }
    except Exception:
        draft = None
    def _week_of(table):
        days = [m.group(1) for h in (table or {}).get("head", []) for m in [re.search(r"(\d{4}-\d{2}-\d{2})", h or "")] if m]
        return "%s 至 %s" % (days[0][5:], days[-1][5:]) if days else ""
    for i, cyc in enumerate(cycles):
        src = [v.get("roster") for v in cyc["versions"]]
        if i == len(cycles) - 1 and draft:
            src.append(draft.get("roster"))
        cyc["week"] = next((w for w in (_week_of(t) for t in src) if w), "")
        if not cyc["week"]:      # 没发布过的周，从“导入新一周预约表”那条记录里取
            ops = [o for v in cyc["versions"] for o in v.get("ops", [])] + cyc.get("discarded", []) + ((draft or {}).get("ops", []) if i == len(cycles) - 1 else [])
            for o in ops:
                m = re.search(r"导入新一周预约表：(\d\d-\d\d 至 \d\d-\d\d)", o.get("内容", ""))
                if m:
                    cyc["week"] = m.group(1)
                    break
    if cycles:
        cycles[-1]["draft"] = draft
    return {"store": store, "cycles": cycles, "log": log}


def versions_zip(store: str) -> bytes:
    buf = io.BytesIO()
    dirs = [(ROOT / "结果" / store, "已发布"), (ARCHIVE / store, "版本档案")]
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for base, label in dirs:
            if not base.exists():
                continue
            for f in sorted(base.glob("*.csv")):
                z.write(f, arcname=label + "/" + f.name)
    return buf.getvalue()


def resolve_download(store: str, kind: str, filename: str) -> Path:
    if kind == "archive":
        base = ARCHIVE / store
    else:
        base = ROOT / "结果" / store
    base = base.resolve()
    target = (base / filename).resolve()
    if target.parent != base or not target.exists() or target.suffix.lower() != ".csv":
        raise ValueError("文件不存在")
    return target


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------

MIME = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
}


class Handler(BaseHTTPRequestHandler):
    server_version = "TinglanScheduler/1.0"

    def log_message(self, fmt, *args):
        sys.stdout.write("[web] " + fmt % args + "\n")

    def _send(self, status: int, body: bytes, ctype: str):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, obj: dict):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _session(self) -> tuple[str, dict]:
        auth = self.headers.get("Authorization", "")
        token = auth[7:].strip() if auth.startswith("Bearer ") else ""
        sess = SESSIONS.get(token)
        if not sess:
            raise AuthError("登录已过期，请重新登录")
        if STRICT_STORE:
            import urllib.parse
            qs = urllib.parse.parse_qs(urlparse(self.path).query)
            if not _store_allowed(sess, (qs.get("store") or [""])[0]):
                raise AuthError("只能查看登录的门店 %s" % sess["store"])
        return token, sess

    def _role(self) -> str:
        return self._session()[1]["role"]

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length", 0) or 0)
        raw = self.rfile.read(n) if n else b"{}"
        try:
            return json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError:
            raise ValueError("请求格式不对")

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/api/health":
            return self._json(200, {"ok": True})
        if path == "/api/session":
            try:
                _, sess = self._session()
                return self._json(200, {"ok": True, "role": sess["role"], "store": sess["store"], "llm": llm_status()})
            except AuthError as e:
                return self._json(401, {"ok": False, "error": str(e)})
        if path == "/api/overview":
            import urllib.parse
            qs = urllib.parse.parse_qs(urlparse(self.path).query)
            store = (qs.get("store") or ["S01"])[0]
            try:
                self._session()
                _base, _wk = store.split("-")[0], _dataset_week(store)
                _lk = week_lock_message(_base, _wk) if _base in BASE_STORES and _wk else ""
                if _lk:      # 预约表有问题：这一周暂停，不展示旧的排班和缺口
                    return self._json(200, {"ok": True, "data": None, "empty": _lk})
                return self._json(200, {"ok": True, "data": overview(store)})
            except FileNotFoundError as e:
                return self._json(200, {"ok": True, "data": None, "empty": str(e)})
            except AuthError as e:
                return self._json(401, {"ok": False, "error": str(e)})
            except Exception as e:
                return self._json(400, {"ok": False, "error": str(e)})
        if path == "/api/versions":
            import urllib.parse
            qs = urllib.parse.parse_qs(urlparse(self.path).query)
            store = (qs.get("store") or ["S01"])[0]
            try:
                self._session()
                return self._json(200, {"ok": True, "versions": list_versions(store)})
            except AuthError as e:
                return self._json(401, {"ok": False, "error": str(e)})
            except Exception as e:
                return self._json(400, {"ok": False, "error": str(e)})
        if path == "/api/trail":
            import urllib.parse
            qs = urllib.parse.parse_qs(urlparse(self.path).query)
            store = (qs.get("store") or ["S01"])[0]
            try:
                self._session()
                return self._json(200, {"ok": True, "data": trail(store)})
            except AuthError as e:
                return self._json(401, {"ok": False, "error": str(e)})
            except Exception as e:
                return self._json(400, {"ok": False, "error": str(e)})
        if path == "/api/versions/zip":
            import urllib.parse
            qs = urllib.parse.parse_qs(urlparse(self.path).query)
            store = (qs.get("store") or ["S01"])[0]
            try:
                self._session()
                data = versions_zip(store)
                self.send_response(200)
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Disposition",
                                 "attachment; filename*=UTF-8''" + urllib.parse.quote("版本档案_" + store + ".zip"))
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)
                return
            except AuthError as e:
                return self._json(401, {"ok": False, "error": str(e)})
            except Exception as e:
                return self._json(404, {"ok": False, "error": str(e)})
        if path == "/api/download":
            import urllib.parse
            qs = urllib.parse.parse_qs(urlparse(self.path).query)
            store = (qs.get("store") or ["S01"])[0]
            kind = (qs.get("kind") or ["result"])[0]
            filename = (qs.get("file") or [""])[0]
            try:
                self._session()
                target = resolve_download(store, kind, filename)
                data = target.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header("Content-Disposition",
                                 "attachment; filename*=UTF-8''" + urllib.parse.quote(target.name))
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)
                return
            except AuthError as e:
                return self._json(401, {"ok": False, "error": str(e)})
            except Exception as e:
                return self._json(404, {"ok": False, "error": str(e)})
        if path == "/api/desk":
            import urllib.parse
            qs = urllib.parse.parse_qs(urlparse(self.path).query)
            try:
                self._session()
                return self._json(200, {"ok": True, "data": _agent().desk_state((qs.get("store") or [""])[0])})
            except AuthError as e:
                return self._json(401, {"ok": False, "error": str(e)})
            except Exception as e:
                return self._json(400, {"ok": False, "error": str(e)})
        if path in ("/api/weeks", "/api/agent"):
            import urllib.parse
            qs = urllib.parse.parse_qs(urlparse(self.path).query)
            store = (qs.get("store") or ["S01"])[0]
            try:
                self._session()
                if path == "/api/weeks":
                    return self._json(200, {"ok": True, **list_weeks(store)})
                week = (qs.get("week") or [next_monday()])[0]
                return self._json(200, {"ok": True, "data": _agent().state(store, week)})
            except AuthError as e:
                return self._json(401, {"ok": False, "error": str(e)})
            except Exception as e:
                return self._json(400, {"ok": False, "error": str(e)})
        if path == "/api/metrics":
            import urllib.parse
            qs = urllib.parse.parse_qs(urlparse(self.path).query)
            store = (qs.get("store") or ["S01"])[0][:3]
            try:
                _, sess = self._session()
                if sess.get("role") != "manager":
                    return self._json(403, {"ok": False, "error": "经营看板只有店长能看"})
                if store not in BASE_STORES or not _store_allowed(sess, store):
                    raise ValueError("门店编号不对")
                return self._json(200, {"ok": True, "data": metrics(store)})
            except AuthError as e:
                return self._json(401, {"ok": False, "error": str(e)})
            except Exception as e:
                return self._json(400, {"ok": False, "error": str(e)})
        if path == "/api/stores":
            try:
                _, sess = self._session()
                return self._json(200, {"ok": True, "stores": [x for x in list_stores() if _store_allowed(sess, x.get("id"))]})
            except AuthError as e:
                return self._json(401, {"ok": False, "error": str(e)})
        if path == "/api/imports":
            try:
                self._session()
                return self._json(200, {"ok": True, "imports": list_imports()})
            except AuthError as e:
                return self._json(401, {"ok": False, "error": str(e)})
        if path == "/api/gaps":
            import urllib.parse
            qs = urllib.parse.parse_qs(urlparse(self.path).query)
            store = (qs.get("store") or ["S01"])[0]
            try:
                self._session()
                return self._json(200, gap_options(store))
            except AuthError as e:
                return self._json(401, {"ok": False, "error": str(e)})
            except Exception as e:
                return self._json(400, {"ok": False, "error": str(e)})

        if path in ("", "/"):
            path = "/index.html"
        if path in ("/login", "/login/"):
            path = "/login.html"
        target = (STATIC / path.lstrip("/")).resolve()
        if STATIC.resolve() not in target.parents and target != STATIC.resolve():
            return self._send(403, b"forbidden", "text/plain; charset=utf-8")
        if not target.exists() or not target.is_file():
            return self._send(404, b"not found", "text/plain; charset=utf-8")
        data = target.read_bytes()
        self._send(200, data, MIME.get(target.suffix, "application/octet-stream"))

    def do_POST(self):
        path = urlparse(self.path).path
        try:
            body = self._body()
            if path == "/api/login":
                role = str(body.get("role", ""))
                store = str(body.get("store", ""))
                code = str(body.get("code", ""))
                if role not in ("manager", "staff"):
                    raise ValueError("身份只能是店长或客服")
                if store not in BASE_STORES:
                    raise ValueError("门店不对")
                if code != LOGIN_CODE:
                    raise ValueError("访问口令不对")
                token = secrets.token_urlsafe(24)
                SESSIONS[token] = {"role": role, "store": store}
                return self._json(200, {"ok": True, "token": token, "role": role, "store": store})
            if path == "/api/logout":
                token, _ = self._session()
                SESSIONS.pop(token, None)
                return self._json(200, {"ok": True})
            role = self._role()
            if not _store_allowed(self._session()[1], body.get("store")):
                raise PermissionError("只能操作登录的门店 %s" % self._session()[1]["store"])
            if path == "/api/agent/run":
                _lk = week_lock_message(str(body.get("store") or ""), str(body.get("week") or "")) if str(body.get("store") or "") in BASE_STORES and body.get("week") else ""
                if _lk:
                    return self._json(200, {"ok": True, "started": False, "reason": _lk})
            _check_week_lock(path, body)
            if path == "/api/import/preview":
                _require_manager(role)
                return self._json(200, import_preview(body))
            if path == "/api/import/commit":
                _require_manager(role)
                return self._json(200, import_commit(body))
            if path == "/api/agent/run":
                _require_manager(role)
                return self._json(200, {"ok": True, **_agent().start(str(body.get("store")), str(body.get("week")),
                                                                      str(body.get("trigger") or "manual"), str(body.get("text") or "").strip())})
            if path == "/api/agent/topic":
                _require_manager(role)
                return self._json(200, _agent().close_topic(str(body.get("store")), str(body.get("week"))))
            if path == "/api/agent/decide":
                _require_manager(role)
                r = _agent().decide(str(body.get("store")), str(body.get("week")), str(body.get("id")),
                                    str(body.get("decision")), body.get("choice"), bool(body.get("checks")),
                                    str(body.get("reason") or ""))
                _log_manager_op(str(body.get("store")), str(body.get("week")), "逐件确认", 1, str(body.get("decision")))
                return self._json(200, r)
            if path == "/api/agent/decide_all":
                _require_manager(role)
                r = _agent().decide_all(str(body.get("store")), str(body.get("week")), body.get("choices") or {})
                if r.get("accepted"):
                    _log_manager_op(str(body.get("store")), str(body.get("week")), "一键采纳推荐", r["accepted"], "、".join(r.get("appointments") or []))
                return self._json(200, r)
            if path == "/api/durfill/ack":
                return self._json(200, durfill_ack(body, role))
            if path == "/api/demo/reset":
                return self._json(200, demo_reset(role))
            if path == "/api/schedule":
                return self._json(200, action_schedule(body, role))
            if path == "/api/resolve":
                return self._json(200, action_resolve(body, role))
            if path == "/api/notice/understand":
                return self._json(200, understand_replies(body, role))
            if path == "/api/notice/sent":
                return self._json(200, action_notice_sent(body, role))
            if path == "/api/reply":
                return self._json(200, action_reply(body, role))
            if path == "/api/pref_check":
                _require_frontdesk(role)
                if str(ROOT) not in sys.path:
                    sys.path.insert(0, str(ROOT))
                import paiban as P
                chk = P.pref_check(str(body.get("store") or ""), str(body.get("id") or ""), str(body.get("text") or ""))
                return self._json(200, {"ok": True, "feasible": chk["ok"], "understood": chk["understood"], "msg": chk["msg"], "alts": chk.get("alts", [])})
            if path == "/api/desk/chat":
                _require_frontdesk(role)
                return self._json(200, _agent().desk_chat(str(body.get("store") or ""), str(body.get("text") or ""), body.get("history") or None))
            if path == "/api/desk/ack":
                return self._json(200, action_desk_ack(body, role))
            if path == "/api/desk/focus":
                _require_frontdesk(role)
                return self._json(200, _agent().desk_focus(str(body.get("store") or ""), str(body.get("id") or "")))
            if path == "/api/desk/apply":
                _require_frontdesk(role)
                r = _agent().desk_apply(str(body.get("store") or ""), str(body.get("mid") or ""), str(body.get("decision") or ""))
                return self._json(200, dict(r, ok=True, applied=r.get("ok")))
            if path == "/api/apply":
                return self._json(200, action_apply(body, role))
            if path == "/api/publish":
                return self._json(200, action_publish(body, role))
            if path == "/api/reject":
                return self._json(200, action_reject(body, role))
            if path == "/api/nl":
                return self._json(200, action_nl(body, role))
            if path == "/api/nl/apply":
                return self._json(200, action_nl_apply(body, role))
            return self._json(404, {"ok": False, "error": "接口不存在"})
        except AuthError as e:
            return self._json(401, {"ok": False, "error": str(e)})
        except PermissionError as e:
            return self._json(403, {"ok": False, "error": str(e)})
        except Exception as e:
            return self._json(400, {"ok": False, "error": str(e)})


def main():
    parser = argparse.ArgumentParser(description="听澜 · 门店排班工作台")
    # 云平台部署：平台给 PORT，监听地址用 PAIBAN_WEB_HOST=0.0.0.0；本机双击启动不受影响（仍是 127.0.0.1:8899）
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT") or os.environ.get("PAIBAN_WEB_PORT", "8899")))
    parser.add_argument("--host", default=os.environ.get("PAIBAN_WEB_HOST", "127.0.0.1"))
    args = parser.parse_args()
    if not STATIC.is_dir():
        print("缺少 static 目录：" + str(STATIC), file=sys.stderr)
        return 1
    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    print("听澜排班工作台已启动：http://%s:%d" % (args.host, args.port))
    print("数据目录：%s" % (ROOT / "结果"))
    ls = llm_status()
    print("大模型：" + ("已接入 %s（%s）" % (ls["provider"], ls["model"] or "未设模型名") if ls["on"] else "没有接入（启动时没填 Key），AI 助手只用本地规则"))
    if ls["on"] and ls["provider"] == "DeepSeek":
        print("思考模式：" + ("开（PAIBAN_LLM_THINKING=on，每步会慢一些）" if os.environ.get("PAIBAN_LLM_THINKING", "").lower() in ("on", "1", "enabled") else "关（演示更快；要打开就设 PAIBAN_LLM_THINKING=on）"))
    print("代码所在文件夹：%s" % ROOT)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

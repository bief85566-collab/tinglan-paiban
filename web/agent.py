"""听澜排班智能体（第 11 组 · 模拟数据）

马具（Harness）的几块零件都在这里：
- 大模型：决定下一步做什么（DeepSeek / 千问，Key 只从环境变量读）；
- 循环：目标 → 调工具 → 看结果 → 再决定，直到把需要人拍板的事交出来；
- 工具：读收件箱、读表、导入并排班、查规则、看缺口、算变动方案（计算全由 paiban.py 做）；
- 技能（Skills）：skills/ 下的说明书，模型需要时自己加载；
- 上下文管理：工具输出过长就截断成摘要再给模型；
- 记忆：每一周的对话和运行记录写在 结果/<数据集>/智能体.json；
- 人审：智能体只能“提交待确认”，处理缺口、采用方案、发布都要店长点头；
- 护栏：不许编造编号和数字，提交的建议会被程序逐条核对。
没配大模型时，按同一套工具走固定流程，并在界面上写明。
"""

from __future__ import annotations

import datetime as dt
import json
import re
import sys
import threading
import traceback
import urllib.error
import urllib.request
import uuid

A = None  # web/app.py 模块，启动时由 setup() 注入
_LOCK = threading.Lock()
_RUNNING: dict[str, str] = {}
MAX_STEPS = 12
TOOL_TEXT_LIMIT = 6000


def setup(app_module):
    global A
    A = app_module


# ---------------------------------------------------------------- 存储（记忆 + 日志）
def _path(ds):
    return A.ROOT / "结果" / ds / "智能体.json"


def load(ds) -> dict:
    p = _path(ds)
    try:
        d = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    except Exception:
        d = {}
    d.setdefault("runs", [])
    d.setdefault("proposals", [])
    d.setdefault("chat", [])
    d.setdefault("question", None)
    d.setdefault("declined", {})
    d.setdefault("topics", [])        # 已做完的话题：只留一行摘要
    d.setdefault("topic", None)       # 正在处理的这件事
    _retain(d)
    return d


# ---------------------------------------------------------------- 对话按“一件事”分段 + 保存期限（规则见 skills/总则/对话保存规则.md）
KEEP_DAYS = 30          # 门店可改：原始对话保存天数；摘要在这一周发布后再留这么多天


def _days_since(t):
    try:
        return (dt.datetime.now() - dt.datetime.strptime(str(t)[:16], "%Y-%m-%d %H:%M")).days
    except Exception:
        return 0


def _retain(d):
    """原始对话超过保存期就删；摘要只在这一周发布后满期才删。决策记录（proposals）不在这里处理"""
    d["chat"] = [m for m in d["chat"] if _days_since(m.get("time")) <= KEEP_DAYS]
    old = [m for m in d["chat"] if "topic" not in m]      # 改版前存下的对话：算进当前这件事
    if old:
        tid = _cur_topic(d, next((m["text"] for m in old if m["role"] == "user"), ""))["id"]
        for m in old:
            m["topic"] = tid
    pub = d.get("publishedAt")
    if pub and _days_since(pub) > KEEP_DAYS:
        d["topics"] = []


def _cur_topic(d, text=""):
    t = d.get("topic")
    if not t:
        n = max([x.get("id", 0) for x in d["topics"]] + [0]) + 1
        t = d["topic"] = {"id": n, "title": "", "start": _now()}
    if text and not t.get("title"):
        t["title"] = _clip(text, 20)
    return t


def _clip(x, n):
    x = re.sub(r"\s+", " ", str(x or "")).strip()
    return x if len(x) <= n else x[:n] + "…"


def topic_msgs(d):
    t = d.get("topic")
    return [m for m in d["chat"] if t and m.get("topic") == t["id"]]


def close_topic(store, week) -> dict:
    """店长点“开始新话题”：当前这件事折成一行摘要，后面大模型只看新话题"""
    ds = A.dataset_for(store, week)
    with _LOCK:
        if ds in _RUNNING:
            return {"ok": False, "error": "智能体还在处理上一句，等它说完再开新话题"}
    d = load(ds)
    t = d.get("topic")
    if t:
        ms = topic_msgs(d)
        last = next((m["text"] for m in reversed(ms) if m["role"] == "agent"), "")
        if ms:
            d["topics"].append({"id": t["id"], "title": t.get("title") or "未命名", "start": t.get("start"), "end": _now(),
                                "summary": _clip(re.split(r"[。\n]", last)[0], 40)})
            d["topics"] = d["topics"][-12:]
        d["topic"] = None
    save(ds, d)
    return {"ok": True}


_CMD_RE = re.compile(r"`[^`]*`|(?:python3?\s+\S+\.py[^\n。；]*)|(?:\b(?:publish|resolve|propose|schedule|decide)\s+S\d{2}-\d{8}[^\n。；]*)|--confirm\b")


def no_cmd(text):
    """大模型的回话里不许出现程序命令；有就换成按钮说明（客户直接看这一页）"""
    s = str(text or "")
    if not _CMD_RE.search(s):
        return s
    pub = bool(re.search(r"publish|发布", s))
    out = []
    for part in re.split(r"(?<=[。！？\n])", s):
        if not _CMD_RE.search(part):
            out.append(part)
            continue
        rest = _CMD_RE.sub("", part)
        if re.search(r"运行|执行|输入|命令|敲|跑一下|用\s*$", rest) or len(re.sub(r"\W", "", rest)) < 4:
            continue                       # 整句都是在教人敲命令：去掉
        rest = re.sub(r"[：:，,]\s*(?=[。！？\n]|$)", "", rest)
        out.append(re.sub(r"[ \t]{2,}", " ", rest))
    s = "".join(out).strip()
    tip = "点右上角的“发布”按钮就行。" if pub else "在上面的卡片里点按钮操作就行。"
    return (s + ("" if s.endswith(("。", "！", "？")) else "。") + tip) if s else tip


def save(ds, d):
    p = _path(ds)
    p.parent.mkdir(parents=True, exist_ok=True)
    d["runs"] = d["runs"][-20:]
    d["chat"] = d["chat"][-60:]
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)
    _export_tables(ds)


def _export_tables(ds):
    """智能体的建议、运行记录也是本体的一部分：每次保存后重新导出本体表。"""
    try:
        if str(A.ROOT) not in sys.path:
            sys.path.insert(0, str(A.ROOT))
        import ontology_tables
        if (A.ROOT / "结果" / ds / "state.json").exists():
            ontology_tables.export(ds)
    except Exception:
        pass


def _now():
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------- 技能
def skills_dir():
    """单窗口（网页自带智能体）用 skills_网页/ 里那套“工具版”说明；
    Harness 模式用 skills/ 里那套“命令行版”说明。"""
    try:
        if A is not None and not A.harness_mode() and (A.ROOT / "skills_网页").is_dir():
            return A.ROOT / "skills_网页"
    except Exception:
        pass
    return A.ROOT / "skills"


def skill_index() -> list[dict]:
    out = []
    d = skills_dir()
    if d.is_dir():
        for f in sorted(d.glob("*/SKILL.md")):
            txt = f.read_text(encoding="utf-8")
            m = re.search(r"^description:\s*(.+)$", txt, re.M)
            out.append({"name": f.parent.name, "description": m.group(1).strip() if m else ""})
    return out


def skill_text(name) -> str | None:
    f = skills_dir() / name / "SKILL.md"
    if not f.exists() or ".." in name or "/" in name:
        return None
    return f.read_text(encoding="utf-8")


def _churn() -> dict:
    """缺口卡上显示的“顾客流失概率”：和估算成本用同一套参数（paiban.COST_PARAMS 默认情景），不另编数字"""
    try:
        import paiban as P
        p = {k: v for k, _, v, *_ in P.COST_PARAMS}
        return {"rebook": float(p["churn_rebook"]), "carry": float(p["churn_carry"]), "cancel": float(p["churn_cancel"])}
    except Exception:
        return {}


# ---------------------------------------------------------------- 解析 paiban.py 的输出
def parse_gaps(text: str) -> list[dict]:
    gaps, g = [], None
    for line in text.splitlines():
        m = re.match(r"^■\s+(\S+)\s+(.+)$", line)
        if m:
            desc = re.sub(r"\s+", " ", m.group(2)).strip()
            g = {"id": m.group(1), "desc": desc, "reason": "", "options": [], "none": False, "wait": desc.startswith("候补")}
            gaps.append(g)
            continue
        if not g:
            continue
        if "排不上的原因：" in line:
            g["reason"] = line.split("排不上的原因：", 1)[1].strip()
        m = re.match(r"^\s+(keep|r\d|later|next|ask|skip|back)\s+(.+)$", line)
        if m:
            txt = m.group(2)
            g["options"].append({"key": m.group(1), "text": re.sub(r"\s*←\s*推荐.*$", "", txt).strip(), "rec": "← 推荐" in txt})
        if "顾客说方便的时间：" in line:
            g["pref"] = line.split("顾客说方便的时间：", 1)[1].strip()
        if "没有可行做法" in line:
            g["none"] = True
    for g in gaps:
        rec = next((o for o in g["options"] if o["rec"]), None)
        g["rec"] = rec["key"] if rec else None
    return gaps


def parse_plans(text: str) -> dict:
    plans, verify, affected, stab = [], "", "", ""
    for line in text.splitlines():
        if line.startswith("【稳不稳】"):
            stab = line[len("【稳不稳】"):].strip()
        if line.startswith("【检验】"):
            verify = line[len("【检验】"):].strip()
        elif line.startswith("受影响的预约："):
            affected = line.split("：", 1)[1].strip()
        mi = re.match(r"【分项\s+([A-Z])】(.*)", line)
        if mi:
            for p in plans:
                if p["key"] == mi.group(1):
                    p["items"] = [x.strip() for x in mi.group(2).split("；") if x.strip()]
            continue
        m = re.match(r"方案\s+([A-Z]).*?成本\s+([\d.]+)", line)
        if m:
            bad = re.search(r"违反硬规则：([^。]+)", line)
            money = re.search(r"估算约 S\$[\d.]+（[^）]*）", line)
            wt = re.search(r"权重\s+([\d.]+)", line)
            plans.append({"key": m.group(1), "cost": float(m.group(2)), "weight": float(wt.group(1)) if wt else None,
                          "money": money.group(0) if money else "", "items": [],
                          "content": (line.split("内容：", 1)[1].strip() if "内容：" in line else line.strip()),
                          "consent": "需员工同意改班" in line, "rec": "← 成本最低" in line,
                          "bad": bad.group(1) if bad else ""})
    return {"plans": plans, "verify": verify, "affected": affected, "stab": stab}


def _short(obj) -> str:
    """上下文管理：给模型的工具结果超过上限就截断，并注明。"""
    s = json.dumps(obj, ensure_ascii=False)
    if len(s) > TOOL_TEXT_LIMIT:
        s = s[:TOOL_TEXT_LIMIT] + '…（内容太长，已截断；需要细节请再调用更具体的工具）"'
    return s


# ---------------------------------------------------------------- 运行上下文
class Ctx:
    def __init__(self, store, week, ds, run, data):
        self.store, self.week, self.ds, self.run, self.data = store, week, ds, run, data
        self.stop = False

    def step(self, kind, title, detail="", ok=True):
        self.run["steps"].append({"t": _now()[11:], "kind": kind, "title": title, "detail": detail, "ok": ok})
        save(self.ds, self.data)

    def has_state(self):
        return A._state_path(self.ds).exists()

    def kpi(self):
        try:
            ov = A.overview(self.ds)
            return {"status": ov["status"], **ov["kpi"]}
        except Exception:
            return None


# ---------------------------------------------------------------- 工具（智能体能调用的）
def t_load_skill(ctx, name=""):
    txt = skill_text(name)
    if txt is None:
        return {"error": "没有这个技能。可用：" + "、".join(s["name"] for s in skill_index())}
    ctx.step("skill", "加载技能：" + name, txt.split("---", 2)[-1].strip()[:600])
    return {"skill": name, "content": txt}


def t_list_inbox(ctx):
    files = A.inbox_files(ctx.store)
    mine = [f for f in files if f.get("week") == ctx.week]
    out = [{"file": f["file"], "week": f["week"], "count": f["count"], "ok": f["ok"],
            "thisWeek": f.get("week") == ctx.week, "alreadyImported": bool(f.get("imported")),
            "errors": f["errors"]} for f in files]
    src = A._source_info(ctx.ds)
    ctx.step("tool", "读收件箱", "预约表收件箱/%s：共 %d 个文件，属于 %s 这一周的 %d 个%s" % (
        ctx.store, len(files), A._week_range(ctx.week), len(mine),
        ("；这一周已导入 %s" % src["file"]) if src else ""))
    return {"folder": "预约表收件箱/" + ctx.store, "files": out, "thisWeek": A._week_range(ctx.week),
            "datasetExists": ctx.has_state(), "importedFrom": src}


def _inbox_bytes(ctx, file):
    f = A.INBOX / ctx.store / file
    if not f.is_file() or f.parent != A.INBOX / ctx.store:
        return None, None
    return f, f.read_bytes()


def t_read_table(ctx, file=""):
    f, data = _inbox_bytes(ctx, file)
    if f is None:
        return {"error": "收件箱里没有文件 %s" % file}
    res = A._importer().parse_file(data, f.name, A._projects(ctx.store))
    by_day, by_proj = {}, {}
    for r in res["rows"]:
        by_day[r["日期"]] = by_day.get(r["日期"], 0) + 1
        by_proj[r["项目"]] = by_proj.get(r["项目"], 0) + 1
    ctx.step("tool", "读预约表：" + file, ("%d 张，%s；%s" % (res["count"], A._week_range(res["week_start"]) if res["week_start"] else "",
                                                      "、".join("%s %d" % kv for kv in by_proj.items()))) if res["ok"] else "读不懂：" + "；".join(res["errors"][:3]), ok=res["ok"])
    return {"ok": res["ok"], "week": res["week_start"], "count": res["count"], "byDay": by_day,
            "byService": by_proj, "errors": res["errors"][:5], "sample": res["rows"][:3]}


def t_import_and_schedule(ctx, file=""):
    f, data = _inbox_bytes(ctx, file)
    if f is None:
        return {"error": "收件箱里没有文件 %s" % file}
    res = A._importer().parse_file(data, f.name, A._projects(ctx.store))
    if not res["ok"]:
        return {"error": "这张表读不懂：" + "；".join(res["errors"][:3])}
    if res["week_start"] != ctx.week:
        return {"error": "这张表是 %s 那一周的，不是现在选中的 %s" % (A._week_range(res["week_start"]), A._week_range(ctx.week))}
    if ctx.has_state():
        st = A.read_state(ctx.ds)
        if st.get("published") or st.get("dirty") or st.get("ver", 1) > 1:
            return {"needConfirm": True, "reason": "这一周已经有排好的版本（%s），重新导入会让这一周从 V1 重来。请用 propose 提交 reimport，让店长决定。" % A._status_text(st)}
    out = A.import_week(ctx.store, res, f.name, data, "智能体从收件箱读取")
    if not out.get("ok"):
        ctx.step("tool", "导入并排班", out.get("error", "失败"), ok=False)
        return {"error": out.get("error")}
    ctx.run["source"] = __import__("hashlib").sha256(data).hexdigest()[:16]   # 记下这次读的是哪张表（内容指纹 = 文件编号）
    k = ctx.kpi() or {}
    hol = [l.split("】", 1)[1] for l in (out.get("output") or "").splitlines() if l.startswith("【公众假期】")]
    ctx.step("tool", "导入并排班", "%s：%d 张预约，排上 %s 张，缺口 %s 张%s" % (out["label"], out["count"], k.get("assigned"), k.get("gaps"), ("。" + " ".join(hol)) if hol else ""))
    return {"ok": True, "week": out["label"], "kpi": k, "holidays": hol}


def t_check_rules(ctx):
    if not ctx.has_state():
        return {"error": "这一周还没排班"}
    code, out = A._run(["paiban.py", "check", ctx.ds])
    bad = [l.strip() for l in out.splitlines() if l.strip().startswith("✗")]
    head = next((l for l in out.splitlines() if l.startswith("【程序检查】")), "")
    ctx.step("tool", "查规则", head.replace("【程序检查】", "") + ("：" + "；".join(bad[:3]) if bad else ""), ok=not bad)
    return {"summary": head, "failed": bad, "kpi": ctx.kpi()}


def t_analyse_gaps(ctx):
    if not ctx.has_state():
        return {"error": "这一周还没排班"}
    code, out = A._run(["paiban.py", "gaps", ctx.ds])
    gaps = parse_gaps(out)
    ctx.data["lastGaps"] = gaps
    real = [g for g in gaps if not g["wait"]]
    wl = [g for g in gaps if g["wait"]]
    ctx.step("tool", "比较缺口的处理方式", (("%d 个缺口；" % len(real) + "，".join(
        "%s→%s" % (g["id"], g["rec"] or "无可行做法") for g in real[:8])) if real else "没有缺口") + (
        "；候补 %d 单（%s）" % (len(wl), "，".join("%s%s" % (g["id"], " 原时段空出来了" if g["rec"] == "back" else " 原时段仍满") for g in wl)) if wl else ""))
    return {"gaps": [{"id": g["id"], "desc": g["desc"], "reason": g["reason"][:120], "recommended": g["rec"], "waitlist": g["wait"],
                      "options": [{"key": o["key"], "text": o["text"][:140]} for o in g["options"]], "noWorkableOption": g["none"]} for g in gaps]}


def t_plan_change(ctx, type="", staff=None, date=None, part=None, appointment=None, minutes=None, room=None, time=None, project=None):
    if not ctx.has_state():
        return {"error": "这一周还没排班"}
    t = (type or "").strip()
    need = {"leave": ["staff", "date", "part"], "add": ["date", "time", "project"], "late": ["appointment", "minutes"],
            "overrun": ["appointment", "minutes"], "room": ["room", "date"], "cancel": ["appointment"]}.get(t)
    if need is None:
        return {"error": "type 只能是 leave / add / late / overrun / room / cancel"}
    vals = {"staff": staff, "date": date, "part": part, "appointment": appointment, "minutes": minutes, "room": room, "time": time, "project": project}
    missing = [k for k in need if vals.get(k) in (None, "", 0)]
    if t == "leave" and part not in (None, "") and part not in ("全天", "上午", "下午"):
        missing.append("part")
    if missing:
        names = {"staff": "员工", "date": "日期", "part": "全天/上午/下午", "appointment": "预约编号", "minutes": "分钟数", "room": "工位", "time": "时间", "project": "项目"}
        ctx.step("tool", "算变动方案", "信息不全，缺：" + "、".join(names.get(m, m) for m in missing) + "，不自己假设", ok=False)
        return {"missing": missing, "hint": "信息不全，请用 ask_manager 问店长，不要自己假设。"}
    args = ["paiban.py", "event", ctx.ds, t]
    if t == "leave":
        args += [str(staff), str(date), str(part)]
    elif t == "add":
        args += [str(date), str(time), str(project)]
    elif t in ("late", "overrun"):
        args += [str(appointment), str(int(minutes))]
    elif t == "cancel":
        args += [str(appointment)]
    else:
        args += [str(room), str(date)]
    code, out = A._run(args)
    if code != 0:
        shown = "这一周还没发布 V1，临时变动要发布后才能录入" if "发布 V1" in out else out[-200:]
        ctx.step("tool", "算变动方案", shown, ok=False)
        return {"error": out[-400:]}
    r = parse_plans(out)
    label = next((l.split("：", 1)[1] for l in out.splitlines() if l.startswith("临时变动：")), t)
    ctx.data["lastEvent"] = {"label": label, **r}
    rec = next((p for p in r["plans"] if p["rec"]), None)
    ctx.step("tool", "算变动方案：" + label, "%d 个方案%s。%s" % (len(r["plans"]), "，推荐 %s（约 S$%g · 权重 %g）" % (rec["key"], rec["cost"], rec.get("weight") or 0) if rec else "，没有可推荐的", r["verify"]))
    refill = next((l[len("【补位】"):] for l in out.splitlines() if l.startswith("【补位】")), "")
    if refill:
        ctx.step("tool", "看谁能补进空出的时段", refill[:200])
    return {"change": label, "affected": r["affected"], "plans": r["plans"], "verify": r["verify"], "stab": r.get("stab", ""), "refill": refill}


def _slot_key(to: str) -> str:
    d, _, r = (to or "").partition("|")
    return ("%s %s" % (d[5:], r)).strip()


def note_declined(ds, appt, to):
    """顾客不同意改到某个时段：记住，之后不再推荐同一个时段。"""
    data = load(ds)
    lst = data["declined"].setdefault(appt, [])
    k = _slot_key(to)
    if k and k not in lst:
        lst.append(k)
    save(ds, data)


def _declined_opt(data, appt, opt_text):
    return any(k and k in opt_text for k in data.get("declined", {}).get(appt, []))


def pick_option(data, g):
    """推荐的做法如果是顾客拒绝过的时段，就换成下一个还没被拒绝的做法。"""
    order = sorted(g["options"], key=lambda o: (not o["rec"], o["key"] == "skip"))
    for o in order:
        if o["key"] != "skip" and not _declined_opt(data, g["id"], o["text"]):
            return o["key"], bool(data.get("declined", {}).get(g["id"]))
    return "skip", bool(data.get("declined", {}).get(g["id"]))


def _open(ctx):
    return [p for p in ctx.data["proposals"] if p["status"] == "open"]


def t_propose(ctx, items=None):
    items = items or []
    errors, added = [], []
    gaps = {g["id"]: g for g in (ctx.data.get("lastGaps") or [])}
    ev = ctx.data.get("lastEvent") or {}
    k = ctx.kpi() or {}
    for it in items:
        act, why = it.get("action"), (it.get("why") or "")[:300]
        if act == "resolve":
            gid, ch = it.get("appointment"), it.get("choice")
            g = gaps.get(gid)
            if not g:
                errors.append("%s 不是当前的缺口（先调用 analyse_gaps）" % gid)
                continue
            opt = next((o for o in g["options"] if o["key"] == ch), None)
            if not opt:
                errors.append("%s 没有选项 %s，可选：%s" % (gid, ch, "、".join(o["key"] for o in g["options"])))
                continue
            if _declined_opt(ctx.data, gid, opt["text"]):
                errors.append("%s 的顾客已经拒绝过这个时段，请换一个选项" % gid)
                continue
            same = next((p for p in _open(ctx) if p["kind"] == "resolve" and p["appointment"] == gid and p.get("choice") == ch and p.get("text") == opt["text"]), None)
            if same:
                continue                 # 一模一样的建议已经在“待你确认”里：不重复提，也不把旧的作废
            for p in _open(ctx):
                if p["kind"] == "resolve" and p["appointment"] == gid:
                    p["status"] = "stale"   # 同一单换了新的建议：旧的作废（页面上不再显示）
            opts = [dict(o, declined=_declined_opt(ctx.data, gid, o["text"])) for o in g["options"]]
            added.append({"kind": "resolve", "appointment": gid, "choice": ch, "text": opt["text"], "desc": g["desc"],
                          "rec": g["rec"] == ch, "options": opts, "why": why, "reason": g.get("reason", ""), "none": g["none"]})
        elif act == "apply_plan":
            key = (it.get("plan") or "").upper()
            pl = next((p for p in ev.get("plans", []) if p["key"] == key), None)
            if not pl:
                errors.append("没有方案 %s（先调用 plan_change）" % key)
                continue
            for p in _open(ctx):
                if p["kind"] == "apply":
                    p["status"] = "stale"
            added.append({"kind": "apply", "plan": key, "label": ev.get("label", ""), "content": pl["content"], "cost": pl["cost"],
                          "money": pl.get("money", ""), "items": pl.get("items", []), "weight": pl.get("weight"),
                          "consent": pl["consent"], "bad": pl["bad"], "verify": ev.get("verify", ""), "stab": ev.get("stab", ""), "why": why,
                          "options": [{"key": p["key"], "text": "%s：%s" % ((p.get("money") or "").split("（")[0] or "约 S$%g" % p["cost"], p["content"][:60]), "bad": p["bad"]} for p in ev.get("plans", [])]})
        elif act == "publish":
            if not k:
                errors.append("这一周还没排班，不能发布")
            elif k.get("gaps") or k.get("pending") or k.get("toInform"):
                errors.append("这一周还有缺口 %s、等顾客选这周时间的 %s、还没告诉顾客确切时间的 %s，处理完才能建议发布" % (k.get("gaps"), k.get("pending"), k.get("toInform", 0)))
            elif "已发布" in (k.get("status") or "") and "草稿" not in (k.get("status") or ""):
                errors.append("当前版本已经发布过，没有新改动")
            else:
                added.append({"kind": "publish", "why": why, "status_text": k.get("status")})
        elif act == "reimport":
            f, _ = _inbox_bytes(ctx, it.get("file") or "")
            if f is None:
                errors.append("收件箱里没有 %s" % it.get("file"))
                continue
            added.append({"kind": "reimport", "file": f.name, "why": why})
        else:
            errors.append("不认识的 action：%s" % act)
    if errors:
        ctx.step("guard", "护栏拦下 %d 条建议" % len(errors), "；".join(errors)[:300], ok=False)
    for p in added:
        p.update({"id": uuid.uuid4().hex[:8], "status": "open", "time": _now(), "by": ctx.run["mode"], "run": ctx.run.get("id", "")})
        ctx.data["proposals"].append(p)
    if added:
        ctx.step("propose", "提交给店长确认：%d 件" % len(added), "；".join(_prop_title(p) for p in added))
        ctx.stop = True
    return {"added": len(added), "errors": errors}


def _prop_title(p):
    if p["kind"] == "reject":
        return "驳回 %s（%s）：%s%s" % (p["appointment"], p.get("result", ""), p.get("reason", ""), "；建议：" + p["advice"] if p.get("advice") else "")
    if p["kind"] == "urgent":
        return "加急插单：%s %s，最早 %s" % (p.get("customer", ""), p["proj"], A._slot_cn(p["options"][0]["when"]))
    if p["kind"] == "resolve":
        return "%s：%s" % (p["appointment"], "这单不接" if p["choice"] == "skip" else ("候补排回原时段" if p["choice"] == "back" else p["text"][:30]))
    if p["kind"] == "apply":
        return "%s：方案 %s" % (p["label"], p["plan"])
    if p["kind"] == "publish":
        return "发布这一周的班表"
    if p["kind"] == "reimport":
        return "重新导入 " + p["file"]
    return p.get("text", "")


def t_ask_manager(ctx, question="", options=None):
    ctx.data["question"] = {"text": question[:300], "options": [str(o)[:30] for o in (options or [])][:6], "time": _now()}
    ctx.step("ask", "问店长", question)
    ctx.stop = True
    return {"ok": True}


# ---------------------------------------------------------------- 只读查询（回答店长的问题用；只查不改）
def _engine():
    if str(A.ROOT) not in sys.path:
        sys.path.insert(0, str(A.ROOT))
    import paiban as P
    return P


def _qstate(ctx):
    if not ctx.has_state():
        return None, None, {"error": "这一周还没排班，先让智能体开始排这一周"}
    P = _engine()
    try:
        S = P.load_store(ctx.ds)
    except SystemExit:
        return None, None, {"error": "读不到这一周的数据"}
    return P, S, A.read_state(ctx.ds)


def _qday(P, S, x):
    import contextlib, io
    x = str(x or "").strip()
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            return P.norm_date(S, x)
    except SystemExit:
        return None


def q_week(ctx):
    P, S, st = _qstate(ctx)
    if not P:
        return st
    cur = st["cur"]
    days = []
    for d in S["days"]:
        aa = [a for a in cur["a"] if a["date"] == d]
        days.append({"date": d, "weekday": P.wd_of(d), "appointments": len(aa), "assigned": sum(a["res"] == "已分配" for a in aa),
                     "gaps": [a["id"] for a in aa if a["res"] == "缺口"], "holiday": S.get("holidays", {}).get(d, ""),
                     "closed": d in S.get("closed", {})})
    hours = {e["id"]: {"role": e["role"], "hours": round(P.hours_cur(S, cur, e["id"]), 1)} for e in S["staff"]}
    r = {"week": A._week_range(ctx.week), "status": P.status_line(st), "summary": P.kpi(cur), "weekCap": P.WEEK_CAP,
         "days": days, "staffHours": hours,
         "waitingCustomerReply": [{"id": x["id"], "now": P.appt_state(st, a)["say"]} for x in st.get("rebook", []) for a in cur["a"] if a["id"] == x["id"]],
         "carriedFromLastWeek": [dict(A.carry_info(a), id=a["id"]) for a in cur["a"] if a.get("carry")]}
    ctx.step("tool", "查这一周", r["summary"])
    return r


def q_day(ctx, date=""):
    P, S, st = _qstate(ctx)
    if not P:
        return st
    d = _qday(P, S, date)
    if not d:
        return {"error": "日期 %s 不在这一周：%s" % (date, "、".join("%s %s" % (P.wd_of(x), x) for x in S["days"]))}
    cur = st["cur"]
    staff = []
    for e in S["staff"]:
        k = cur["s"].get(d, {}).get(e["id"], "休息")
        aa = sorted([a for a in cur["a"] if a["date"] == d and a.get("p") == e["id"]], key=lambda a: a["t"])
        staff.append({"staff": e["id"], "role": e["role"], "shift": k, "leave": P.leave_part(cur, d, e["id"]),
                      "lunch": P.hm(cur["lunch"][d + e["id"]]) if cur.get("lunch", {}).get(d + e["id"]) is not None else "",
                      "worksThisWeekday": P.widx(d) in e["avail"],
                      # occupiedSlot = 这个人这段时间被占着；顾客是不是一定来，看 now（“先替顾客留着”的还没定）
                      "appointments": [{"id": a["id"], "occupiedSlot": a["occ"], "project": a["proj"], "room": a["w"], "now": P.appt_state(st, a)["say"],
                                        "carried": P.carry_label(a)} for a in aa]})
    gaps = [{"id": a["id"], "originalTime": a["occ"], "project": a["proj"], "reason": P.why_txt(a.get("why"))} for a in cur["a"] if a["date"] == d and a["res"] == "缺口"]
    others = [{"id": a["id"], "now": P.appt_state(st, a)["say"]} for a in cur["a"] if a["date"] == d and a["res"] not in ("缺口", "已分配") and not a.get("p")]
    r = {"date": d, "weekday": P.wd_of(d), "holiday": S.get("holidays", {}).get(d, ""), "closed": d in S.get("closed", {}),
         "open": P.hm(S["open"]), "close": P.hm(P.close_of(S, d)), "staff": staff, "gaps": gaps, "notScheduledOthers": others}
    ctx.step("tool", "查 %s %s 的班表" % (P.wd_of(d), d[5:]), "%d 人上班，%d 个缺口%s" % (sum(x["shift"] not in ("休息", "请假") for x in staff), len(gaps), "；" + r["holiday"] if r["holiday"] else ""))
    return r


def q_staff(ctx, staff=""):
    P, S, st = _qstate(ctx)
    if not P:
        return st
    e = next((x for x in S["staff"] if x["id"] == str(staff).strip().upper()), None)
    if not e:
        return {"error": "没有员工 %s。这家店的员工：%s" % (staff, "、".join("%s（%s）" % (x["id"], x["role"]) for x in S["staff"]))}
    cur = st["cur"]
    days = []
    for d in S["days"]:
        aa = sorted([a for a in cur["a"] if a["date"] == d and a.get("p") == e["id"]], key=lambda a: a["t"])
        days.append({"date": d, "weekday": P.wd_of(d), "shift": cur["s"].get(d, {}).get(e["id"], "休息"), "leave": P.leave_part(cur, d, e["id"]),
                     "hours": round(P.day_hours(S, cur, d, e["id"]), 1),
                     "appointments": ["%s %s %s%s" % (a["id"], a["occ"], a["proj"], "" if a["res"] == "已分配" else "（%s）" % P.STATE_SHORT.get(P.appt_state(st, a)["code"], a["res"])) for a in aa]})
    sameRole = [x["id"] for x in S["staff"] if x["role"] == e["role"] and x["id"] != e["id"]]
    r = {"staff": e["id"], "role": e["role"], "canWorkWeekdays": [P.wd_of(d) for d in S["days"] if P.widx(d) in e["avail"]],
         "weekHours": round(P.hours_cur(S, cur, e["id"]), 1), "weekCap": P.WEEK_CAP, "days": days,
         "sameRoleColleagues": sameRole, "appointmentsThisWeek": sum(len(x["appointments"]) for x in days)}
    ctx.step("tool", "查员工 %s" % e["id"], "%s，本周 %s 小时（上限 %s），%d 张预约" % (e["role"], r["weekHours"], P.WEEK_CAP, r["appointmentsThisWeek"]))
    return r


def q_appointment(ctx, appointment=""):
    P, S, st = _qstate(ctx)
    if not P:
        return st
    i = str(appointment).strip().upper()
    a = next((x for x in st["cur"]["a"] if x["id"] == i), None)
    if not a:
        return {"error": "这一周没有预约 %s" % i}
    hist = [{"time": r.get("created", ""), "kind": {"back": "候补转正", "next": "顺延下周", "ask": "问顾客哪些时间方便（没有给顾客任何时段）", "inform": "告诉顾客已排好的时间"}.get(r.get("kind"), "改约"),
             "from": r.get("from", ""), "offered": [] if r.get("kind") == "ask" else (r.get("opts") or [r.get("to")]),
             "customerReply": r.get("replyText", "还没回复")} for r in st.get("noticeLog", []) + st.get("rebook", []) if r.get("id") == i]
    ns = P.appt_state(st, a)
    # 时间分开写：visitTime 只有排上了才有；originalTime 是原来约的；offeredSlots 是给顾客挑的；heldSlot 是先替顾客留着、还没定的
    r = {"id": i, "now": ns["say"], "visitTime": ns["visit"], "originalTime": ns["original"], "offeredSlots": ns["offered"], "heldSlot": ns["held"],
         "project": a["proj"], "customer": a["c"], "registered": a["reg"],
         "status": ns["say"], "staff": a.get("p") or "", "room": a.get("w") or "", "needsRole": a.get("role", ""), "needsRoom": a.get("room", ""),
         "whyNotScheduled": P.why_txt(a.get("why")) if a["res"] in ("缺口", "候补") else "",
         "firstProblem": ("最初排班时排不上：" + P.why_txt(a.get("why"))) if a.get("why") and a["res"] not in ("缺口", "候补") else "",
         "carriedFrom": P.carry_label(a), "carryStory": A.carry_info(a),
         "customerDeclinedSlots": a.get("declined") or [], "customerPreferredTime": a.get("pref") if isinstance(a.get("pref"), str) else "", "noticeHistory": hist}
    if a["res"] in ("缺口", "候补"):
        out = A._run(["paiban.py", "gaps", ctx.ds])[1]
        g = next((x for x in parse_gaps(out) if x["id"] == i), None)
        if g:
            r["options"] = [{"key": o["key"], "text": o["text"], "recommended": o["rec"]} for o in g["options"]]
        blk = re.search(r"^■ %s .*?(?=^■ |\Z)" % re.escape(i), out, re.M | re.S)
        # 程序比较过的每种做法：可不可行、成本、依据（回答“为什么推荐改约不推荐换人”用）
        r["comparedOptions"] = [l.strip()[2:] for l in (blk.group(0).splitlines() if blk else []) if l.startswith("  - ")]
    ctx.step("tool", "查预约 %s" % i, ns["say"][:120])
    return r


def q_settings(ctx):
    rules = []
    try:
        if str(A.ROOT) not in sys.path:
            sys.path.insert(0, str(A.ROOT))
        import ontology_tables as O
        rules = ["%s（%s）%s" % (c, t, n) for c, t, n, _ in O.RULES]
    except Exception:
        pass
    r = {"facts": week_facts(ctx), "rules": rules}
    ctx.step("tool", "查门店设置和规则", r["facts"][:120])
    return r


TOOLS = {
    "q_week": (q_week, "【只查不改】这一周总览：每天多少预约、哪天是公众假期/闭店、缺口有哪些、每人周工时、谁在等顾客回复、哪些是上周顺延来的。", {}, []),
    "q_day": (q_day, "【只查不改】某一天的班表：每个员工的班次、请假、午休、接了哪些预约，当天的缺口和原因。",
              {"date": {"type": "string", "description": "YYYY-MM-DD、11-26 或 周四"}}, ["date"]),
    "q_staff": (q_staff, "【只查不改】某个员工这一周：每天班次、工时、接了哪些预约，周工时和上限，同岗位还有谁。",
                {"staff": {"type": "string", "description": "员工编号，如 E03"}}, ["staff"]),
    "q_appointment": (q_appointment, "【只查不改】某张预约：时间、项目、顾客、谁接待、状态、排不上的原因、可选做法、通知和顾客回复记录、是否上周顺延来的。",
                      {"appointment": {"type": "string", "description": "预约编号，如 A0044"}}, ["appointment"]),
    "q_settings": (q_settings, "【只查不改】门店设置（营业时间、周工时上限、成本权重、最多顺延次数、公众假期处理）和全部规则清单。", {}, []),
    "load_skill": (t_load_skill, "加载一个技能说明书（读取预约表 / 处理排班缺口 / 临时变动 / 回答问题），按里面的步骤做。",
                   {"name": {"type": "string", "description": "技能名"}}, ["name"]),
    "list_inbox": (t_list_inbox, "列出这家门店“预约表收件箱”里的表：是哪一周、多少张、是否已导入。", {}, []),
    "read_table": (t_read_table, "读一张收件箱里的预约表，返回张数、按天和按项目的统计、读不懂的行。",
                   {"file": {"type": "string"}}, ["file"]),
    "import_and_schedule": (t_import_and_schedule, "把收件箱里这一周的表导入，并按先约先得排出 V1 草稿。", {"file": {"type": "string"}}, ["file"]),
    "check_rules": (t_check_rules, "用排班程序逐条检查 9 项规则，返回不通过的项和当前统计。", {}, []),
    "analyse_gaps": (t_analyse_gaps, "列出所有缺口，每个缺口的可选做法（keep 换人 / r 交给客服问顾客改约 / later 按顾客偏好约到以后 / next 顺延下周 / skip 不接）和程序推荐。", {}, []),
    "plan_change": (t_plan_change, "临时变动：算出所有方案和【检验】结论。只算不改。",
                    {"type": {"type": "string", "enum": ["leave", "add", "late", "overrun", "room", "cancel"], "description": "cancel = 顾客取消已经排好的预约（要 appointment）"},
                     "staff": {"type": "string", "description": "员工编号，如 E01"},
                     "date": {"type": "string", "description": "日期 YYYY-MM-DD 或 周四"},
                     "part": {"type": "string", "enum": ["全天", "上午", "下午"]},
                     "appointment": {"type": "string", "description": "预约编号，如 A0037"},
                     "minutes": {"type": "integer"}, "room": {"type": "string"},
                     "time": {"type": "string", "description": "HH:MM"}, "project": {"type": "string"}}, ["type"]),
    "propose": (t_propose, "把需要店长拍板的事提交为“待确认”。调用后本轮结束。",
                {"items": {"type": "array", "items": {"type": "object", "properties": {
                    "action": {"type": "string", "enum": ["resolve", "apply_plan", "publish", "reimport"]},
                    "appointment": {"type": "string"}, "choice": {"type": "string"}, "plan": {"type": "string"},
                    "file": {"type": "string"}, "why": {"type": "string"}}, "required": ["action"]}}}, ["items"]),
    "ask_manager": (t_ask_manager, "信息不全或需要店长人工判断时提问，可给几个选项。调用后本轮结束。",
                    {"question": {"type": "string"}, "options": {"type": "array", "items": {"type": "string"}}}, ["question"]),
}


def tool_specs():
    return [{"type": "function", "function": {"name": n, "description": d,
                                               "parameters": {"type": "object", "properties": props, "required": req}}}
            for n, (_, d, props, req) in TOOLS.items()]


EVENT_WORDS = r"请假|迟到|晚到|超时|拖堂|新增|加约|加一个|不可用|坏了|来不了|调休|发布|采纳|处理一下|帮我排|重新排|读一下|导入"


def is_question(text: str) -> bool:
    """店长只是在问问题（不是让它做事）：有问句的样子，又没有变动或操作的词"""
    t = text or ""
    return bool(re.search(r"[？?]|吗|什么|怎么|为什么|为啥|如何|哪个|是不是|多少", t)) and not re.search(EVENT_WORDS, t)


def call_tool(ctx, name, args):
    fn = TOOLS.get(name, (None,))[0]
    if not fn:
        return {"error": "没有这个工具：%s" % name}
    if name == "propose" and ctx.run.get("trigger") == "message" and is_question(ctx.run.get("text", "")):
        return {"error": "店长这次只是在提问，不能提交建议、不能改任何东西。直接用几句话回答他的问题就行。"}
    try:
        return fn(ctx, **(args or {}))
    except TypeError as e:
        return {"error": "参数不对：%s" % e}
    except Exception as e:
        ctx.step("tool", name + " 出错", str(e)[:200], ok=False)
        return {"error": str(e)[:300]}


# ---------------------------------------------------------------- 大模型
def llm_cfg():
    if str(A.ROOT) not in sys.path:
        sys.path.insert(0, str(A.ROOT))
    import nl_assistant
    return nl_assistant.llm_config()


def llm_chat(cfg, messages, tools=None):
    import nl_assistant
    nl_assistant.llm_tick()
    payload = {"model": cfg["model"], "messages": messages, "tools": tools or tool_specs(), "tool_choice": "auto", "temperature": 0.1,
               **({"thinking": cfg["thinking"]} if cfg.get("thinking") else {})}
    req = urllib.request.Request(cfg["base_url"] + "/chat/completions", data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                                 headers={"Authorization": "Bearer " + cfg["key"], "Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=cfg.get("timeout", 45)) as r:
            data = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read().decode("utf-8", "replace")).get("error", {}).get("message", "")
        except Exception:
            detail = ""
        raise RuntimeError("大模型接口返回 HTTP %d %s" % (e.code, detail[:120]))
    except urllib.error.URLError:
        raise RuntimeError("连不上大模型服务")
    return data["choices"][0]["message"]


def _assistant_msg(m, calls):
    """把模型这一步的回复放回对话。DeepSeek 默认开思考模式：带工具调用时，
    上一步的 reasoning_content 必须原样传回，否则接口返回 400。"""
    out = {"role": "assistant", "content": m.get("content") or ""}
    if calls:
        out["tool_calls"] = calls
    if m.get("reasoning_content"):
        out["reasoning_content"] = m["reasoning_content"]
    return out


def week_facts(ctx) -> str:
    """把这一周的特殊情况（公众假期、门店设置）直接告诉大模型，省得它一步步去猜"""
    out = []
    try:
        d0 = dt.date.fromisoformat(ctx.week)
        for k in range(6):
            day = (d0 + dt.timedelta(days=k)).isoformat()
            h = A._holiday(ctx.store, day)
            if h:
                name, mode = (h.split(" · ") + [""])[:2]
                out.append("%s %s 是新加坡公众假期（%s），门店设置为%s%s" % (day, A._wd(day), name, mode,
                           "：当天不排班，当天的预约全部变成缺口，要改约或顺延" if mode == "闭店" else "：当天上班的人要多付一天工资或补休"))
    except Exception:
        pass
    try:
        import csv as _csv
        row = next((r for r in _csv.DictReader(open(A.DATA / "门店设置.csv", encoding="utf-8-sig")) if r.get("门店编号") == ctx.store[:3]), {})
        if row:
            out.append("门店设置：平日 %s–%s，周六关门 %s，周工时上限 %s 小时；成本权重 改班 %s、换人 %s、改约 %s；顺延次数：%s（都是小组假设，待企业确认）"
                       % (row.get("平日开门"), row.get("平日关门"), row.get("周六关门"), row.get("周工时上限"), row.get("改班成本"),
                          row.get("换人成本"), row.get("改约成本"), row.get("最多顺延次数", "不限")))
    except Exception:
        pass
    return "；".join(out) or "无"


def system_prompt(ctx):
    k = ctx.kpi()
    mem = "\n".join("%s：%s" % ("店长" if m["role"] == "user" else "智能体", m["text"][:150]) for m in topic_msgs(ctx.data)[-6:])
    skills = "\n".join("- %s：%s" % (s["name"], s["description"]) for s in skill_index())
    facts = week_facts(ctx)
    return (
        "你是“听澜排班智能体”，帮社区听力门店 %s 的店长排 %s 这一周的班（第 11 组课程项目，全部是模拟数据）。\n"
        "你做两类事：①店长让你做事时（开始排班、录入请假/迟到等变动、处理缺口），读表、排班、把最优处理方案交给店长拍板；"
        "②店长问问题时（为什么、是什么、怎么回事、多少），先加载技能“回答问题”，用 q_ 开头的只读工具查清楚，再用三五句大白话回答，不 propose、不改任何东西。\n"
        "规则（必须遵守）：\n"
        "1. 计算一律调用工具，不许自己推算班次、工时、成本，也不许编造预约编号、员工编号或数字。\n"
        "1b. 店长看的是网页，不会用命令行：回话里绝不写程序命令、参数或代码（如 publish …、--confirm、python …），要操作就说“点上面卡片里的按钮”或“点右上角的发布按钮”。\n"
        "2. 处理缺口、采用方案、发布、覆盖已排好的周，都只能用 propose 提交待确认，不能自己执行。\n"
        "2b. 改约是客服的事：客服问顾客，顾客选好或同意，客服记下就直接排进草稿，不用店长再确认；你不要替顾客挑时段。店长最后只管发布。\n"
        "3. 这一周的单（缺口、等顾客选这周时间的）都处理完，才能建议发布；改到下周或以后的、候补的单不挡发布。候补的原时段空出来时，用 resolve 的 back 选项建议排回去。\n"
        "3b. 店长可以驳回客服记下的处理（比如“驳回 A0001，那个时间要留给老顾客，建议改下午”）：用固定流程提交给店长确认；驳回后这单退回给客服重新处理，不改时间安排。\n"
        "4. 信息不全（请假没说全天/上午/下午、迟到没说分钟数等）就用 ask_manager 问，不要假设。\n"
        "5. 做任何事之前，先 load_skill 加载对应技能（读取预约表 / 处理排班缺口 / 临时变动 / 回答问题），按里面的步骤做，不要凭记忆。\n"
        "6. 做完（提交了待确认、提了问题，或确实没事可做）就停，用一两句话告诉店长结论。\n"
        "6b. 问“顺延的单 / 上周转来的 / 改到下周或以后的”：先看 q_week 的 carriedFromLastWeek、waitingCustomerReply 和 summary；只查相关的 2–3 单，不要为了找几单把全部预约逐个查。\n"
        "7. 回答问题时：编号、时间、工时、成本都要来自工具结果，不许凭印象说；系统里没有的信息（员工意愿、顾客偏好、企业真实成本、以后的事）直接说没有；"
        "一般性建议要说明“这是一般做法，不是本店数据”；和排班、门店无关的问题，礼貌说明你只负责排班。\n"
        "可用技能：\n%s\n这一周的已知情况（程序给的，直接用）：%s\n当前状态：%s\n顾客拒绝过的改约时段（不要再推荐）：%s\n最近对话：\n%s"
    ) % (ctx.store, A._week_range(ctx.week), skills, facts,
         ("已排班：" + json.dumps(k, ensure_ascii=False)) if k else "这一周还没有排班数据",
         json.dumps(ctx.data.get("declined") or {}, ensure_ascii=False), mem or "（无）")


def status_block(ds, text, limit=4):
    """回答里提到的预约：程序在回答旁边附上一行“系统里现在的状态”。大模型只负责解释；这单现在怎样，以这一行为准"""
    ids = list(dict.fromkeys(re.findall(r"\b[AU]\d{2,4}\b", (text or "").upper())))[:limit]
    if not ids:
        return ""
    try:
        P, st = _engine(), A.read_state(ds)
    except Exception:
        return ""
    lines = []
    for i in ids:
        a = next((x for x in st["cur"]["a"] if x["id"] == i), None)
        if a:
            lines.append("· %s（顾客 %s）：%s" % (i, a.get("c", ""), P.appt_state(st, a)["say"]))
    return ("【系统里现在的状态（程序写的，以这里为准）】\n" + "\n".join(lines)) if lines else ""


def _llm_why(e):
    """大模型出问题时，给店长一句人话（别把 timed out / JSONDecodeError 直接甩到页面上）"""
    import socket
    if isinstance(e, (TimeoutError, socket.timeout)):
        return "等大模型回话超时"
    if isinstance(e, json.JSONDecodeError):
        return "大模型返回的不是 JSON（多半是网关返回了网页）"
    if isinstance(e, (IndexError, KeyError, TypeError, AttributeError)):
        return "大模型返回的内容不完整（没有可用的回答）"
    if isinstance(e, urllib.error.URLError):
        return "连不上大模型服务"
    t = str(e).strip() or e.__class__.__name__
    return t[:80]


PUB_CLAIM_RE = re.compile(r"(已发布|发布成功|已经发布|已采纳|已经采纳|全部采纳)")


def claim_guard(ds, final):
    """大模型嘴上说“已发布 / 已采纳”，但系统里并没有：在回答下面补一句系统核对，以页面为准。
    12-12 加：把“AI 说做完了”和“系统真的做完了”分开，避免店长被一句话骗过去。"""
    if not final or not PUB_CLAIM_RE.search(final):
        return final
    try:
        _engine()
        st = A.read_state(ds)
    except Exception:
        st = None                      # 这一周连排班数据都没有：那更谈不上发布
    if st is None:
        return final.rstrip() + "\n\n【系统核对（程序写的，以这里为准）】这一周还没有排班数据，" \
                                "上面说的“已发布 / 已采纳”还没有发生。"
    pub = bool(st.get("published")) and not st.get("dirty")
    opens = [p for p in (st.get("proposals") or []) if p.get("status") == "open"]
    if pub and not opens:
        return final
    now = "这一周还没发布" if not pub else "这一周发布后又改过，当前是草稿"
    if opens:
        now += "；还有 %d 件在等你确认" % len(opens)
    return final.rstrip() + "\n\n【系统核对（程序写的，以这里为准）】%s，上面说的“已发布 / 已采纳”还没有发生。" % now


def run_llm(ctx, cfg, user_text):
    msgs = [{"role": "system", "content": system_prompt(ctx)}, {"role": "user", "content": user_text}]
    for _ in range(MAX_STEPS):
        m = llm_chat(cfg, msgs)
        calls = m.get("tool_calls") or []
        if m.get("content") and calls:
            ctx.step("think", "想一想", m["content"][:300])
        msgs.append(_assistant_msg(m, calls))
        if not calls:
            return (m.get("content") or "").strip()
        for c in calls:
            fn = c.get("function", {})
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {}
            res = call_tool(ctx, fn.get("name"), args)
            msgs.append({"role": "tool", "tool_call_id": c.get("id", ""), "content": _short(res)})
        if ctx.stop:
            return ""
    ctx.step("say", "步数用完", "已经试了 %d 步，先停在这里。" % MAX_STEPS, ok=False)
    return ""


# ---------------------------------------------------------------- 没接大模型时的固定流程（同一套工具）
def run_fixed_start(ctx):
    t_load_skill(ctx, "读取预约表")
    inbox = t_list_inbox(ctx)
    mine = [f for f in inbox["files"] if f["thisWeek"] and f["ok"]]
    if mine:
        f = mine[-1]
        if not f["alreadyImported"]:
            t_read_table(ctx, f["file"])
            r = t_import_and_schedule(ctx, f["file"])
            if r.get("needConfirm"):
                t_propose(ctx, [{"action": "reimport", "file": f["file"], "why": r["reason"]}])
                return "收件箱里这一周的表和已经排好的不一样，要不要重新导入，请你决定。"
    if not ctx.has_state():
        return "收件箱里还没有 %s %s 这一周的预约表。把表放进“预约表收件箱/%s”，我会自己读。" % (ctx.store, A._week_range(ctx.week), ctx.store)
    t_check_rules(ctx)
    return propose_next(ctx, load_skill=True)


def propose_next(ctx, load_skill=False):
    """看现状提交下一批待确认：先缺口，再等顾客回复，最后发布。"""
    k = ctx.kpi() or {}
    if k.get("gaps") or k.get("waitlist"):
        if load_skill and k.get("gaps"):
            t_load_skill(ctx, "处理排班缺口")
        res = t_analyse_gaps(ctx)
        items = []
        covered = {p["appointment"] for p in _open(ctx) if p["kind"] == "resolve"}
        for g in ctx.data.get("lastGaps") or []:
            if g["id"] in covered:
                continue
            if g["wait"]:
                if g["rec"] == "back":
                    items.append({"action": "resolve", "appointment": g["id"], "choice": "back",
                                  "why": "这位顾客在候补原时段，现在原时段空出来了，建议排回去，再由客服跟顾客确认一次"})
                elif g["rec"] == "next":
                    items.append({"action": "resolve", "appointment": g["id"], "choice": "next",
                                  "why": "原来那天是公众假期闭店，候补等不到，建议顺延到下周同一时间，客服再问顾客一次"})
                continue
            ch, was_declined = pick_option(ctx.data, g)
            if g.get("pref") and ch == "later":
                why = "顾客跟客服说 %s 方便；本周这个时间没有空位，按这个时间往后找到最近的一个。采纳后客服再跟顾客说一次，顾客同意就排进那周" % g["pref"]
            elif g.get("pref") and ch != "skip":
                why = "顾客跟客服说 %s 方便，只在这个时间里找；找到的时间交给客服再问顾客" % g["pref"]
            elif was_declined:
                why = ("顾客不同意上次建议的时间（%s），换成下一个可行做法" % "、".join(ctx.data["declined"][g["id"]])) if ch != "skip" else "顾客拒绝了能找到的时间，%s 这一周没有别的可行做法，需要店长线下联系顾客" % A._week_range(ctx.week)
            else:
                why = "程序比较后推荐这样处理" if ch != "skip" or g["rec"] == "skip" else "%s 这一周找不到可行做法，需要店长先线下联系顾客" % A._week_range(ctx.week)
            items.append({"action": "resolve", "appointment": g["id"], "choice": ch, "why": why})
        if items:
            t_propose(ctx, items)
        if k.get("gaps"):
            return "排好了，还有 %d 个缺口，我给每个都配了处理建议，请你确认。" % k["gaps"]
        if items:
            return "有候补的顾客需要处理（原时段空出来了，或原来那天闭店等不到），建议已经交给你确认。"
    if k.get("toInform"):
        ctx.step("say", "等客服告诉顾客时间", "%d 位顾客已经排进这一周，客服还没告诉他们确切时间" % k["toInform"])
        return "%d 位顾客（上周顺延来的 / 加急插单）已经排进这一周，客服还没告诉他们确切时间；客服告诉顾客、记下顾客说可以，你核对后才能发布。" % k["toInform"]
    if k.get("pending"):
        ctx.step("say", "等客服", "%d 条改约在等顾客选这一周的时间；顾客同意后客服记下就排进草稿。" % k["pending"])
        return "%d 条改约在等顾客选这一周的时间；顾客同意后客服记下就排进草稿，都排好了我再提醒你发布（改到下周或以后的不挡发布）。" % k["pending"]
    st = k.get("status") or ""
    pend_ev = A._safe(lambda: (A.read_state(ctx.ds).get("pending") or {}).get("label"), "")
    if pend_ev and "草稿" in st:
        ctx.step("say", "临时变动还没定", pend_ev)
        return "临时变动“%s”还没定方案，定了才能发布。" % pend_ev
    left = A._safe(lambda: A.unacked_records(ctx.ds), [])
    if "草稿" in st and left:
        ctx.step("say", "等店长核对", "客服记下的 %d 单还没确认：%s" % (len(left), "、".join(r["id"] for r in left)))
        return "这一周的单都处理完了。客服记下的 %d 单（%s）请你先看一眼：没问题点“全部确认”，不同意的驳回给客服；确认后就可以发布。" % (len(left), "、".join(r["id"] for r in left))
    if "草稿" in st:
        t_propose(ctx, [{"action": "publish", "why": "这一周的单都处理完了（缺口 0、等顾客选这周时间的 0），规则检查通过；改到下周或以后的不挡发布" + ("；候补 %d 单不挡发布，原时段空出来我会提醒" % k["waitlist"] if k.get("waitlist") else "")}])
        return "这一周已经全部排好，可以发布了。"
    ctx.step("say", "没有要处理的事", st)
    return "这一周%s，目前没有要你处理的事。有变动直接告诉我。" % (st or "已排好")


def answer_fixed(ctx, text):
    """没接大模型时也能回答三类常见问题：某张预约、某个员工、某一天。用的是同一套只读查询工具，按固定句式回答。"""
    t = text.upper()
    m = re.search(r"A\d{4}", t)
    if m:
        r = q_appointment(ctx, m.group(0))
        if r.get("error"):
            return r["error"]
        s = "%s（%s，顾客 %s）：%s。" % (r["id"], r["project"], r["customer"], r["now"])   # “现在怎样”用程序的统一说法
        cs = r.get("carryStory") or {}
        if cs.get("from"):
            s += "这单是上一周 %s（原约 %s）顺延来的。为什么顺延：%s。顾客的要求：%s。这一周：%s。" % (cs["from"], cs["fromAt"], cs["why"], cs["ask"], cs["result"])
        elif r["carriedFrom"]:
            s += r["carriedFrom"] + "。"
        if r["whyNotScheduled"]:
            s += "排不上的原因：%s。" % r["whyNotScheduled"]
        if r.get("firstProblem"):
            s += r["firstProblem"] + "。"
        if r.get("comparedOptions"):
            s += "程序比较过的做法：" + "；".join(re.sub(r"。依据：.*$", "", x).replace("  ← 推荐", "（推荐）") for x in r["comparedOptions"]) + "。"
        rec = next((o for o in r.get("options", []) if o["recommended"]), None)
        if rec:
            s += "推荐：%s。" % rec["text"]
        if r["noticeHistory"]:
            s += "通知记录：" + "；".join("%s 给了 %d 个时段，%s" % (h["kind"], len(h["offered"]), h["customerReply"]) for h in r["noticeHistory"]) + "。"
        return s
    m = re.search(r"E\d{2}", t)
    if m:
        r = q_staff(ctx, m.group(0))
        if r.get("error"):
            return r["error"]
        days = "，".join("%s %s%s%s" % (d["weekday"], d["shift"], "（%s）" % d["leave"] if d["leave"] else "", " %d 张" % len(d["appointments"]) if d["appointments"] else "") for d in r["days"])
        s = "%s 是%s，这周排了 %s 小时（上限 %s），共 %d 张预约：%s。" % (r["staff"], r["role"], r["weekHours"], r["weekCap"], r["appointmentsThisWeek"], days)
        s += ("同岗位还有 %s。" % "、".join(r["sameRoleColleagues"])) if r["sameRoleColleagues"] else "同岗位只有他一个人，这个岗位的单都只能由他做。"
        return s
    m = re.search(r"周[一二三四五六日天]|\d{1,2}-\d{2}|\d{4}-\d{2}-\d{2}", text)
    if m:
        r = q_day(ctx, m.group(0))
        if r.get("error"):
            return r["error"]
        head = "%s %s" % (r["weekday"], r["date"][5:])
        if r["closed"]:
            return "%s 是新加坡公众假期（%s），门店设置为闭店，所以当天不排班，谁都不上班；当天 %d 张预约都成了缺口，要和顾客改约或顺延到下周。" % (head, r["holiday"], len(r["gaps"]))
        work = "；".join("%s %s%s %d 张" % (x["staff"], x["shift"], "（%s）" % x["leave"] if x["leave"] else "", len(x["appointments"])) for x in r["staff"] if x["shift"] not in ("休息",))
        s = "%s%s：上班的有 %s。" % (head, "（公众假期：%s，照常营业）" % r["holiday"] if r["holiday"] else "", work or "没有人")
        s += ("缺口 %d 个：%s。" % (len(r["gaps"]), "；".join("%s %s %s（%s）" % (g["id"], g["originalTime"], g["project"], g["reason"]) for g in r["gaps"]))) if r["gaps"] else "没有缺口。"
        return s
    ctx.step("say", "这是个问题", "没接大模型时，只能回答某张预约（A0044）、某个员工（E03）、某一天（周一）的问题。")
    return "没接大模型时，我只能回答关于某张预约、某个员工、某一天的问题，比如“A0044 为什么排不上？”“E03 这周多少小时？”“为什么周一没有排班？”。其他问题要接上大模型。"


URGENT_RE = r"加急|插单|插进去|插一单|急单|加一单|插个|塞进去|尽快安排"
REJECT_RE = r"驳回|打回|退回给客服|不同意客服|客服.{0,6}(记|排)错"


def t_reject(ctx, text):
    """店长驳回客服记下的处理：说清是哪一单、为什么；交给店长确认后执行（驳回后这单回到缺口，再出建议，客服再联系顾客）"""
    st = A.read_state(ctx.ds)
    recs = A.desk_records(st)
    ids = [i for i in re.findall(r"A\d{4}", text.upper())]
    if not ids:
        if not recs:
            return "这一周没有客服记下、还能驳回的顾客回复。"
        t_ask_manager(ctx, "要驳回哪一单？客服记下的有：%s" % "；".join("%s %s" % (r["id"], r["result"]) for r in recs[:6]),
                      ["驳回 %s" % r["id"] for r in recs[:4]])
        return ""
    advice = ""
    m = re.search(r"建议(.+)$", text)
    if m:
        advice = m.group(1).strip(" ，,。；;:：")
        text = text[:m.start()]
    reason = re.sub(r"A\d{4}|驳回|打回|退回给客服|不同意客服|请|帮我|一下|这单|这一单|的处理|[，,。；;:：\s]+", " ", text, flags=re.I).strip()
    reason = re.sub(r"^(因为|理由是?|原因是?)\s*", "", reason).strip()
    if not reason:
        t_ask_manager(ctx, "为什么驳回 %s？写一句理由，客服再联系顾客时要用（比如：那个时间要留给老顾客、那天 E01 要去培训）" % "、".join(ids), [])
        return ""
    added = []
    for i in ids:
        r = next((x for x in recs if x["id"] == i), None)
        if not r:
            ctx.step("guard", "%s 不能驳回" % i, "没有客服记下、还能驳回的顾客回复（可能还在等客服问顾客，或者已经驳回过）", ok=False)
            continue
        ctx.data["proposals"].append({"id": uuid.uuid4().hex[:8], "run": ctx.run["id"], "status": "open", "time": _now(), "kind": "reject",
                                      "appointment": i, "reason": reason[:120], "advice": advice[:120], "text": r["text"], "result": r["result"],
                                      "why": "驳回后这单退回给客服重新处理，时间安排不变；客服看得到你的理由%s，和顾客重新商量时间后再记" % ("和建议" if advice else "")})
        added.append(i)
    if not added:
        return "%s 没有客服记下、还能驳回的顾客回复（可能还在等客服问顾客，或者已经驳回过）。" % "、".join(ids)
    ctx.step("propose", "提交给店长确认：驳回", "、".join(added) + "：" + reason)
    save(ctx.ds, ctx.data)
    return "要驳回 %s（理由：%s%s）。请你在“待你确认”里点采纳；驳回后退回给客服重新处理，时间安排不变。" % ("、".join(added), reason, "；建议：" + advice if advice else "")


def t_urgent(ctx, text):
    """加急插单：店长说“有一单要加急，复测，给我找这周有空的时间插进去”。缺项目就问；找最早能插的时间（不动别人的预约），交给店长确认"""
    P = _engine()
    S = P.load_store(ctx.ds)
    proj = next((k for k in S["proj"] if k in text), None)
    if not proj:
        t_ask_manager(ctx, "加急的是什么项目？（听力评估、复测、验配、维修，时长不一样，能插的位置也不一样）", ["%s 加急 %s" % (text, k) for k in S["proj"]][:4])
        return ""
    cid = (re.findall(r"C\d{3}", text.upper()) or [""])[0]
    code, out, err = A._run_json(["paiban.py", "urgent", ctx.ds, proj] + ([cid] if cid else []) + ["--json"])
    try:
        r = json.loads(out)
    except Exception:
        return "没找到能插的时间：%s" % (out or err)[:200]
    ctx.step("tool", "找这周最早能插的时间", "%s：%s" % (proj, "；".join(A._slot_cn(x["when"]) for x in r["slots"]) or "没有"))
    if not r["slots"]:
        t_ask_manager(ctx, "这一周已经插不进%s了（不动别人的预约、不让员工加班的前提下）。要不要请客服问顾客能不能约到下周，或者你决定请员工加班？" % proj, [])
        return ""
    ctx.data["proposals"].append({"id": uuid.uuid4().hex[:8], "run": ctx.run["id"], "status": "open", "time": _now(), "kind": "urgent",
                                  "proj": proj, "customer": cid or "加急顾客", "options": r["slots"], "choice": "0",
                                  "why": "这一周最早能插进去的时间，不动别人的预约；采纳后写进草稿，客服再告诉顾客时间"})
    ctx.step("propose", "提交给店长确认：加急插单", "%s 最早 %s" % (proj, A._slot_cn(r["slots"][0]["when"])))
    save(ctx.ds, ctx.data)
    return "找到了：%s 最早可以插在 %s（%s / %s 接待），不动别人的预约。请你确认。" % (proj, A._slot_cn(r["slots"][0]["when"]), r["slots"][0]["p"], r["slots"][0]["w"])


def run_fixed_message(ctx, text):
    # 没接大模型时只能处理变动指令；纯提问（没有请假、迟到等变动词）就直说回答不了，不去瞎解析
    if is_question(text):
        return answer_fixed(ctx, text)
    # 没接大模型时，“去读一下收件箱/测试数据”这类话按“开工”流程走
    if re.search(r"读|收件箱|预约表|导入|测试数据|重新排|再看一遍", text) and not re.search(r"请假|迟到|超时|新增|加约|不可用", text):
        return run_fixed_start(ctx)
    t_load_skill(ctx, "临时变动")
    # 这一周还没排过：没有班表可改，直说，不要回“没理解”
    if not (A.DATA / ctx.ds).exists():
        return "这一周还没排班，没有班表可以改。先点右上角“开始排这一周”，排好后再告诉我变动。"
    code, out, err = A._run_json(["nl_assistant.py", "--store", ctx.ds, "--say", text, "--json", "--offline"])
    try:
        it = json.loads(out)
    except Exception:
        return "这句话我没理解，换个说法试试，比如“E01 周四全天请假”。"
    # 员工不在本店：先说清楚，不去追问上午下午
    if it.get("staff") and "不在" in (it.get("clarify") or ""):
        ids = sorted(A._staff_roles(ctx.ds))
        t_ask_manager(ctx, "本店没有员工 %s，请核对工号后重新说一遍%s。" % (it["staff"], ("（本店有：" + "、".join(ids) + "）") if ids else ""), [])
        return ""
    ctx.step("tool", "理解这句话（本地规则）", json.dumps({k: v for k, v in it.items() if v and k in ("action", "staff", "date", "part", "appointment", "minutes", "room", "time", "project")}, ensure_ascii=False))
    if it.get("missing"):
        judge, quick = A._judge_missing(ctx.ds, it)
        t_ask_manager(ctx, judge or it.get("clarify") or "信息不全，请补充一下。", [q["say"] for q in quick])
        return ""
    r = t_plan_change(ctx, type=it.get("action"), staff=it.get("staff"), date=it.get("date"), part=it.get("part"),
                      appointment=it.get("appointment"), minutes=it.get("minutes"), room=it.get("room"), time=it.get("time"), project=it.get("project"))
    if r.get("error") or r.get("missing"):
        err = r.get("error") or "信息不全"
        if "发布 V1" in err:
            return "这一周的班表还没发布。临时变动要在发布之后录入：先把这一周的缺口处理完、点“发布”，再告诉我变动。"
        return err
    rec = next((p for p in r["plans"] if p["rec"]), None)
    if not rec:
        t_ask_manager(ctx, "所有方案都会违反硬规则，需要你人工处理。" + r.get("verify", ""), [])
        return ""
    t_propose(ctx, [{"action": "apply_plan", "plan": rec["key"], "why": r.get("verify", "")}])
    return "算好了，推荐方案 %s（%s），请你确认。" % (rec["key"], (rec.get("money") or "").split("（")[0] or "约 S$%g" % rec["cost"])


# ---------------------------------------------------------------- 对外：启动一轮
def needs_auto(store, week) -> tuple[bool, str]:
    ds = A.dataset_for(store, week)
    d = load(ds)
    if ds in _RUNNING:
        return False, "正在运行"
    if A.inbox_block(store, week):
        return False, "预约表有问题，等人改好表"
    mine = [f for f in A.inbox_files(store) if f.get("week") == week and f["ok"]]
    if mine and not mine[-1].get("imported"):
        return True, "收件箱里有这一周的新表"
    if not d["runs"]:
        return True, "这一周第一次打开"
    return False, "没有新情况"


def start(store, week, trigger="auto", text="") -> dict:
    if A.harness_mode():
        # V12 默认：网页不调用千问/任何外部模型，对话只在 Harness 窗口
        return {"started": False, "reason": "Harness 模式：对话在 Harness 窗口；网页不调用外部模型。"}
    ds = A.dataset_for(store, week)
    with _LOCK:
        if ds in _RUNNING:
            return {"started": False, "reason": "智能体正在处理这一周"}
        if trigger == "auto":
            need, why = needs_auto(store, week)
            if not need:
                return {"started": False, "reason": why}
        rid = uuid.uuid4().hex[:8]
        _RUNNING[ds] = rid
    th = threading.Thread(target=_run_thread, args=(store, week, ds, rid, trigger, text), daemon=True)
    th.start()
    return {"started": True, "run": rid}


def _run_thread(store, week, ds, rid, trigger, text):
    data = load(ds)
    cfg = None
    try:
        cfg = llm_cfg()
    except Exception:
        cfg = None
    run = {"id": rid, "trigger": trigger, "text": text, "start": _now(), "end": None, "steps": [],
           "mode": "大模型" if cfg else "固定流程", "provider": (cfg or {}).get("provider", ""), "final": ""}
    data["runs"].append(run)
    data["question"] = None
    if trigger == "message" and text:
        data["chat"].append({"role": "user", "text": text, "time": _now(), "topic": _cur_topic(data, text)["id"]})
    ctx = Ctx(store, week, ds, run, data)
    save(ds, data)
    final = ""
    try:
        if trigger == "message" and re.search(URGENT_RE, text):
            final = t_urgent(ctx, text)          # 加急插单：不论接没接大模型，都走这条固定流程，结果可复现
        elif trigger == "message" and re.search(REJECT_RE, text):
            final = t_reject(ctx, text)          # 驳回客服记下的处理：也走固定流程
        elif cfg:
            goal = text if trigger == "message" else (
                "开工：检查 %s %s 这一周。读收件箱里的预约表，需要的话导入并排班，检查规则，"
                "把缺口的处理建议或可以发布的情况用 propose 交给我确认。" % (store, A._week_range(week)))
            try:
                final = run_llm(ctx, cfg, goal)
                sb = status_block(ds, (text or "") + " " + (final or ""))
                if final and sb:
                    final = final.rstrip() + "\n\n" + sb
                final = claim_guard(ds, final)
            except Exception as e:
                # 12-12：以前只接 RuntimeError，接口超时 / 返回网页 / choices 为空会直接落到最外层
                # “出错了”，这一周什么都没排。现在不论大模型怎么坏，都退回固定流程，照样能干活。
                ctx.step("say", "大模型这次没用上", "%s，改按固定流程继续。" % _llm_why(e), ok=False)
                run["mode"] = "固定流程（大模型失败）"
                final = run_fixed_message(ctx, text) if trigger == "message" else run_fixed_start(ctx)
        else:
            final = run_fixed_message(ctx, text) if trigger == "message" else run_fixed_start(ctx)
        if not final and trigger == "message" and is_question(text) and not re.search(URGENT_RE + "|" + REJECT_RE, text):
            final = next((st["detail"] for st in reversed(run["steps"]) if st.get("kind") == "think" and st.get("detail")), "")
        if not final:
            q = data.get("question")
            opens = [p for p in data["proposals"] if p["status"] == "open"]
            final = q["text"] if q else ("有 %d 件事等你确认。" % len(opens) if opens else "这一轮做完了。")
        ctx.step("say", "结论", final)
    except Exception as e:
        ctx.step("say", "出错了", "%s" % e, ok=False)
        traceback.print_exc()
        final = "出错了：%s" % e
    finally:
        run["final"] = final
        run["end"] = _now()
        final = run["final"] = no_cmd(final)
        data["chat"].append({"role": "agent", "text": final, "time": _now(), "topic": _cur_topic(data)["id"]})
        save(ds, data)
        with _LOCK:
            _RUNNING.pop(ds, None)


# ---------------------------------------------------------------- 店长确认 / 否决
def _event_plans(data, p):
    """这件临时变动的全部方案（程序算的）：优先用算方案时存下的完整结果，没有就从建议里的选项拆"""
    ev = data.get("lastEvent") or {}
    if ev.get("label") == p.get("label") and ev.get("plans"):
        return ev, ev["plans"]
    out = []
    for o in p.get("options") or []:
        m = re.match(r"(?:估算约 S\$|成本\s*)([\d.]+)：(.*)", o.get("text", ""))
        out.append({"key": o["key"], "cost": float(m.group(1)) if m else 0, "content": m.group(2) if m else o.get("text", ""),
                    "consent": False, "bad": o.get("bad", ""), "rec": False})
    return ev, out


def _offer_plan(data, p, tried, why):
    """把还没被否掉的方案里成本最低的那个放进“待你确认”；都被否掉了，放一件“这件事还没处理”"""
    ev, plans = _event_plans(data, p)
    left = sorted([x for x in plans if x["key"] not in tried and not x.get("bad")], key=lambda x: x["cost"])
    base = {"label": p.get("label", ""), "verify": p.get("verify", ""), "stab": p.get("stab", ""),
            "options": p.get("options") or [{"key": x["key"], "text": "%s：%s" % ((x.get("money") or "").split("（")[0] or "约 S$%g" % x["cost"], x["content"][:60]), "bad": x.get("bad", "")} for x in plans]}
    if left:
        x = left[0]
        best = min((y["cost"] for y in plans if not y.get("bad")), default=x["cost"])
        data["proposals"].append(dict(base, id=uuid.uuid4().hex[:8], run="", status="open", time=_now(), by="程序（换下一个方案）", kind="apply",
                                      plan=x["key"], content=x["content"], cost=x["cost"], money=x.get("money", ""), items=x.get("items", []), weight=x.get("weight"), consent=x.get("consent", False), bad=x.get("bad", ""), tried=list(tried),
                                      why=(why + "这是剩下的方案里成本最低的：方案 %s，约 S$%g%s。还有 %d 个方案可以看。" % (
                                          x["key"], x["cost"], "（比最省的方案多 S$%.1f）" % (x["cost"] - best) if x["cost"] > best else "", len(left) - 1))))
        return "%s已把方案 %s（约 S$%g）放进“待你确认”。" % (why, x["key"], x["cost"])
    data["proposals"].append(dict(base, id=uuid.uuid4().hex[:8], run="", status="open", time=_now(), by="程序", kind="event_open", tried=list(tried),
                                  why="%s 的 %d 个方案你都没采纳，这件事还没记进班表（请假的人那天还排着班）。可以：重新看一遍方案；"
                                      "或者直接跟右边智能体说你想怎么安排（比如“让 E03 顶上”“只请上午”）；如果这件事取消了，点“这件事取消了”。" % (p.get("label", ""), len(plans))))
    return "%s 的方案你都没采纳。这件事还没处理，已放进“待你确认”：可以重新看方案、跟智能体说你的安排，或者标记为取消。" % p.get("label", "")


def _next_plan(data, p):
    tried = list(dict.fromkeys((p.get("tried") or []) + [p.get("plan", "")]))
    return _offer_plan(data, p, tried, "你没采纳方案 %s（成本 %s）。" % (p.get("plan", ""), p.get("cost", "")))


def decide(store, week, pid, decision, choice=None, checks=False, reason="") -> dict:
    ds = A.dataset_for(store, week)
    if ds in _RUNNING:
        raise ValueError("智能体还在处理，稍等几秒")
    data = load(ds)
    p = next((x for x in data["proposals"] if x["id"] == pid), None)
    if not p or p["status"] != "open":
        raise ValueError("这条建议已经处理过或过期了")
    msg, ok = "", True
    if p["kind"] == "review":
        # 客服记下的处理：店长同意 → 记为已确认（都确认了才能发布）；驳回 → 这单回到缺口，程序重新出处理建议
        if decision == "reject":
            reason = (reason or "").strip()
            if not reason:
                raise ValueError("请写一句驳回的理由，重新处理这单时要用")
            r = A.action_reject({"store": ds, "id": p["appointment"], "reason": reason}, "manager")
            ok = bool(r.get("ok"))
            p["status"], msg = ("rejected" if ok else "failed"), (r.get("message") or r.get("output") or "")[:200]
        else:
            r = A.action_desk_ack({"store": ds, "ids": [p["appointment"]]}, "manager")
            p["status"], msg = "done", "同意客服记下的处理：%s" % p.get("result", "")
        p["result"], p["decidedAt"] = msg, _now()
        left = len([x for x in data["proposals"] if x["status"] == "open" and x["kind"] == "review"])
        note = msg if decision == "reject" else "已同意 %s 客服记下的处理。%s" % (p["appointment"], ("还有 %d 单客服记下的处理等你确认。" % left) if left else "")
        data["runs"].append({"id": uuid.uuid4().hex[:8], "trigger": "decide", "text": "", "start": _now(), "end": _now(), "mode": "店长确认",
                             "provider": "", "steps": [], "final": note})     # 右栏显示的是最近一次的结论：别留着过时的话
        save(ds, data)
        if ok:
            followup(store, week)
        return {"ok": ok, "message": msg}
    if p["kind"] in ("apply", "event_open"):
        # 临时变动是已经发生的事（比如有人请假）：店长不采纳一个方案，不能当作没发生——给下一个方案，都不要再问店长怎么办
        if p["kind"] == "apply" and decision == "reject":
            msg = _next_plan(data, p)
        elif p["kind"] == "event_open" and decision == "accept":
            msg = _offer_plan(data, p, tried=[], why="重新从成本最低的方案看起。")
        elif p["kind"] == "event_open":
            A._run(["paiban.py", "apply", ds, "none"])
            msg = "已记下：%s 这件事不调班（店长说这件事取消了 / 线下处理），班表不改。" % p.get("label", "")
        if msg:
            p["status"], p["result"], p["decidedAt"] = ("rejected" if decision == "reject" else "done"), msg, _now()
            data["runs"].append({"id": uuid.uuid4().hex[:8], "trigger": "decide", "text": "", "start": _now(), "end": _now(), "mode": "店长确认",
                                 "provider": "", "steps": [], "final": msg})
            save(ds, data)
            if p["kind"] == "event_open" and decision == "reject":
                followup(store, week)
            return {"ok": True, "message": msg}
    if decision == "reject":
        p["status"], msg = "rejected", msg or "店长没有采纳"
    elif p["kind"] == "resolve":
        ch = choice or p["choice"]
        if ch not in [o["key"] for o in p["options"]]:
            raise ValueError("没有这个选项")
        # 店长看到的是提建议那一刻的时段；之后别的顾客回复了，可选时段可能变了。先核对，变了就更新建议，不悄悄执行别的时段
        try:
            now = {g["id"]: g for g in parse_gaps(A._run(["paiban.py", "gaps", ds])[1])}.get(p["appointment"])
        except Exception:
            now = None
        if now:
            old_t = next((o["text"] for o in p["options"] if o["key"] == ch), "")
            new_o = next((o for o in now["options"] if o["key"] == ch), None)
            if new_o and new_o["text"] != old_t:
                p["options"] = [dict(o, declined=_declined_opt(data, p["appointment"], o["text"])) for o in now["options"]]
                if ch == p["choice"]:
                    p["text"] = new_o["text"]
                p["why"] = ("刚才有顾客回复，可选时段变了，建议已按最新情况更新。" + (p.get("why") or ""))[:300]
                save(ds, data)
                return {"ok": False, "message": "可选时段刚刚变了：%s 的 %s 现在是“%s”（原来是“%s”）。建议已更新，请再看一眼后确认。"
                        % (p["appointment"], ch, new_o["text"], old_t), "followup": "", "refreshed": True}
        code, out = A._run(["paiban.py", "resolve", ds, p["appointment"], ch])
        ok = code == 0
        msg = out.splitlines()[0] if out else ""
        p["status"], p["done"] = ("done" if ok else "failed"), ch
    elif p["kind"] == "reject":
        r = A.action_reject({"store": ds, "id": p["appointment"], "reason": p["reason"], "advice": p.get("advice", "")}, "manager")
        ok = r.get("ok")
        msg = r.get("message") or (r.get("output") or "")[:200]
        p["status"], p["done"] = ("done" if ok else "failed"), "驳回"
    elif p["kind"] == "urgent":
        k = int(choice or p.get("choice") or 0)
        x = p["options"][min(k, len(p["options"]) - 1)]
        code, out = A._run(["paiban.py", "urgent", ds, p["proj"]] + ([p["customer"]] if p["customer"].startswith("C") else []) + ["--apply", x["d"], x["when"].split("|")[1].split("–")[0]])
        ok = code == 0
        msg = (out.splitlines()[0] if out else "")
        p["status"], p["done"] = ("done" if ok else "failed"), "加急"
    elif p["kind"] == "apply":
        ch = (choice or p["plan"]).upper()
        code, out = A._run(["paiban.py", "apply", ds, ch])
        ok = code == 0
        msg = out.splitlines()[0] if out else ""
        p["status"], p["done"] = ("done" if ok else "failed"), ch
    elif p["kind"] == "publish":
        if not checks:
            raise ValueError("发布前请先勾选两项核对")
        r = A.action_publish({"store": ds, "confirm": True}, "manager")
        ok = r.get("ok")
        msg = (r.get("output") or "").splitlines()[0] if r.get("output") else ""
        p["status"] = "done" if ok else "failed"
        if ok:
            data["publishedAt"] = _now()      # 摘要的保存期从这里起算
    elif p["kind"] == "reimport":
        f, raw = _inbox_bytes(Ctx(store, week, ds, {"steps": []}, data), p["file"])
        res = A._importer().parse_file(raw, f.name, A._projects(store))
        r = A.import_week(store, res, f.name, raw, "智能体从收件箱读取（店长确认覆盖）")
        ok = r.get("ok")
        msg = r.get("error") or "已重新导入并排出 V1 草稿"
        p["status"] = "done" if ok else "failed"
    p["result"], p["decidedAt"] = msg, _now()
    try:   # 这次决定写进了哪个版本（草稿或刚发布的版本），本体表里用它把决策和版本连起来
        st = A.read_state(ds)
        p["ver"] = "%s-V%d" % (ds, st["ver"])
    except Exception:
        pass
    # 处理过的缺口建议如果已经不是缺口，就标为过期
    save(ds, data)
    follow = followup(store, week) if ok else ""
    return {"ok": ok, "message": msg, "followup": follow}


def followup(store, week, trigger="followup") -> str:
    """店长每确认一件事，智能体就看一眼现状，没有待确认的了就提交下一步。"""
    ds = A.dataset_for(store, week)
    data = load(ds)
    if not A._state_path(ds).exists():
        return ""
    gaps_now = set()
    try:
        gaps_now = {a["id"] for a in A.read_state(ds)["cur"]["a"] if a["res"] in ("缺口", "候补")}
    except Exception:
        pass
    for p in data["proposals"]:
        if p["status"] == "open" and p["kind"] == "resolve" and p["appointment"] not in gaps_now:
            p["status"] = "stale"
    save(ds, data)
    covered = {p["appointment"] for p in data["proposals"] if p["status"] == "open" and p["kind"] == "resolve"}
    real = set()
    try:
        real = {a["id"] for a in A.read_state(ds)["cur"]["a"] if a["res"] == "缺口"}
    except Exception:
        pass
    if any(p["status"] == "open" for p in data["proposals"]) and not (real - covered):
        return ""
    if A.harness_mode():
        # Harness 模式：下一步由 Harness 窗口里的智能体提，网页只在人点完之后保存结果
        return ""
    run = {"id": uuid.uuid4().hex[:8], "trigger": trigger, "text": "", "start": _now(), "end": None, "steps": [], "mode": "固定流程", "provider": "", "final": ""}
    data["runs"].append(run)
    ctx = Ctx(store, week, ds, run, data)
    final = propose_next(ctx)
    ctx.step("say", "结论", final)
    run["final"], run["end"] = final, _now()
    save(ds, data)
    return final


def note_event(ds, text, close=False, summary=""):
    """在按钮上做完的事（店长确认客服记录、发布）：往这一周的记录里补一句结论，免得旧的“等你确认”一直挂着；
    close=True（发布）时顺手把当前这件事结束，折成一行摘要，之后大模型不再看到旧对话。"""
    if not text:
        return
    data = load(ds)
    run = {"id": uuid.uuid4().hex[:8], "trigger": "event", "text": "", "start": _now(), "end": _now(), "steps": [],
           "mode": "固定流程", "provider": "", "final": text}
    run["steps"].append({"t": _now()[11:], "kind": "say", "title": "结论", "detail": text, "ok": True})
    data["runs"].append(run)
    for p in data["proposals"]:
        if close and p.get("status") == "open" and p.get("kind") in ("publish", "resolve"):
            p["status"] = "stale"          # 已经发布了：没点的“可以发布”之类卡片不再挂着
    t = _cur_topic(data)
    data["chat"].append({"role": "agent", "text": text, "time": _now(), "topic": t["id"]})
    if close:
        data["topics"].append({"id": t["id"], "title": t.get("title") or "排这一周", "start": t.get("start"), "end": _now(),
                               "summary": _clip(summary or re.split(r"[。\n]", text)[0], 40)})
        data["topics"] = data["topics"][-12:]
        data["topic"] = None
    save(ds, data)


def _auto_gaps(store, week, ds):
    """有缺口还没有对应的建议：不用店长开口，程序直接把处理建议放进“待你确认”"""
    if ds in _RUNNING or A.harness_mode() or not A._state_path(ds).exists():
        return
    try:
        real = {a["id"] for a in A.read_state(ds)["cur"]["a"] if a["res"] == "缺口" and not a.get("handled")}
    except Exception:
        return
    covered = {p.get("appointment") for p in load(ds)["proposals"] if p["status"] == "open" and p["kind"] == "resolve"}
    if real - covered:
        followup(store, week, trigger="auto")


def _auto_reviews(ds):
    """客服记下的处理，店长还没确认的：每单一条放进“待你确认”（同意 / 驳回）"""
    if ds in _RUNNING or not A._state_path(ds).exists():
        return
    recs = {r["id"]: r for r in A.unacked_records(ds)}
    data = load(ds)
    changed = False
    tell = [r for r in A.read_state(ds).get("rebook", []) if r.get("kind") == "inform"]
    for p in data["proposals"]:
        if p["status"] == "open" and p["kind"] == "review" and p["appointment"] not in recs:
            p["status"], changed = "stale", True          # 已经在别处确认 / 驳回了
    if recs or tell:
        for p in data["proposals"]:
            if p["status"] == "open" and p["kind"] == "publish":
                p["status"], changed = "stale", True      # 客服记下的处理还没确认完：先别提“可以发布”
    have = {p["appointment"] for p in data["proposals"] if p["status"] == "open" and p["kind"] == "review"}
    for i, r in recs.items():
        if i in have:
            continue
        data["proposals"].append({"id": uuid.uuid4().hex[:8], "run": "", "status": "open", "time": _now(), "kind": "review", "by": "程序",
                                  "appointment": i, "customer": r.get("customer", ""), "proj": r.get("proj", ""), "result": r.get("result", ""),
                                  "said": r.get("text", ""), "at": r.get("at", ""),
                                  "why": "客服联系过顾客、记下了顾客的回复，系统已按记录排了。你同意就确认；不同意就驳回：这单回到没处理完的状态，退回给客服重新联系顾客，客服记下后再回到这里给你确认。全部同意后才能发布。"})
        changed = True
    if changed:
        save(ds, data)


def state(store, week) -> dict:
    ds = A.dataset_for(store, week)
    block = A._safe(lambda: A.inbox_block(store, week), [])
    if not block:      # 预约表有问题时不自动出建议，等人改好表
        A._safe(lambda: _auto_gaps(store, week, ds), None)
        A._safe(lambda: _auto_reviews(ds), None)
    data = load(ds)
    run = data["runs"][-1] if data["runs"] else None
    # 顺序：先处理缺口 / 变动，再核对客服记下的处理，最后发布
    props = sorted([p for p in data["proposals"] if p["status"] == "open"], key=lambda p: {"review": 1, "publish": 2}.get(p["kind"], 0))
    done = [p for p in data["proposals"] if p["status"] not in ("open", "stale")][-8:]     # 被新建议替换掉的不算“处理”，不显示
    try:
        cfg = llm_cfg()
    except Exception:
        cfg = None
    k = None
    try:
        ov = A.overview(ds)
        k = {"status": ov["status"], **ov["kpi"], "published": ov["published"], "dirty": ov["dirty"], "ver": ov["ver"]}
    except Exception:
        pass
    inbox = [f for f in A.inbox_files(store) if f.get("week") == week]
    return {"store": store, "week": week, "label": A._week_range(week), "dataset": ds, "running": ds in _RUNNING,
            "run": run, "recentRuns": [{"id": r["id"], "trigger": r["trigger"], "start": r["start"], "mode": r["mode"], "final": r["final"]} for r in data["runs"][-6:]],
            "proposals": props, "decided": done, "question": data.get("question"),
            "chat": topic_msgs(data)[-20:], "topic": data.get("topic"), "topics": data["topics"][-8:],
            "llm": {"on": bool(cfg), "provider": (cfg or {}).get("provider", ""), "model": (cfg or {}).get("model", "")},
            "harness": A.harness_mode(),
            "kpi": k, "inbox": inbox, "block": block, "skills": skill_index(),
            "durfill": ({"rows": [], "acked": None} if block else A._safe(lambda: A.durfill_info(ds), {"rows": [], "acked": None})),
            "deskDone": A._safe(lambda: A.desk_records(A.read_state(ds), ds), []),
            "churn": _churn()}


# ---------------------------------------------------------------- 店长：全部按建议采纳
def decide_all(store, week, choices=None) -> dict:
    """把“待你确认”里的缺口建议一条条采纳，直到一条都不剩。
    采纳一条后，别的缺口的可选时段可能跟着变（时段被占了）：这时按最新情况更新建议、再采纳，不中途停下。"""
    ds = A.dataset_for(store, week)
    choices = choices or {}
    done, failed, msgs, tries = [], [], [], {}
    for _ in range(300):
        data = load(ds)
        opens = [p for p in data["proposals"] if p["status"] == "open" and p["kind"] == "resolve"
                 and tries.get(p["appointment"], 0) < 3]
        if not opens:
            break
        p = opens[0]
        tries[p["appointment"]] = tries.get(p["appointment"], 0) + 1
        try:
            ch = choices.get(p["id"]) or choices.get(p["appointment"])     # 店长在缺口总表里改过的做法（按预约编号记）
            if ch and ch not in [o.get("key") for o in (p.get("options") or [])] + [p.get("choice")]:
                ch = None                                                       # 建议刷新后这个做法没了：按新推荐
            r = decide(store, week, p["id"], "accept", ch)
            for _k in range(3):
                if not r.get("refreshed"):
                    break
                p = next((x for x in load(ds)["proposals"] if x["status"] == "open" and x["appointment"] == p["appointment"]), p)
                ch = ch if ch in [o.get("key") for o in (p.get("options") or [])] else None
                r = decide(store, week, p["id"], "accept", ch)
        except ValueError as e:
            msgs.append("%s：%s" % (p["appointment"], e))
            followup(store, week)
            continue
        if r.get("ok"):
            done.append(p["appointment"])
        else:
            msgs.append("%s：%s" % (p["appointment"], r.get("message") or "没成功"))
            followup(store, week)      # 这一单按最新情况重新出建议，下一轮再采纳
    left = [p["appointment"] for p in load(ds)["proposals"] if p["status"] == "open" and p["kind"] == "resolve"]
    failed = sorted(set(left))
    k = None
    try:
        k = A.overview(ds)["kpi"]
    except Exception:
        pass
    return {"ok": not failed, "accepted": len(done), "appointments": done, "failed": failed, "messages": msgs[-6:],
            "message": "已采纳 %d 条建议%s%s" % (len(done), "；还剩 %d 条没采纳成功：%s" % (len(failed), "、".join(failed)) if failed else "",
                                             "；现在缺口 %s、等客服问顾客 %s" % (k.get("gaps"), k.get("pending")) if k else "")}


# ---------------------------------------------------------------- 客服助手：听懂顾客的回复、回答客服的问题
class DeskCtx(Ctx):
    """客服助手用的上下文：只查不改，步骤记在内存里，不写进店长智能体的记录"""
    def step(self, kind, title, detail="", ok=True):
        self.run["steps"].append({"t": _now()[11:], "kind": kind, "title": title, "detail": detail, "ok": ok})


def _notice_line(r):
    opts = r.get("opts") or [r.get("to")]
    rj = r.get("rejected") or {}
    if rj:
        what0 = "【店长驳回，退回重新处理：%s%s】" % (rj.get("reason", ""), "；建议：" + rj["advice"] if rj.get("advice") else "")
    else:
        what0 = ""
    if r.get("kind") == "ask":
        what = "这周排不开，问顾客哪些时间方便（顾客说了时间 = pref，程序查过能约就直接排；顾客不约了 = no）"
    elif r.get("kind") == "inform":
        what = "只需告诉顾客已排好的时间：%s（%s；顾客说可以 = 1，不行 = no，说了别的方便时间 = pref）" % (A._slot_cn(opts[0]), r.get("why", ""))
    elif r.get("kind") == "back":
        what = "候补的原时间空出来了：%s（问顾客还来不来；来 = 1，不来 = no）" % A._slot_cn(opts[0])
    elif r.get("kind") == "next":
        what = "这周排不上，%s：%s（同意 = 1，不要 = no，说了方便的时间 = pref）" % (
            "按顾客说的“%s”约到" % r["pref"] if r.get("pref") else "下周班表已排好、核实过有空位，问顾客改到" if r.get("checked")
            else "下周班表还没排，先问顾客同不同意推到下周（排好后再告诉确切时间），尽量还是", A._slot_cn(opts[0]))
    else:
        what = "原时间 %s，给顾客的时段：%s" % (A._slot_cn(r.get("from")), "；".join("%d. %s" % (k + 1, A._slot_cn(x)) for k, x in enumerate(opts)))
    st = []
    if r.get("sent"):
        st.append("通知已发 %s" % r["sent"][11:])
    else:
        st.append("通知还没发")
    src = r.get("src") or ""
    return "%s 顾客 %s · %s · %s%s · %s · 记录写到 %s" % (r["id"], r.get("c"), r.get("proj", ""), what0, what, "；".join(st), src or "这一周")


def d_list_notices(ctx):
    pend = A.pending_replies(ctx.ds)
    ctx.step("tool", "看待问顾客的通知", "%d 条" % len(pend))
    return {"notices": [_notice_line(dict(r, sent=r.get("sent") or A.notice_status(r.get("src") or ctx.ds).get(r["id"], {}).get("sent", ""))) for r in pend]}


def d_notice_text(ctx, appointment=""):
    P = _engine()
    r = next((x for x in A.pending_replies(ctx.ds) if x["id"] == str(appointment).upper()), None)
    if not r:
        return {"error": "%s 不在待问顾客的通知里" % appointment}
    ctx.step("tool", "生成通知文字", r["id"])
    return {"appointment": r["id"], "text": P.notice_text(r)}



# ---------------------------------------------------------------- 客服智能体：技能、日历、规则、查时间、进度
def desk_skill_index() -> list[dict]:
    out = []
    d = skills_dir() / "客服"
    if d.is_dir():
        for f in sorted(d.glob("*/SKILL.md")):
            txt = f.read_text(encoding="utf-8")
            m = re.search(r"^description:\s*(.+)$", txt, re.M)
            out.append({"name": f.parent.name, "description": m.group(1).strip() if m else ""})
    return out


def d_load_skill(ctx, name=""):
    name = str(name).strip()
    f = skills_dir() / "客服" / name / "SKILL.md"
    if ".." in name or "/" in name or not f.exists():
        return {"error": "没有这个技能。可用：" + "、".join(x["name"] for x in desk_skill_index())}
    txt = f.read_text(encoding="utf-8")
    ctx.step("skill", "读技能：" + name, "")
    return {"skill": name, "content": txt}


def desk_calendar(ds) -> dict:
    """给大模型的日历：正在排哪一周、“今天”是哪天（D5：模拟数据里按那一周的周一算）、往后几周每天几号、营业时间、哪天闭店、哪几周预约表已导入"""
    P = _engine()
    week = A._dataset_week(ds) or ""
    mon = dt.date.fromisoformat(week) if week else dt.date.today()
    S = P.load_store(ds)
    hol = P._holidays()
    closed = P.store_settings(ds)["holiday"] == "闭店"
    weeks = []
    for k in range(0, 5):
        m = mon + dt.timedelta(days=7 * k)
        wds = "%s-%s" % (ds[:3], m.strftime("%Y%m%d"))
        days = []
        for j in range(6):
            d = (m + dt.timedelta(days=j)).isoformat()
            days.append("%s %s%s" % (d, P.wd_of(d), "（公众假期，闭店）" if d in hol and closed else ""))
        weeks.append({"which": ["这周", "下周", "下下周", "再下一周", "再下两周"][k], "monday": m.isoformat(), "days": days,
                      "imported": (A.DATA / wds).is_dir()})
    return {"today": "%s %s（模拟数据：今天按正在排的这一周的周一算）" % (mon.isoformat(), P.wd_of(mon.isoformat())),
            "hours": "平日 %s–%s，周六 %s–%s，周日不营业" % (P.hm(S["open"]), P.hm(S["close"]), P.hm(S["open"]), P.hm(S.get("satClose", S["close"]))),
            "weeks": weeks}


def d_calendar(ctx):
    ctx.step("tool", "看日历", "")
    return desk_calendar(ctx.ds)


def d_rules(ctx, keyword=""):
    """【只查不改】规则原文（大白话）和门店设置：回答规则问题时按原文说，注明是哪一条"""
    import ontology_tables as O
    rows = [{"code": r[0], "type": r[1], "text": r[2], "who": r[3]} for r in O.RULES]
    if keyword:
        hit = [r for r in rows if keyword in r["text"] or keyword.upper() == r["code"]]
        rows = hit or rows
    ctx.step("tool", "查规则", keyword or "全部")
    return {"rules": rows, "store": week_facts(ctx)}


def d_check_time(ctx, appointment="", said="", dates=None, **kw):
    """【只查不记】顾客想要的时间能不能约：大模型先把顾客的话翻译成具体日期和时间，程序核对"""
    P = _engine()
    i = str(appointment).upper()
    r = next((x for x in _pend(ctx.ds) if x["id"] == i), None)
    src = (r or {}).get("src") or ctx.ds
    ai = {"dates": dates or [], "from": kw.get("from"), "to": kw.get("to"), "at": kw.get("at"), "anytime": kw.get("anytime")}
    chk = P.pref_check(src, i, said or "（客服没写原话）", ai)
    ctx.step("tool", "查能不能约", "%s %s" % (i, chk.get("canon", "")))
    ctx.data.setdefault("_checks", []).append("%s：%s" % (i, chk["msg"]))     # 程序查的结果原样给客服看
    return {"understood": chk["understood"], "canBook": chk["ok"], "programSays": chk["msg"], "alternatives": chk.get("alts", []),
            "note": "只查不记；要记下，请用 record_replies"}


def desk_progress(ds) -> dict:
    """客服智能体的目标和进度：这一周要联系的顾客处理到哪了、卡在哪、下一位是谁（由程序算）"""
    pend = _pend(ds)
    try:
        st = A.read_state(ds)
    except Exception:
        st = {}
    log = desk_log(ds)
    blocked = log.get("blocked") or {}
    ids = {r["id"] for r in pend}
    done = {e["id"] for e in st.get("noticeLog", []) if e.get("replied") and not e.get("rejectedAt")} - ids
    rej = [r for r in pend if r.get("rejected")]
    inform = [r for r in pend if r.get("kind") == "inform"]
    stuck = [{"id": i, "why": w} for i, w in blocked.items() if i in ids]
    order = rej + [r for r in inform if r not in rej] + [r for r in pend if r not in rej and r not in inform]
    nxt = next((r for r in order if not r.get("sent")), None)
    todo = ["%s 店长驳回，要重新联系顾客（%s）" % (r["id"], r["rejected"].get("reason", "")) for r in rej] + \
           ["%s 要告诉顾客确切时间" % r["id"] for r in inform]
    return {"total": len(ids) + len(done), "done": len(done), "waiting": sum(1 for r in pend if r.get("sent")),
            "toContact": sum(1 for r in pend if not r.get("sent")), "stuck": stuck, "todo": todo,
            "next": {"id": nxt["id"], "customer": nxt.get("c"), "text": _engine().notice_text(nxt)} if nxt else None,
            "goal": "把这一周要联系的顾客都处理完：每一位都准确排上，或者准确记下顾客的要求"}


def d_progress(ctx):
    ctx.step("tool", "看进度", "")
    return desk_progress(ctx.ds)


FACT_RE = r"A\d{4}|C\d{3}|E\d{2}|W\d{2}|(?<![A-Z0-9])[HSWDIA]\d{1,2}[ab]?(?![0-9])|\d{4}-\d{2}-\d{2}|\d{1,2}-\d{1,2}(?!\d)|\d{1,2}:\d{2}"


def _fact_ok(tok, ev):
    if tok in ev:
        return True
    m = re.match(r"^(\d{1,2})-(\d{1,2})$", tok)
    if m:
        return ("%02d-%02d" % (int(m.group(1)), int(m.group(2)))) in ev
    m = re.match(r"^(\d{1,2}):(\d{2})$", tok)
    if m:
        return ("%02d:%s" % (int(m.group(1)), m.group(2))) in ev
    return False


def _fact_check(answer, evidence):
    """编造检查：回答里的编号、日期、时间，都要在这一轮查到的结果（或客服自己说的）里找得到；找不到的那一句去掉"""
    ev = "\n".join(evidence)
    out, dropped = [], 0
    for line in (answer or "").splitlines():
        keep = []
        for sen in re.split(r"(?<=[。；！？])", line):
            toks = re.findall(FACT_RE, sen)
            if any(not _fact_ok(t, ev) for t in toks):
                dropped += 1
                continue
            keep.append(sen)
        joined = "".join(keep)
        if not joined.strip() and line.strip():
            m = re.match(r"^\s*(\d+[.、）)]|[-·•])\s*", line)
            if m:                    # 列表里的一项整句被删：留个占位，编号不会断（不然只剩“2.”看不懂）
                joined = "%s（这一项里有系统查不到的编号或时间，已去掉）" % m.group(1)
        out.append(joined)
    t = re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()
    return t, dropped



def _pend(ds):
    """要问顾客的通知，带上“联系过没有”"""
    out = []
    for r in A.pending_replies(ds):
        src = r.get("src") or ds
        out.append(dict(r, sent=r.get("sent") or A.notice_status(src).get(r["id"], {}).get("sent", "")))
    return out


def _stage(ctx, items):
    ctx.data.setdefault("_staged", [])
    have = {(x["type"], x["id"]) for x in ctx.data["_staged"]}
    ctx.data["_staged"] += [x for x in items if (x["type"], x["id"]) not in have]


def d_record_replies(ctx, items=None):
    pend = _pend(ctx.ds)
    problems = ctx.data.setdefault("_problems", [])
    clean = A.clean_replies(items or [], pend, problems)
    got = {c["id"] for c in clean}
    bad = [str(it.get("id")) for it in items or [] if str(it.get("id") or "").upper() not in got]
    sent = {r["id"]: r.get("sent") for r in pend}
    # 顾客说的时间约不上：先不整理成待确认，让客服当场问顾客；顾客坚持（insist）才整理，照记
    staged = [dict(c, type="reply", needContact=not sent.get(c["id"])) for c in clean if not (c.get("warn") and not c.get("insist"))]
    _stage(ctx, staged)
    ctx.step("tool", "整理顾客回复", "；".join("%s %s" % (c["id"], c["label"]) for c in clean) + ("；没收下：%s" % "、".join(bad) if bad else ""))
    return {"staged": [{"id": c["id"], "label": c["label"], "needContact": c["needContact"], "check": c.get("check", "")} for c in staged],
            "problems": problems,
            "tellStaff": "顾客说的方便时间约不上或没听懂的，一定先告诉客服原因和那几天能约的时间，请客服当场问顾客" if problems else "",
            "rejected": bad and "这些编号不在待问顾客的通知里，或回复不合法（第几个超出范围、方便的时间听不懂）：%s" % "、".join(bad) or "",
            "note": "已整理好，客服点“确认”后才写入；还没标“已联系”的会先记为已联系（W8：先联系、后记回复）；顾客同意的时段记下就排进草稿"}


def d_mark_contacted(ctx, appointments=None):
    pend = {r["id"]: r for r in _pend(ctx.ds)}
    ok, bad = [], []
    for i in appointments or []:
        i = str(i).upper()
        r = pend.get(i) or next((x for x in pend.values() if x.get("c") == i), None)
        if not r:
            bad.append(i)
            continue
        if r.get("sent"):
            continue
        ok.append({"type": "contact", "id": r["id"], "src": r.get("src") or ctx.ds, "customer": r.get("c"), "label": "记为已联系顾客（通知已发 / 电话已打）"})
    _stage(ctx, ok)
    ctx.step("tool", "整理“已联系”", "、".join(x["id"] for x in ok) or "没有要标的")
    return {"staged": [x["id"] for x in ok], "rejected": "、".join(bad), "note": "客服点“确认”后才记下"}


DESK_TOOLS = {
    "list_notices": (d_list_notices, "【只查不改】现在要问顾客的改约通知：编号、顾客、项目、原时间、给顾客的第几个时段、联系过没有。", {}, []),
    "mark_contacted": (d_mark_contacted, "客服说已经联系过顾客（通知发了、电话打了），整理成“已联系”（客服确认后才记）。先联系、后记回复。",
                       {"appointments": {"type": "array", "items": {"type": "string"}, "description": "预约编号或顾客编号"}}, ["appointments"]),
    "notice_text": (d_notice_text, "【只查不改】生成某条改约通知发给顾客的文字，给客服复制。",
                    {"appointment": {"type": "string", "description": "预约编号，如 A0044"}}, ["appointment"]),
    "record_replies": (d_record_replies, "把客服说的顾客回复整理成一条条记录（不会直接写入，客服确认后才写）。",
                       {"items": {"type": "array", "items": {"type": "object", "properties": {
                           "id": {"type": "string", "description": "预约编号或顾客编号"},
                           "answer": {"type": "string", "enum": ["1", "2", "3", "no", "wait", "pref"],
                                      "description": "1/2/3 = 顾客选了第几个时段（只说同意 = 1）；no = 给的时段都不方便；wait = 都不方便但愿意候补原时间；pref = 顾客说了自己方便的时间"},
                           "said": {"type": "string", "description": "answer 为 pref 时：客服转述的顾客原话，如“周末下午两三点”"},
                           "dates": {"type": "array", "items": {"type": "string"}, "description": "answer 为 pref 时：你把顾客的话翻译成的具体日期（YYYY-MM-DD），按 calendar 算；没说哪一周就先问，不要填"},
                           "from": {"type": "string", "description": "最早几点开始，如 14:00（下午 = 13:00）"},
                           "to": {"type": "string", "description": "最晚几点前做完，如 16:00（上午 = 13:00 以前）"},
                           "at": {"type": "string", "description": "顾客说了一个确切的开始时间，如 16:00"},
                           "anytime": {"type": "boolean", "description": "顾客明确说那天几点都行"},
                           "pref": {"type": "string", "description": "没有接大模型时用的旧写法；有 dates 时可以不填"},
                           "insist": {"type": "boolean", "description": "程序说约不上、客服又说顾客坚持这个时间时才填 true"}},
                           "required": ["id", "answer"]}}}, ["items"]),
    "load_skill": (d_load_skill, "读一份客服技能说明书（做一件事之前先读对应的技能）。", {"name": {"type": "string"}}, ["name"]),
    "calendar": (d_calendar, "【只查不改】日历：正在排哪一周、“今天”是哪天、往后几周每天几号星期几、营业时间、哪天闭店、哪几周预约表已导入。翻译时间前先看。", {}, []),
    "check_time": (d_check_time, "【只查不记】查顾客想要的时间能不能约：你先把顾客的话翻译成具体日期和时间，程序核对能不能约、约不上为什么、那几天还能约什么。", {"appointment": {"type": "string"}, "said": {"type": "string", "description": "顾客原话"},
                     "dates": {"type": "array", "items": {"type": "string"}, "description": "翻译成的具体日期 YYYY-MM-DD"},
                     "from": {"type": "string"}, "to": {"type": "string"}, "at": {"type": "string"}, "anytime": {"type": "boolean"}}, ["appointment", "dates"]),
    "rules": (d_rules, "【只查不改】规则原文（大白话）和门店设置。回答规则问题必须先查，按原文说，注明规则编号。", {"keyword": {"type": "string", "description": "关键词或规则编号，可不填"}}, []),
    "progress": (d_progress, "【只查不改】这一周的目标和进度：要联系几位、处理完几位、等回复几位、卡住的是谁和原因、待办、下一位是谁。", {}, []),
    "q_week": TOOLS["q_week"], "q_day": TOOLS["q_day"], "q_staff": TOOLS["q_staff"],
    "q_appointment": TOOLS["q_appointment"], "q_settings": TOOLS["q_settings"],
}


def _desk_specs():
    return [{"type": "function", "function": {"name": n, "description": d, "parameters": {"type": "object", "properties": props, "required": req}}}
            for n, (_, d, props, req) in DESK_TOOLS.items()]


def desk_prompt(ctx, pend):
    lines = "\n".join(_notice_line(r) for r in pend) or "（现在没有要问顾客的通知）"
    cal = desk_calendar(ctx.ds)
    calt = "\n".join("%s（%s 起，预约表%s）：%s" % (w["which"], w["monday"], "已导入" if w["imported"] else "还没导入", "、".join(w["days"])) for w in cal["weeks"])
    skills = "\n".join("- %s：%s" % (x["name"], x["description"]) for x in desk_skill_index())
    prog = desk_progress(ctx.ds)
    return (
        "你是“听澜”社区听力门店 %s 的客服智能体（第 11 组课程项目，全部是模拟数据）。\n"
        "【你的目标】%s。你自己决定下一步做什么：看进度（progress）、读技能（load_skill）、查日历（calendar）、查能不能约（check_time）、查规则（rules）、查数据（q_ 开头）、整理记录（mark_contacted、record_replies）。\n"
        "【做事方法】做一件事之前先读对应的技能说明书，按里面的步骤做。顾客的偏好和想要的时间由客服告诉你；你负责听懂，把它翻译成具体日期和时间（按日历算），拿不准就问客服，不要猜。\n"
        "【护栏，必须遵守】①你只能整理、查询、提醒；任何记录都要客服点“确认”才写入。②编号、日期、时间、员工、工位、规则，都要来自这一轮工具查到的结果或客服的原话，查不到就说“系统里没有”，不许编；没有依据的句子程序会删掉。"
        "③不要说“已记录、已处理、已排好、下一位联系谁”，这些由程序显示。④客服没说是哪一位，问清楚编号。⑤你不能联系顾客、不能发消息、不能改班表。"
        "⑦客服回“是的、对、好、确认、可以、嗯”这类短话，是在回答你上一轮问的问题：照你上一轮问的去做（比如上一轮问“要不要把顾客说的时间记到 A0035”，就调用工具整理成待确认），不要再反问一遍；只有上一轮你问了两件以上的事、分不清是哪件时才再问。⑧回答先说结论，一两句话；要客服选的，列成 1. 2. ,每项一行。\n"
        "⑥“问顾客哪些时间方便”的单：列出的时间是原来约的、已经排不上的时间，门店没有给顾客任何时段、也没有占位；不要说成“等顾客确认这个时间”，要说“请问顾客哪些时间方便”。\n"
        "【可用技能】\n%s\n"
        "【日历】今天：%s；营业时间：%s\n%s\n"
        "【现在要问顾客的通知】（编号 · 顾客 · 项目 · 情况 · 进度）\n%s\n"
        "【进度】要联系 %d 位：处理完 %d、等回复 %d、待联系 %d；卡住：%s\n"
        "【这一周的已知情况】%s"
    ) % (ctx.store, prog["goal"], skills, cal["today"], cal["hours"], calt, lines, prog["total"], prog["done"], prog["waiting"], prog["toContact"],
         "；".join("%s（%s）" % (x["id"], x["why"][:40]) for x in prog["stuck"]) or "无", week_facts(ctx))


def _desk_path(ds):
    return A.ROOT / "结果" / ds / "客服助手.json"


def desk_log(ds) -> dict:
    p = _desk_path(ds)
    try:
        d = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    except Exception:
        d = {}
    d.setdefault("messages", [])
    return d


def _desk_save(ds, d):
    p = _desk_path(ds)
    p.parent.mkdir(parents=True, exist_ok=True)
    d["messages"] = d["messages"][-60:]
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


def desk_state(ds) -> dict:
    try:
        cfg = llm_cfg()
    except Exception:
        cfg = None
    pend = _pend(ds)
    log = desk_log(ds)
    fid = (log.get("focus") or {}).get("id")
    fr = next((r for r in pend if r["id"] == fid), None)
    focus = {"id": fr["id"], "customer": fr.get("c", ""), "proj": fr.get("proj", ""), "line": _notice_line(fr), "sent": bool(fr.get("sent"))} if fr else None
    return {"messages": log["messages"], "focus": focus, "mode": ("大模型（%s）" % cfg.get("provider", "")) if cfg else "本地规则",
            "harness": A.harness_mode(),
            "todo": {"contact": [r["id"] for r in pend if not r.get("sent")], "reply": [r["id"] for r in pend if r.get("sent")]},
            "progress": desk_progress(ds)}


CONTACT_RE = r"已联系|联系上|联系过|联系了|打过电话|打了电话|电话打了|发了通知|通知发了|已发通知|已经发了|发过了"


# 大模型只负责听懂；“记没记下、排到哪里、下一位联系谁、要先问清楚什么”一律由程序写（护栏）
CLAIM_RE = r"已(经)?(为您|帮您|替您)?(记录|记下|记好|处理|完成|确认|排|安排|同步|写入|接收|收到|更新|登记)|排入|排进|写进|写入|无需重复|自动排程|自动匹配|自动同步|待联系|下一位|接下来.*(联系|处理)"
REPLY_RE = r"同意|选|不方便|方便|候补|有时间|有空|都行|可以|不行|不要|取消|不来|OK|ok|好的"


def _guard_ids(text, staged, pend, history):
    """没说是哪一位：等回复的顾客不止一位时不猜，退回去问。上一句只提到一位顾客的，算接着说那一位"""
    said = set(re.findall(r"A\d{4}", text.upper()))
    c2a = {r.get("c"): r["id"] for r in pend}
    said |= {c2a[c] for c in re.findall(r"C\d{3}", text.upper()) if c in c2a}
    prev = [h for h in (history or []) if h.get("role") == "user"]
    last = set(re.findall(r"A\d{4}", (prev[-1]["text"] if prev else "").upper()))
    keep, drop = [], []
    for x in staged:
        if x["id"] in said or (not said and len(last) == 1 and x["id"] in last) or (not said and len(pend) == 1):
            keep.append(x)
        else:
            drop.append(x)
    return keep, drop


def _rule_text(body):
    """回答里提到的规则编号：程序把规则原文附在后面，不靠大模型转述"""
    try:
        import ontology_tables as O
    except Exception:
        return ""
    codes = {r[0]: r[2] for r in O.RULES}
    hit = [c for c in dict.fromkeys(re.findall(r"(?<![A-Z0-9])[HSWDIA]\d{1,2}[ab]?(?![0-9])", body or "")) if c in codes]
    return ("【规则原文】\n" + "\n".join("%s：%s" % (c, codes[c]) for c in hit)) if hit else ""


def _program_says(staged, problems, pend, drop, checks=None, text=""):
    """程序写的部分：放在回复最上面和最下面，大模型改不了"""
    head = []
    if checks:
        head.append("程序查过（只查，没有记）：\n" + "\n".join("· " + x for x in checks))
    if drop:
        waiting = [r for r in pend if r.get("sent")] or pend
        head.append("你没说是哪一位，我没有记。现在在等回复的有：%s。请带上编号再说一次，比如“%s 顾客同意”。" % (
                    "、".join("%s（顾客 %s）" % (r["id"], r.get("c")) for r in waiting[:8]), waiting[0]["id"] if waiting else "A0001"))
    if problems:
        head.append("要先问清楚：\n" + "\n".join("· " + x for x in problems))
    if not staged and text:
        gone = [i for i in dict.fromkeys(re.findall(r"A\d{4}", text.upper())) if i not in {r["id"] for r in pend}]
        if gone:
            head.append("%s 不在要联系的名单里（已经处理过，或者不是这一周要联系的单），所以没有记。" % "、".join(gone))
    head.append(("下面 %d 件待你核对，点“确认”才记下。" % len(staged)) if staged else "【这次没有记下任何东西，系统里没有改动。】")
    tail = ""
    if not staged:
        nxt = next((r for r in ([r for r in pend if r.get("rejected")] + [r for r in pend if r.get("kind") == "inform"] + pend) if not r.get("sent")), None)
        tail = ("下一位要联系的是 %s（顾客 %s）。" % (nxt["id"], nxt.get("c"))) if nxt else ""
    return "\n".join(head), tail


ECHO_RE = r"^\s*【(这次没有记下|系统里现在的状态|有 \d+ 句话|规则原文)|^\s*下面 \d+ 件待你核对|^\s*·\s*[AU]\d{2,4}（顾客"


def _strip_echo(t):
    """大模型照抄了程序写的状态行（看历史学来的）：去掉，程序自己会写"""
    out = [l for l in (t or "").splitlines() if not re.search(ECHO_RE, l)]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()


def _strip_claims(t):
    """去掉大模型自己说的“已记录 / 已排好 / 下一位……”这类话：这些只能由程序说"""
    out = [l for l in (t or "").splitlines() if not re.search(CLAIM_RE, l)]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()


NEXT_RE = r"^\s*(下一(个|位)|该联系谁|接下来联系谁)"


def _focus_of(log, pend, text):
    """返回 (当前在谈的顾客, 这句话点名的那几位, 是不是在问“下一位”)。点名一位就换成这一位；点名好几位就不锁定"""
    ids = {r["id"] for r in pend}
    c2a = {r.get("c"): r["id"] for r in pend}
    up = (text or "").upper()
    named = [i for i in dict.fromkeys(re.findall(r"A\d{4}", up) + [c2a[c] for c in re.findall(r"C\d{3}", up) if c in c2a]) if i in ids]
    focus = (log.get("focus") or {}).get("id")
    if focus not in ids:
        focus = None
    if len(named) == 1:
        focus = named[0]
    elif len(named) > 1:
        focus = None
    return focus, named, bool(re.search(NEXT_RE, text or ""))


def desk_focus(ds: str, appt: str = "") -> dict:
    """客服手动换人 / 结束当前这一位"""
    log = desk_log(ds)
    appt = (appt or "").strip().upper()
    if appt and appt in {r["id"] for r in _pend(ds)}:
        log["focus"] = {"id": appt, "t": _now()}
    else:
        log.pop("focus", None)
    _desk_save(ds, log)
    return {"ok": True, "focus": (log.get("focus") or {}).get("id", "")}


def desk_chat(ds: str, text: str, history=None) -> dict:
    """客服助手：听懂客服说的（顾客回复、已联系、问题），能做的整理成待确认的动作；客服点“确认”才执行（desk_apply）"""
    text = (text or "").strip()
    if not text:
        raise ValueError("先说一句：顾客怎么回复的，或者你想问什么")
    week = A._dataset_week(ds) or ""
    data = {"proposals": [], "runs": [], "chat": [], "declined": {}, "_staged": []}
    run = {"id": "desk", "trigger": "desk", "text": text, "steps": [], "mode": ""}
    ctx = DeskCtx(ds[:3], week, ds, run, data)
    pend = _pend(ds)
    log = desk_log(ds)
    if history is None or not history:
        history = [{"role": m["role"], "text": m.get("llm") or m["text"]} for m in log["messages"][-12:]]
    # 当前在谈的顾客：客服说到一位（A0001 或顾客编号）就锁定；后面没说编号的话，默认就是这一位；客服点“确认”记下回复后才解除
    said_text = text
    focus, named, nextq = _focus_of(log, pend, text)
    if focus and not named and not nextq:
        text = "%s %s" % (focus, text)
    try:
        cfg = llm_cfg()
    except Exception:
        cfg = None
    answer, source, note = "", "", ""
    evidence = []
    if cfg:
        try:
            sysmsg = desk_prompt(ctx, pend)
            msgs = [{"role": "system", "content": sysmsg}]
            for h in (history or [])[-12:]:
                if h.get("role") in ("user", "assistant") and h.get("text"):
                    msgs.append({"role": h["role"], "content": str(h["text"])[:1500]})
            msgs.append({"role": "user", "content": text})
            evidence = [text, sysmsg] + [str(h.get("text", "")) for h in (history or []) if h.get("role") == "user"] \
                + [str(m.get("text", "")) for m in log["messages"][-30:]]
            for _ in range(MAX_STEPS):
                m = llm_chat(cfg, msgs, _desk_specs())
                calls = m.get("tool_calls") or []
                msgs.append(_assistant_msg(m, calls))
                if not calls:
                    answer = (m.get("content") or "").strip()
                    break
                for c in calls:
                    fn = c.get("function", {})
                    try:
                        args = json.loads(fn.get("arguments") or "{}")
                    except json.JSONDecodeError:
                        args = {}
                    f = DESK_TOOLS.get(fn.get("name"), (None,))[0]
                    try:
                        res = f(ctx, **(args or {})) if f else {"error": "没有这个工具"}
                    except TypeError as e:
                        res = {"error": "参数不对：%s" % e}
                    except Exception as e:
                        res = {"error": str(e)[:200]}
                    msgs.append({"role": "tool", "tool_call_id": c.get("id", ""), "content": _short(res)})
                    evidence.append(json.dumps(res, ensure_ascii=False))
            source = "大模型（%s）" % cfg.get("provider", "")
        except RuntimeError as e:
            note, answer, data["_staged"] = str(e)[:80], "", []
    if not source:
        source = "本地规则"
        replies = A._rule_replies(text, pend) if pend else []
        if replies:
            d_record_replies(ctx, replies)
        ids = re.findall(r"A\d{4}|C\d{3}", text.upper())
        if re.search(CONTACT_RE, text) and ids:
            d_mark_contacted(ctx, [i for i in ids if i not in {x["id"] for x in data["_staged"]}])
        if data.get("_problems"):
            answer = "注意：\n" + "\n".join("· " + x for x in data["_problems"]) + "\n"
        if data["_staged"]:
            answer += "我理解的是下面 %d 件事，请你核对后点“确认”。" % len(data["_staged"])
        elif answer:
            answer += "这几条我先不记，等你问过顾客再告诉我。"
        elif is_question(text) or re.search(r"[AE]\d{2,4}|周[一二三四五六日天]", text.upper()):
            m = re.search(r"A\d{4}", text.upper())
            r = next((x for x in pend if m and x["id"] == m.group(0)), None)
            if r and re.search(r"通知|怎么写|怎么说|话术", text):
                answer = "可以这样发给顾客：" + _engine().notice_text(r)
            else:
                answer = answer_fixed(ctx, text)
        else:
            answer = ("没听出是哪几单、顾客怎么说的。可以这样说：A0044 已经打过电话了；A0044 选第 2 个；A0035 都不方便，愿意等原来的时间；A0004 顾客说周四上午方便。"
                      if pend else "现在没有要联系的顾客。有问题可以直接问，比如“A0044 为什么要改约？”")
    staged, drop = _guard_ids(text, data.get("_staged") or [], pend, history)
    if focus and not named and not nextq:
        drop = []          # 正在跟进这一位：客服没说编号就是指这一位；整理出来的别的顾客直接丢掉，不再反问“是哪一位”
    data["_staged"] = staged
    if not staged and not drop and pend and re.search(REPLY_RE, text) and not re.search(r"A\d{4}|C\d{3}", text.upper()) \
            and not is_question(text) and not re.search(r"^\s*(下一(个|位)|该联系谁)", text):
        drop = [{"id": "?"}]               # 说了顾客的回复、没说是哪一位：程序出面问，不猜
    if source.startswith("大模型") or drop:
        # 护栏：大模型的话只留“解释、回答”，记没记、排到哪、下一位是谁，由程序写
        head, tail = _program_says(staged, data.get("_problems") or [], pend, drop, data.get("_checks"), text)
        llm_raw = _strip_echo(_strip_claims(answer)) if source.startswith("大模型") else ""
        body, cut = (_fact_check(llm_raw, evidence) if source.startswith("大模型") else ("", 0))
        if cut:
            body += "\n【有 %d 句话里的编号、时间或规则编号在系统里查不到依据，已去掉。】" % cut
        rt = _rule_text(body)
        if rt:
            body += "\n" + rt
        sb = status_block(ds, said_text + " " + body) if source.startswith("大模型") else ""
        answer = "\n".join(x for x in (head, sb, body, tail) if x)
    elif not answer:
        answer = ("整理好了 %d 件事，请核对后点“确认”。" % len(staged)) if staged else "这句话我没理解，换个说法试试。"
    if nextq and not staged:
        nx = desk_progress(ds).get("next")        # “下一个”：由程序带出下一位和通知文字
        answer = (("下一位要联系的是 %s（顾客 %s）。通知文字：\n%s" % (nx["id"], nx["customer"], nx["text"])) if nx
                  else "这一周要联系的顾客都处理完了。")
    now = _now()
    if nextq and not staged:
        focus = (desk_progress(ds).get("next") or {}).get("id") or focus
    if staged and not focus and len({x["id"] for x in staged}) == 1:
        focus = staged[0]["id"]
    if focus:
        log["focus"] = {"id": focus, "t": now}
    else:
        log.pop("focus", None)
    um = {"id": uuid.uuid4().hex[:8], "role": "user", "text": said_text, "t": now}
    am = {"id": uuid.uuid4().hex[:8], "role": "assistant", "text": answer, "llm": locals().get("llm_raw") or "", "t": now, "source": source, "note": note,
          "steps": [st["title"] for st in run["steps"]], "staged": staged, "status": "open" if staged else ""}
    log["messages"] += [um, am]
    bl = log.setdefault("blocked", {})
    for x in data.get("_problems") or []:          # 卡住的单：核对没通过（约不上、没听懂、没说几点），记下原因，进度里显示
        m = re.match(r"^(A\d{4})：(.+)$", x)
        if m:
            bl[m.group(1)] = m.group(2)[:80]
    _desk_save(ds, log)
    seen = {c["id"] for c in staged}
    return {"ok": True, "answer": answer, "replies": [x for x in staged if x["type"] == "reply"], "staged": staged, "message": am,
            "left": [r["id"] for r in pend if r["id"] not in seen] if staged else [], "source": source, "llmNote": note,
            "steps": am["steps"]}


def _desk_done_line(ds):
    try:
        k = A.overview(ds)["kpi"]
    except Exception:
        k = {}
    if k.get("gaps"):
        return "要联系的顾客都处理完了；还有 %d 个缺口在店长那边（顾客不方便的会回到缺口，店长定了新做法后会再出现在这里）。" % k["gaps"]
    return "这一周要联系的顾客都处理完了，店长那边可以发布了。"


def desk_apply(ds: str, mid: str, decision: str) -> dict:
    """客服确认助手整理的动作：先记“已联系”，再记顾客回复（W8）；顾客同意的时段直接排进草稿（W7）"""
    log = desk_log(ds)
    m = next((x for x in log["messages"] if x.get("id") == mid), None)
    if not m or m.get("status") != "open":
        raise ValueError("这条已经处理过了")
    if decision != "accept":
        m["status"] = "cancelled"
        log["messages"].append({"id": uuid.uuid4().hex[:8], "role": "assistant", "t": _now(), "text": "好，这几条不记。你再说一遍顾客怎么说的就行。"})
        _desk_save(ds, log)
        return {"ok": True, "message": "已取消"}
    done, errs, replied = [], [], set()
    for x in m.get("staged") or []:
        src = x.get("src") or ds
        try:
            if x["type"] == "contact" or x.get("needContact"):
                if not A.notice_status(src).get(x["id"], {}).get("sent"):
                    A.action_notice_sent({"store": src, "id": x["id"]}, "staff")
                if x["type"] == "contact":
                    done.append("%s 已记为联系过顾客" % x["id"])
                    continue
            r = A.action_reply({"store": src, "id": x["id"], "answer": x["answer"], "pref": x.get("pref", ""), "said": x.get("said", ""), "force": bool(x.get("warn"))}, "staff")
            if r.get("ok"):
                replied.add(x["id"])
                (log.get("blocked") or {}).pop(x["id"], None)
                line = [l for l in (r.get("output") or "").strip().splitlines() if l.startswith("已记录")]
                try:
                    a = next(y for y in A.read_state(src)["cur"]["a"] if y["id"] == x["id"])
                    where = "（现在：%s）" % _engine().result_text(a)
                except Exception:
                    where = ""
                done.append((line[0][:160] if line else "%s 已记录" % x["id"]) + where)
            else:
                errs.append("%s：%s" % (x["id"], (r.get("output") or "没记上").strip().splitlines()[-1][:120]))
        except (ValueError, PermissionError) as e:
            errs.append("%s：%s" % (x["id"], e))
    m["status"] = "done" if not errs else "partial"
    if (log.get("focus") or {}).get("id") in replied:
        log.pop("focus", None)            # 这一位的回复记下了，这段对话结束
    text = "记好了：\n" + "\n".join("· " + d for d in done) if done else ""
    if errs:
        text += ("\n" if text else "") + "没记上：\n" + "\n".join("· " + e for e in errs)
    left = _pend(ds)
    nx = desk_progress(ds).get("next")
    nxt = next((r for r in left if nx and r["id"] == nx["id"]), None)
    text += "\n" + ("下一位要联系的是 %s（顾客 %s），通知在右边，联系上了告诉我顾客怎么说。" % (nxt["id"], nxt.get("c")) if nxt else
                     "还有 %d 位已联系、等顾客回话。" % len(left) if left else _desk_done_line(ds))
    log["messages"].append({"id": uuid.uuid4().hex[:8], "role": "assistant", "t": _now(), "text": text})
    _desk_save(ds, log)
    return {"ok": not errs, "done": done, "errors": errs, "message": text}

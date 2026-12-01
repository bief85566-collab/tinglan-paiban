#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""排班助手 · 自然语言入口（第 11 组）

店长说一句话
  -> 大模型解析成结构化 JSON（只负责“听懂”，不排班）
  -> 本地规则校验；信息不全就反问
  -> 调用 paiban.py event 计算方案
  -> 店长确认后 paiban.py apply 写入草稿
  -> 店长明确说“发布”后 paiban.py publish

安全约定：
  * API Key 只从环境变量读取，不写入任何文件、不打印。
  * 排班、冲突、工时、版本仍然全部由 paiban.py 计算。
  * 没有 Key 时自动退回本地规则解析，常用句式同样可用。
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PAIBAN = ROOT / "paiban.py"
DATA = ROOT / "数据"

STORES = ("S01", "S02", "S03")
STORE_RE = re.compile(r"S0[1-3](?:-\d{8}(?:-\d+)?)?")
ACTIONS = ("leave", "add", "late", "overrun", "room", "cancel")
ACTION_LABEL = {
    "leave": "请假",
    "add": "新增预约",
    "late": "顾客迟到",
    "overrun": "项目超时",
    "room": "工位不可用",
    "cancel": "顾客取消",
    "unknown": "未识别",
}
FIELD_ORDER = (
    "action", "store", "staff", "date", "part", "time",
    "project", "appointment", "minutes", "room", "missing", "clarify",
)

# 大模型偶尔会输出中文动作名，这里做一层归一化。
ACTION_ALIASES = {
    "请假": "leave", "休假": "leave", "调休": "leave",
    "新增": "add", "新增预约": "add", "加预约": "add",
    "迟到": "late",
    "超时": "overrun", "拖堂": "overrun",
    "工位不可用": "room", "room_unavailable": "room",
    "取消": "cancel", "顾客取消": "cancel", "取消预约": "cancel",
}


# ---------------------------------------------------------------------------
# 门店元数据
# ---------------------------------------------------------------------------

def _read_rows(path: Path) -> list[dict]:
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def weekday_of(date_str: str) -> str:
    d = dt.date.fromisoformat(date_str)
    return "周" + "一二三四五六日"[d.weekday()]


def load_meta(store: str) -> dict:
    """读取门店的编号、员工、工位、项目和本周日期，只读，不碰结果文件。"""
    base = DATA / store
    if not base.is_dir():
        raise ValueError(f"找不到门店数据目录：{base}")

    staff_rows = _read_rows(base / "员工.csv")
    room_rows = _read_rows(base / "工位.csv")
    project_rows = _read_rows(base / "项目口径.csv")
    appt_rows = _read_rows(base / "预约明细.csv")

    days = sorted({(r.get("日期") or "").strip() for r in appt_rows if (r.get("日期") or "").strip()})
    if not days:
        raise ValueError(f"{store} 的预约明细为空，无法确定本周日期")

    staff = [r["员工编号"].strip() for r in staff_rows]
    rooms = [r["工位编号"].strip() for r in room_rows]
    projects = [r["项目"].strip() for r in project_rows]
    if not staff or not rooms or not projects:
        raise ValueError(f"{store} 的员工/工位/项目数据不完整")

    return {
        "store": store,
        "staff": staff,
        "staff_role": {r["员工编号"].strip(): (r.get("岗位") or "").strip() for r in staff_rows},
        "rooms": rooms,
        "room_type": {r["工位编号"].strip(): (r.get("类型") or "").strip() for r in room_rows},
        "projects": projects,
        "appointments": {(r.get("预约编号") or "").strip() for r in appt_rows},
        "days": days,
        "weekday": {d: weekday_of(d) for d in days},
        "weekday_to_date": {weekday_of(d): d for d in days},
    }


# ---------------------------------------------------------------------------
# 本地规则解析（没有 API Key 时的兜底）
# ---------------------------------------------------------------------------

_CN_DIGITS = {
    "零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}


def cn2int(text: str) -> int | None:
    """把“二十”“三十五分钟”里的中文数字转成整数，失败返回 None。"""
    text = text.strip()
    if re.fullmatch(r"\d+", text):
        return int(text)
    if text == "十":
        return 10
    if "十" in text:
        left, _, right = text.partition("十")
        tens = _CN_DIGITS.get(left, 1) if left else 1
        ones = _CN_DIGITS.get(right, 0) if right else 0
        return tens * 10 + ones
    digits = [_CN_DIGITS[c] for c in text if c in _CN_DIGITS]
    if not digits:
        return None
    return int("".join(str(d) for d in digits))


def extract_date(text: str, meta: dict) -> str | None:
    """支持 2026-09-17、9月17日、周四；不猜“下周三”。"""
    if "下周" in text or "下个星期" in text:
        return None
    m = re.search(r"(20\d{2})\s*-\s*(\d{1,2})\s*-\s*(\d{1,2})", text)
    if m:
        return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    m = re.search(r"(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]", text)
    if m:
        month, day = int(m.group(1)), int(m.group(2))
        for d in meta["days"]:
            x = dt.date.fromisoformat(d)
            if x.month == month and x.day == day:
                return d
        return None
    m = re.search(r"周[一二三四五六日天]", text)
    if m:
        wd = m.group(0).replace("天", "日")
        return meta["weekday_to_date"].get(wd)
    return None


def extract_time(text: str) -> str | None:
    """支持 14:00、14点、两点半、下午两点。"""
    hour = minute = None
    m = re.search(r"(\d{1,2})\s*[:：]\s*(\d{2})", text)
    if m:
        hour, minute = int(m.group(1)), int(m.group(2))
    else:
        m = re.search(r"(\d{1,2})\s*点\s*(半|\d{1,2})?", text)
        if m:
            hour = int(m.group(1))
            if m.group(2) == "半":
                minute = 30
            elif m.group(2):
                minute = int(m.group(2))
            else:
                minute = 0
        else:
            m = re.search(r"([零一二两三四五六七八九十]{1,3})\s*点\s*(半|[零一二两三四五六七八九十]{1,3})?", text)
            if m:
                hour = cn2int(m.group(1))
                if m.group(2) == "半":
                    minute = 30
                elif m.group(2):
                    minute = cn2int(m.group(2))
                else:
                    minute = 0
    if hour is None:
        return None
    if ("下午" in text or "晚上" in text) and hour < 12:
        hour += 12
    elif "中午" in text and hour < 11:
        hour += 12
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return f"{hour:02d}:{minute:02d}"


def extract_minutes(text: str) -> int | None:
    m = re.search(r"(\d+|[零一二两三四五六七八九十]{1,3})\s*分钟", text)
    if not m:
        m = re.search(r"(?:迟到|超时|拖堂)\s*(\d+|[零一二两三四五六七八九十]{1,3})", text)
    return cn2int(m.group(1)) if m else None


def is_half(text: str) -> bool:
    """说了“半天”却没说上午还是下午：不猜，要反问。"""
    return any(k in text for k in ("半天", "半日")) and not any(k in text for k in ("上午", "早上", "下午"))


STAFF_LATE_WORDS = ("晚到", "晚点到", "晚点来", "晚来", "迟到", "晚一点到")


def extract_part(text: str) -> str | None:
    if is_half(text):
        return None
    if "全天" in text or "一整天" in text or "一天" in text:
        return "全天"
    if "上午" in text or "早上" in text:
        return "上午"
    if "下午" in text:
        return "下午"
    return None


def _action_of(t: str) -> str | None:
    unavailable = any(k in t for k in ("不可用", "维护", "停用", "坏了", "不能用"))
    if re.search(r"W\d{2}", t) and unavailable:
        return "room"
    if ("工位" in t or "测听室" in t or "验配台" in t or "调试台" in t) and unavailable:
        return "room"
    # 有预约编号又说取消 / 不来了 = 顾客取消已排好的预约（放在请假前面：这里的“不来”说的是顾客，不是员工）
    if re.search(r"A\d{4}", t) and any(k in t for k in ("取消", "不来", "来不了", "不能来", "没法来", "不约", "不做了")):
        return "cancel"
    if re.search(r"请.{0,4}假", t) or any(k in t for k in ("调休", "休假", "不来", "来不了", "不能来", "没法来", "病假", "休息")):
        return "leave"
    if any(k in t for k in STAFF_LATE_WORDS):
        # 有预约编号 = 顾客迟到；只有员工编号 = 员工晚到，请假还是迟到说不清，要反问
        if re.search(r"A\d{4}", t) or "顾客" in t:
            return "late"
        if re.search(r"E\d{2}", t):
            return "staff_late"
        return "late"
    if "超时" in t or "拖堂" in t:
        return "overrun"
    if any(k in t for k in ("新增", "加一个", "加个", "加单", "新预约", "加预约")):
        return "add"
    return None


def _parse_one(t: str, meta: dict) -> dict:
    it = {}
    m = STORE_RE.search(t)
    it["store"] = m.group(0) if m else None
    it["staff"] = (re.search(r"E\d{2}", t).group(0) if re.search(r"E\d{2}", t) else None)
    it["date"] = extract_date(t, meta)
    it["part"] = extract_part(t)
    it["time"] = extract_time(t)
    it["appointment"] = (re.search(r"A\d{4}", t).group(0) if re.search(r"A\d{4}", t) else None)
    it["room"] = (re.search(r"W\d{2}", t).group(0) if re.search(r"W\d{2}", t) else None)
    it["minutes"] = extract_minutes(t)
    it["project"] = next((p for p in sorted(meta["projects"], key=len, reverse=True) if p in t), None)
    it["action"] = _action_of(t)
    return it


def rule_parse(text: str, meta: dict) -> dict:
    """本地规则解析，覆盖课程演示里最常见的说法。
    店长补充的话用“；”接在原话后面：后面一段说到的内容覆盖前面的（比如原话“下周”没说哪天，补充“周三”）。"""
    t = text.strip()
    it = empty_intent(meta["store"])
    half = False
    for seg in [x for x in re.split(r"[；;]", t) if x.strip()]:
        one = _parse_one(seg, meta)
        for k, v in one.items():
            if v is not None and k != "store":
                it[k] = v
            elif v is not None and k == "store":
                it["store"] = v
        if one["part"]:
            half = False
        elif is_half(seg):
            half = True
    if it["action"] is None:
        it["action"] = "unknown"
    if it["action"] == "staff_late":
        it["action"] = "unknown"
        it["_amb"] = "staff_late"
    if half:
        it["_half"] = True
    return it


# ---------------------------------------------------------------------------
# 大模型解析（OpenAI 兼容接口：千问 DashScope / 豆包 Ark 均可）
# ---------------------------------------------------------------------------

def build_system_prompt(meta: dict) -> str:
    days = "、".join(f"{d} {meta['weekday'][d]}" for d in meta["days"])
    staff = "、".join(f"{s}({meta['staff_role'].get(s, '')})" for s in meta["staff"])
    rooms = "、".join(f"{w}({meta['room_type'].get(w, '')})" for w in meta["rooms"])
    projects = "、".join(meta["projects"])
    return (
        "你是社区听力门店的排班助理，只负责把店长的一句话解析成 JSON，不排班、不解释。\n"
        f"门店：{meta['store']}\n"
        f"本周日期：{days}\n"
        f"员工：{staff}\n"
        f"工位：{rooms}\n"
        f"项目：{projects}\n"
        "\n"
        "输出一个 JSON 对象，字段如下：\n"
        '{"action":"leave|add|late|overrun|room|cancel|unknown","store":"S01",'
        '"staff":"E01 或 null","date":"YYYY-MM-DD 或 null",'
        '"part":"全天|上午|下午 或 null","time":"HH:MM 或 null",'
        '"project":"项目名 或 null","appointment":"A0001 或 null",'
        '"minutes":20,"room":"W01 或 null",'
        '"missing":["字段名"],"clarify":"一句中文反问"}\n'
        "\n"
        "规则：\n"
        "1. 店长说“周四”等星期几，按上面的本周日期换算成具体日期。\n"
        "2. 不确定的字段填 null，并写进 missing；绝对不要猜。\n"
        "3. 请假要知道 员工/日期/全天还是半天；新增要知道 日期/时间/项目；"
        "迟到或超时要知 预约编号/分钟数；工位不可用要知道 工位/日期；顾客取消已排好的预约（cancel）要知道 预约编号。\n"
        "4. missing 只能用这些字段名：staff/date/part/time/project/appointment/minutes/room。"
        "用户没明确说“全天/上午/下午”时，part 必须填 null 并把 part 放进 missing，不要自己猜成全天；"
        "迟到或超时没说分钟数时 minutes 填 null 并放进 missing。\n"
        "5. clarify 用一句简短中文反问；信息齐全时填空字符串。\n"
        "6. 只输出 JSON，不要 markdown 代码块，不要多余解释。"
    )


def normalize_base_url(u: str) -> str:
    """店长粘贴地址时常漏掉 https:// 或 /compatible-mode/v1，这里补齐。"""
    u = (u or "").strip().strip("'\"‘’“”").strip().rstrip("/")
    if not u:
        return u
    if not re.match(r"^https?://", u, re.I):
        u = "https://" + u
    for tail in ("/chat/completions",):
        if u.endswith(tail):
            u = u[: -len(tail)]
    host_only = re.match(r"^https?://[^/]+$", u)
    if host_only and u.endswith("aliyuncs.com"):
        u += "/compatible-mode/v1"
    return u


# ---- 公开演示版：每天大模型调用次数上限（环境变量 PAIBAN_LLM_DAILY_LIMIT；不设或 0 = 不限，本机运行不受影响）
# 计数记在 结果/大模型调用计数.json，按台北日期每天清零。用完后 llm_config 返回 None，系统改按固定流程运行。
def _usage_file() -> str:
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "结果", "大模型调用计数.json")


def _today() -> str:
    import datetime as _d
    return (_d.datetime.utcnow() + _d.timedelta(hours=8)).strftime("%Y-%m-%d")


def llm_limit() -> int:
    v = (os.environ.get("PAIBAN_LLM_DAILY_LIMIT") or "").strip()
    return int(v) if v.isdigit() else 0


def llm_used() -> int:
    try:
        with open(_usage_file(), encoding="utf-8") as f:
            d = json.load(f)
        return int(d.get("n", 0)) if d.get("day") == _today() else 0
    except Exception:
        return 0


def llm_tick() -> None:
    """每次真正请求大模型前调用一次；超过上限就拒绝（调用方会按出错处理，改走固定流程）。"""
    lim = llm_limit()
    if not lim:
        return
    n = llm_used()
    if n >= lim:
        raise RuntimeError("今天公开演示版的大模型调用次数（%d 次）已用完，系统改按固定流程运行，明天自动恢复" % lim)
    try:
        os.makedirs(os.path.dirname(_usage_file()), exist_ok=True)
        with open(_usage_file(), "w", encoding="utf-8") as f:
            json.dump({"day": _today(), "n": n + 1, "limit": lim}, f)
    except Exception:
        pass


def llm_config() -> dict | None:
    """Key 只从环境变量读。支持 DeepSeek（DEEPSEEK_API_KEY）、千问（DASHSCOPE_API_KEY）、
    火山方舟（ARK_API_KEY），或通用的 PAIBAN_LLM_API_KEY + PAIBAN_LLM_BASE_URL。"""
    provider, key, base, model = "", "", "", ""
    if os.environ.get("PAIBAN_LLM_API_KEY"):
        provider, key = "自定义", os.environ["PAIBAN_LLM_API_KEY"]
        base, model = "https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen-plus"
    elif os.environ.get("DEEPSEEK_API_KEY"):
        provider, key = "DeepSeek", os.environ["DEEPSEEK_API_KEY"]
        base, model = "https://api.deepseek.com", "deepseek-flash"
    elif os.environ.get("DASHSCOPE_API_KEY"):
        provider, key = "通义千问", os.environ["DASHSCOPE_API_KEY"]
        base, model = "https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen-plus"
    elif os.environ.get("ARK_API_KEY"):
        provider, key = "火山方舟", os.environ["ARK_API_KEY"]
        base, model = "https://ark.cn-beijing.volces.com/api/v3", ""
    if not key:
        return None
    if llm_limit() and llm_used() >= llm_limit():
        return None
    # 终端里从网页复制时，偶尔会带上中文引号或首尾空白。
    key = key.strip().strip("'\"‘’“”").strip()
    return {
        "provider": provider,
        "key": key,
        "base_url": normalize_base_url(os.environ.get("PAIBAN_LLM_BASE_URL") or base),
        "model": os.environ.get("PAIBAN_LLM_MODEL") or model,
        "timeout": float(os.environ.get("PAIBAN_LLM_TIMEOUT") or "90"),   # 开思考模式时一步可能要几十秒
        # DeepSeek 默认开“思考模式”，每一步要多等十几秒。排班的数都由 paiban.py 算，不靠模型推理，
        # 所以默认关掉思考；想打开就在启动前设 PAIBAN_LLM_THINKING=on
        "thinking": ({"type": "enabled" if os.environ.get("PAIBAN_LLM_THINKING", "").lower() in ("on", "1", "enabled") else "disabled"}
                     if provider == "DeepSeek" else None),
    }


def extract_json_object(text: str) -> dict:
    s = text.strip()
    if s.startswith("```"):
        s = re.sub(r"^```[a-zA-Z]*\s*", "", s)
        s = re.sub(r"\s*```$", "", s)
    start, end = s.find("{"), s.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("大模型返回里没有 JSON 对象")
    obj = json.loads(s[start:end + 1])
    if not isinstance(obj, dict):
        raise ValueError("大模型返回的 JSON 不是对象")
    return obj


def _http_post_json(url: str, payload: dict, headers: dict, timeout: float) -> dict:
    llm_tick()
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _http_error_detail(e: urllib.error.HTTPError) -> str:
    """从错误响应里取一句可读信息，不回显 Key。"""
    try:
        body = e.read().decode("utf-8", "replace")
        obj = json.loads(body)
        err = obj.get("error") or {}
        return str(err.get("message") or err.get("code") or "")[:200]
    except Exception:
        return ""


def llm_parse(text: str, meta: dict) -> tuple[dict | None, str | None]:
    cfg = llm_config()
    if not cfg:
        return None, "启动时没有填大模型 Key"
    if not cfg["model"]:
        return None, "没有设置模型名（PAIBAN_LLM_MODEL）"

    if not cfg["key"].isascii() or any(ch.isspace() for ch in cfg["key"]):
        return None, "API Key 含非 ASCII 字符或空格（多半是复制到了中文引号），请重新复制"
    if not cfg["base_url"].isascii():
        return None, "PAIBAN_LLM_BASE_URL 含非 ASCII 字符"

    url = cfg["base_url"] + "/chat/completions"
    headers = {
        "Authorization": "Bearer " + cfg["key"],
        "Content-Type": "application/json",
    }
    payload = {
        "model": cfg["model"],
        "messages": [
            {"role": "system", "content": build_system_prompt(meta)},
            {"role": "user", "content": text},
        ],
        "temperature": 0,
        "response_format": {"type": "json_object"},
        **({"thinking": cfg["thinking"]} if cfg.get("thinking") else {}),
    }
    try:
        try:
            data = _http_post_json(url, payload, headers, cfg["timeout"])
        except urllib.error.HTTPError as e:
            # 部分兼容接口不支持 response_format，去掉后重试一次。
            if e.code == 400:
                payload.pop("response_format", None)
                data = _http_post_json(url, payload, headers, cfg["timeout"])
            else:
                raise
    except UnicodeEncodeError:
        return None, "请求头含非 ASCII 字符（多半是 Key 复制到了中文引号）"
    except ValueError:
        return None, "接口地址格式不对（%s），或接口返回的不是 JSON" % cfg["base_url"]
    except urllib.error.HTTPError as e:
        detail = _http_error_detail(e)
        if e.code == 401:
            return None, "API Key 无效或已被删除（HTTP 401）"
        if e.code == 403:
            msg = "Key 有效，但这个业务空间没有该模型的访问权限（HTTP 403，模型可能未开通）"
            return None, msg + ("：" + detail if detail else "")
        if e.code == 404:
            return None, "接口地址不对，检查 PAIBAN_LLM_BASE_URL"
        return None, "大模型接口返回 HTTP %d%s" % (e.code, ("：" + detail) if detail else "")
    except urllib.error.URLError:
        return None, "连不上大模型服务（检查网络或 PAIBAN_LLM_BASE_URL）"
    except (TimeoutError, OSError):
        return None, "调用大模型超时"

    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        return None, "大模型返回格式不符合预期"

    try:
        return extract_json_object(content), None
    except (ValueError, json.JSONDecodeError) as e:
        return None, f"大模型返回的不是合法 JSON（{e}）"


def normalize_date_value(value, meta: dict) -> str | None:
    if not value:
        return None
    s = str(value).strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return s
    return extract_date(s, meta)


def normalize_time_value(value) -> str | None:
    if not value:
        return None
    return extract_time(str(value))


def to_int(value) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    s = str(value).strip()
    m = re.search(r"\d+", s)
    if m:
        return int(m.group())
    return cn2int(s)


def normalize_llm(obj: dict, meta: dict) -> dict:
    it = empty_intent(meta["store"])
    action = str(obj.get("action") or "").strip().lower()
    it["action"] = ACTION_ALIASES.get(action, action)
    it["store"] = str(obj.get("store") or meta["store"]).strip()
    it["staff"] = (str(obj["staff"]).strip().upper() if obj.get("staff") else None)
    it["date"] = normalize_date_value(obj.get("date"), meta)
    part = str(obj.get("part") or "").strip()
    it["part"] = part if part in ("全天", "上午", "下午") else None
    it["time"] = normalize_time_value(obj.get("time"))
    it["project"] = str(obj["project"]).strip() if obj.get("project") else None
    it["appointment"] = (str(obj["appointment"]).strip().upper() if obj.get("appointment") else None)
    it["minutes"] = to_int(obj.get("minutes"))
    it["room"] = (str(obj["room"]).strip().upper() if obj.get("room") else None)
    return it


# ---------------------------------------------------------------------------
# 校验与反问
# ---------------------------------------------------------------------------

def empty_intent(store: str) -> dict:
    it = {k: None for k in FIELD_ORDER}
    it["store"] = store
    it["action"] = "unknown"
    it["missing"] = []
    it["clarify"] = ""
    return it


def field_questions(meta: dict) -> dict:
    return {
        "staff": "请问是哪位员工（%s）？" % "、".join(meta["staff"]),
        "date": "请问是哪一天（%s 至 %s 之间）？" % (meta["days"][0][5:], meta["days"][-1][5:]),
        "part": "是全天、上午还是下午？",
        "time": "请问几点开始？",
        "project": "请问做什么项目（%s）？" % "、".join(meta["projects"]),
        "appointment": "请问是哪张预约（如 A0028）？",
        "minutes": "请问迟到或超时多少分钟？",
        "room": "请问是哪个工位（%s）？" % "、".join(meta["rooms"]),
    }


def make_clarify(action: str, missing: list[str], invalid: list[str], meta: dict) -> str:
    if action not in ACTIONS:
        return "我没听懂这是哪类变动（请假/新增/迟到/超时/工位不可用），请换个说法？"
    questions = field_questions(meta)
    qs = [questions[f] for f in missing if f in questions]
    msg = "".join(qs)
    if invalid:
        msg = "；".join(invalid) + ("。" + msg if msg else "")
    return msg


def validate(intent: dict, meta: dict) -> tuple[dict, bool]:
    missing: list[str] = []
    invalid: list[str] = []
    it = intent
    action = it.get("action")
    if action not in ACTIONS:
        missing.append("action")
    # 门店以命令行/交互模式选定的为准，避免大模型把句子里的门店串进来。
    it["store"] = meta["store"]

    date = it.get("date")
    if action in ("leave", "add", "room"):
        if not date:
            missing.append("date")
        elif date not in meta["days"]:
            invalid.append("日期 %s 不在 %s 至 %s 这一周" % (date, meta["days"][0][5:], meta["days"][-1][5:]))
    elif date and date not in meta["days"]:
        invalid.append("日期 %s 不在 %s 至 %s 这一周" % (date, meta["days"][0][5:], meta["days"][-1][5:]))

    if action == "leave":
        staff = it.get("staff")
        if not staff:
            missing.append("staff")
        elif staff not in meta["staff"]:
            invalid.append("员工 %s 不在 %s" % (staff, meta["store"]))
        if it.get("part") not in ("全天", "上午", "下午"):
            missing.append("part")
    elif action == "add":
        if not it.get("time"):
            missing.append("time")
        elif not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", it["time"]):
            invalid.append("时间 %s 不是 HH:MM" % it["time"])
        if not it.get("project"):
            missing.append("project")
        elif it["project"] not in meta["projects"]:
            invalid.append("项目 %s 不在 %s" % (it["project"], meta["store"]))
    elif action == "cancel":
        appt = it.get("appointment")
        if not appt:
            missing.append("appointment")
        elif appt not in meta["appointments"]:
            invalid.append("预约 %s 不在 %s" % (appt, meta["store"]))
    elif action in ("late", "overrun"):
        appt = it.get("appointment")
        if not appt:
            missing.append("appointment")
        elif appt not in meta["appointments"]:
            invalid.append("预约 %s 不在 %s" % (appt, meta["store"]))
        minutes = it.get("minutes")
        if not minutes:
            missing.append("minutes")
        elif not isinstance(minutes, int) or minutes <= 0:
            invalid.append("分钟数要是正整数")
    elif action == "room":
        room = it.get("room")
        if not room:
            missing.append("room")
        elif room not in meta["rooms"]:
            invalid.append("工位 %s 不在 %s" % (room, meta["store"]))

    # 去重但保持顺序
    missing = list(dict.fromkeys(missing))
    invalid = list(dict.fromkeys(invalid))
    it["missing"] = missing
    it["clarify"] = make_clarify(action, missing, invalid, meta)
    if it.get("_amb") == "staff_late":
        who = it.get("staff") or "这位员工"
        day = (" " + weekday_of(it["date"]) + " " + it["date"][5:]) if it.get("date") else ""
        it["clarify"] = ("%s%s 是要请假，还是只是晚到一会儿？系统里的“迟到”是指顾客迟到（要给预约编号）；"
                         "员工晚到请按请假录入：晚到半天说“上午请假”，整天来不了说“全天请假”。" % (who, day))
    elif "part" in missing and it.get("_half"):
        it["clarify"] = it["clarify"].replace("是全天、上午还是下午？", "请的是上午半天还是下午半天？")
    return it, not missing and not invalid


def parse_text(text: str, meta: dict, offline: bool = False) -> tuple[dict, bool, str]:
    """返回 (intent, 是否信息齐全, 解析来源)。"""
    if not offline:
        obj, err = llm_parse(text, meta)
        if obj is not None:
            it = normalize_llm(obj, meta)
            if it.get("action") == "late" and it.get("staff") and not it.get("appointment"):
                it["action"], it["_amb"] = "unknown", "staff_late"
                it, ok = validate(it, meta)
                return it, ok, "大模型解析"
            if is_half(text) and not any(k in text.split("；")[-1] for k in ("全天", "上午", "下午")):
                it["part"], it["_half"] = None, True
            if it.get("action") in ACTIONS:
                it, ok = validate(it, meta)
                return it, ok, "大模型解析"
            # 大模型没听懂时，再用本地规则兜底。
        else:
            print("（大模型解析不可用：%s；改用本地规则）" % err, file=sys.stderr)

    it = rule_parse(text, meta)
    it, ok = validate(it, meta)
    return it, ok, "本地规则"


# ---------------------------------------------------------------------------
# 调用 paiban.py
# ---------------------------------------------------------------------------

def build_event_args(intent: dict) -> list[str]:
    action = intent["action"]
    store = intent["store"]
    if action == "leave":
        return ["event", store, "leave", intent["staff"], intent["date"], intent["part"]]
    if action == "add":
        return ["event", store, "add", intent["date"], intent["time"], intent["project"]]
    if action == "late":
        return ["event", store, "late", intent["appointment"], str(intent["minutes"])]
    if action == "overrun":
        return ["event", store, "overrun", intent["appointment"], str(intent["minutes"])]
    if action == "room":
        return ["event", store, "room", intent["room"], intent["date"]]
    if action == "cancel":
        return ["event", store, "cancel", intent["appointment"]]
    raise ValueError("未知的变动类型：%s" % action)


def run_paiban(args: list[str]) -> tuple[int, str]:
    cmd = [sys.executable, str(PAIBAN)] + args
    proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True)
    out = (proc.stdout or "") + (proc.stderr or "")
    if out:
        print(out.rstrip())
    return proc.returncode, out


def intent_summary(intent: dict) -> str:
    parts = []
    for key in ("store", "action", "staff", "date", "part", "time",
                "project", "appointment", "minutes", "room"):
        value = intent.get(key)
        if value not in (None, ""):
            parts.append(f"{key}={value}")
    return " ".join(parts)


def prompt_plan(plans: list[str]) -> str | None:
    choices = plans + ["none"]
    while True:
        ans = input("选择方案（%s；直接回车=取消）> " % "/".join(choices)).strip()
        if not ans:
            return None
        up = ans.upper()
        if up in plans or up == "NONE":
            return up
        print("只能输入 " + "/".join(choices))


def apply_plan(store: str, plan: str) -> bool:
    code, _ = run_paiban(["apply", store, plan])
    return code == 0


def do_publish(store: str) -> bool:
    print("【发布前核对】1) 下周上班名单与实际一致；2) 缺口已处理或已知晓；3) 特殊情况已考虑。")
    # publish 自己会先跑 9 项检查，不通过会拒绝。
    code, _ = run_paiban(["publish", store, "--confirm"])
    return code == 0


def handle_sentence(
    text: str,
    store: str,
    *,
    offline: bool,
    plan: str | None,
    publish: bool,
    confirm: bool,
    dry_run: bool,
    json_mode: bool,
    interactive: bool = False,
) -> int:
    try:
        meta = load_meta(store)
    except ValueError as e:
        print("错误：%s" % e, file=sys.stderr)
        return 1

    intent, ok, source = parse_text(text, meta, offline=offline)

    if json_mode:
        intent = dict(intent)
        intent["_source"] = source
        print(json.dumps(intent, ensure_ascii=False, indent=2))
        return 0 if ok else 2

    print("【解析】" + intent_summary(intent) + f"（{source}）")
    if not ok:
        print("【需要确认】" + intent.get("clarify", "信息不全，请再说一次。"))
        return 2

    args = build_event_args(intent)
    print("【命令】python3 paiban.py " + " ".join(args))
    if dry_run:
        return 0

    code, out = run_paiban(args)
    if code != 0:
        return code

    plans = re.findall(r"方案\s*([A-Z])", out)
    need_consent = "需员工同意改班" in out
    if need_consent:
        print("【提醒】该方案需要员工同意改班，请先与员工确认。")

    if plan is not None:
        chosen = plan.upper()
        if chosen != "NONE" and chosen not in plans:
            print("错误：方案 %s 不在可选项中（%s）" % (chosen, "、".join(plans)), file=sys.stderr)
            return 2
        if not apply_plan(store, chosen):
            return 1
        if publish:
            if not confirm:
                print("错误：发布需要加 --confirm。", file=sys.stderr)
                return 1
            return 0 if do_publish(store) else 1
        return 0

    if publish:
        print("错误：--publish 需要同时用 --plan 选定方案。", file=sys.stderr)
        return 1

    if interactive:
        chosen = prompt_plan(plans)
        if not chosen:
            print("已取消，班表没有改动。")
            return 0
        if not apply_plan(store, chosen):
            return 1
        ans = input("要现在发布吗？输入“发布”才会发布，其他回车跳过。> ").strip()
        if ans == "发布":
            return 0 if do_publish(store) else 1
        print("已保留草稿，未发布。")
        return 0

    print("【下一步】确认方案后，加 --plan A/B/C/none 再运行；或加 -i 进入交互模式。")
    return 0


def interactive_mode(store: str | None, offline: bool) -> int:
    print("排班助手 · 自然语言入口")
    if not store:
        store = input("门店（S01/S02/S03）> ").strip().upper()
    if not STORE_RE.fullmatch(store):
        print("错误：门店只能是 S01/S02/S03", file=sys.stderr)
        return 1

    print(f"当前门店 {store}。直接说一句话，例如：E01 周四全天请假。输入“退出”结束。")
    while True:
        try:
            text = input("\n店长> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if text.lower() in ("退出", "exit", "quit", "q"):
            break
        if not text:
            continue
        new_store = detect_store(text, None) or store
        if new_store != store:
            try:
                load_meta(new_store)
            except ValueError as e:
                print("错误：%s" % e, file=sys.stderr)
                continue
            store = new_store
            print(f"（切换到 {store}）")
        handle_sentence(
            text, store, offline=offline, plan=None, publish=False,
            confirm=False, dry_run=False, json_mode=False, interactive=True,
        )
    return 0


# ---------------------------------------------------------------------------
# 命令行
# ---------------------------------------------------------------------------

def detect_store(text: str, explicit: str | None = None) -> str | None:
    if explicit:
        return explicit
    m = STORE_RE.search(text or "")
    return m.group(0) if m else None


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="排班助手 · 自然语言入口：一句话 -> 结构化 JSON -> paiban.py 重排",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例：\n"
            "  python3 nl_assistant.py --store S01 --say \"E01 周四全天请假\"\n"
            "  python3 nl_assistant.py --store S01 --say \"周三 14:00 新增复测\"\n"
            "  python3 nl_assistant.py --store S01 --say \"A0037 迟到 20 分钟\"\n"
            "  python3 nl_assistant.py --store S01 --say \"W01 周三 不可用\"\n"
            "  python3 nl_assistant.py --store S01 -i\n"
            "\n"
            "环境变量：PAIBAN_LLM_API_KEY（必填才走大模型）、\n"
            "  PAIBAN_LLM_BASE_URL（默认千问 DashScope 兼容地址）、PAIBAN_LLM_MODEL。\n"
        ),
    )
    p.add_argument("--store", help="门店编号，句子里带 S01 时可省略")
    p.add_argument("--say", metavar="一句话", help="非交互：解析并计算方案")
    p.add_argument("-i", "--interactive", action="store_true", help="交互模式")
    p.add_argument("--offline", action="store_true", help="不调用大模型，只用本地规则")
    p.add_argument("--dry-run", action="store_true", help="只解析并显示命令，不调用 paiban.py")
    p.add_argument("--plan", choices=["A", "B", "C", "none"], help="采用哪个方案（店长确认后）")
    p.add_argument("--publish", action="store_true", help="采用方案后继续发布")
    p.add_argument("--confirm", action="store_true", help="配合 --publish，表示店长已确认")
    p.add_argument("--json", action="store_true", help="只输出解析后的 JSON")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if args.publish and not args.confirm:
        print("错误：发布需要加 --confirm。", file=sys.stderr)
        return 1

    if args.interactive:
        return interactive_mode(args.store, args.offline)

    if args.say:
        store = detect_store(args.say, args.store)
        if not store:
            print("错误：请用 --store S01 指定门店，或在句子里写出门店编号。", file=sys.stderr)
            return 1
        return handle_sentence(
            args.say, store, offline=args.offline, plan=args.plan,
            publish=args.publish, confirm=args.confirm, dry_run=args.dry_run,
            json_mode=args.json,
        )

    if args.publish:
        if not args.store:
            print("错误：--publish 需要 --store。", file=sys.stderr)
            return 1
        return 0 if do_publish(args.store) else 1

    build_parser().print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

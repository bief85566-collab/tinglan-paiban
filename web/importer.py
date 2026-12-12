#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""web/importer.py — 预约表解析（CSV / XLSX），只做“读表”，不做排班。

对外只有一个函数：

    parse_file(data: bytes, filename: str, projects: dict | None = None) -> dict

返回::

    {
      "ok": bool,
      "errors": [str],                      # 给用户看的中文错误
      "format": "csv" | "xlsx" | "",        # 无法识别格式时为空串
      "headers": [...],                     # 原始表头（已去首尾空白）
      "week_start": "2026-09-14" | None,    # 周一
      "weeks": ["2026-09-14"],              # 去重后的周一起始日（升序）
      "rows": [ {9 个标准列} ],
      "count": int
    }

约定：
  * 有错误时 ok=False 且 rows=[]（不返回“半份数据”，避免错误数据被写进数据集）；
  * 日期统一 YYYY-MM-DD，时间统一 HH:MM，登记时间统一 YYYY-MM-DD HH:MM；
  * 只允许周一到周六的日期，一次导入只能是同一周；
  * 只用 Python 标准库（csv / zipfile / xml.etree.ElementTree）。
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import posixpath
import re
import zipfile
import xml.etree.ElementTree as ET

__all__ = ["parse_file", "COLUMNS"]

# 9 个标准列（顺序与 数据/<门店>/预约明细.csv 一致）
COLUMNS = [
    "预约编号",
    "日期",
    "开始时间",
    "项目",
    "预计时长分钟",
    "所需岗位",
    "所需工位",
    "登记时间",
    "顾客编号",
]

# 列名兼容表：标准列 -> 可接受的别名（大小写、空格、括号备注不敏感）
_ALIASES = {
    "预约编号": ["预约编号", "编号", "预约号", "id", "预约单号", "单号", "booking id", "booking no", "appointment id"],
    "日期": ["日期", "预约日期", "服务日期", "date", "booking date"],
    "开始时间": ["开始时间", "时间", "时段", "开始", "预约时间", "start time", "start", "time"],
    "项目": ["项目", "服务项目", "项目名称", "项目内容", "service", "service type"],
    "预计时长分钟": ["预计时长分钟", "预计时长", "时长", "时长分钟", "所需时长", "duration", "duration min", "duration minutes"],
    "所需岗位": ["所需岗位", "岗位", "所需职位", "职位", "role", "required role", "staff role"],
    "所需工位": ["所需工位", "工位", "所需房间", "房间", "station", "required station", "room"],
    "登记时间": ["登记时间", "登记", "下单时间", "预约登记时间", "registered at", "registered", "booked at"],
    "顾客编号": ["顾客编号", "顾客", "客户编号", "客户", "顾客id", "客户id", "customer id", "customer"],
}

# 表头里必须出现的列（其余列可以靠 projects 或默认值补）
_REQUIRED_HEADERS = ("日期", "开始时间", "项目")

# 一次最多回显多少条错误，避免整页都是红字
MAX_ERRORS = 20

_FULLWIDTH = str.maketrans("０１２３４５６７８９：／－．　", "0123456789:/-. ")


class _Bad(Exception):
    """解析失败（消息直接给用户看）。"""


# ------------------------------------------------------------------ 小工具
def _clean(v) -> str:
    """把单元格值变成去掉首尾空白的字符串（不丢小数信息给浮点数用）。"""
    if v is None:
        return ""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, float):
        if v.is_integer():
            return str(int(v))
        return ("%.10f" % v).rstrip("0").rstrip(".")
    return str(v).replace("\ufeff", "").replace("\u3000", " ").strip()


def _fullwidth(s: str) -> str:
    s = s.translate(_FULLWIDTH)
    return s.replace("—", "-").replace("–", "-").replace("－", "-")


def _norm_header(v) -> str:
    """表头归一化：去空格/括号备注/标点，转小写。"""
    s = _clean(v).replace("\u3000", " ")
    s = re.sub(r"[（(][^）)]*[）)]", "", s)  # 去掉“（分钟）”这类备注
    s = re.sub(r"\s+", "", s)
    s = s.strip("*:：#-_ ")
    return s.lower()


def _build_alias_index():
    idx = {}
    for col in COLUMNS:
        for alias in [col] + _ALIASES.get(col, []):
            key = _norm_header(alias)
            if key and key not in idx:
                idx[key] = col
    return idx


_ALIAS_INDEX = _build_alias_index()


def _local(tag) -> str:
    """去掉 XML 命名空间，只留本地名。"""
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1]


def _is_empty_row(row) -> bool:
    return not any(_clean(c) for c in row)


def _cell(row, mapping, name):
    i = mapping.get(name)
    if i is None or i >= len(row):
        return ""
    return row[i]


def _add_error(errors, msg: str) -> None:
    if len(errors) < MAX_ERRORS:
        errors.append(msg)
    elif len(errors) == MAX_ERRORS:
        errors.append("（问题较多，只显示前 %d 条；请修正后重新导入。）" % MAX_ERRORS)


# ------------------------------------------------------------------ 日期 / 时间 / 时长
def _serial_date(n: float, date1904: bool = False) -> dt.date:
    """Excel 序列号转日期。1900 日期系统含 1900-02-29 的历史 bug，用 1899-12-30 作基准。"""
    days = int(n)
    if date1904:
        return dt.date(1904, 1, 1) + dt.timedelta(days=days)
    if days < 60:
        return dt.date(1899, 12, 31) + dt.timedelta(days=days)
    return dt.date(1899, 12, 30) + dt.timedelta(days=days)


def _parse_date(v, date1904: bool = False) -> dt.date:
    if isinstance(v, bool):
        raise _Bad("「%s」不是有效日期" % _clean(v))
    if isinstance(v, (int, float)):
        n = float(v)
        if n <= 0:
            raise _Bad("Excel 日期数字 %s 无效" % _clean(v))
        return _serial_date(n, date1904)

    s = _fullwidth(_clean(v))
    if not s:
        raise _Bad("日期为空")
    # 允许 "2026-09-14 09:30" / "2026-09-14T09:30:00" 这种带时间的写法
    s = re.split(r"[ T]", s, maxsplit=1)[0]

    m = re.fullmatch(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", s)
    if not m:
        m = re.fullmatch(r"(\d{4})年(\d{1,2})月(\d{1,2})日?", s)
    if not m:
        m = re.fullmatch(r"(\d{4})(\d{2})(\d{2})", s)
    if m:
        y, mo, d = (int(x) for x in m.groups())
        try:
            return dt.date(y, mo, d)
        except ValueError:
            raise _Bad("「%s」不是有效日期" % s)

    if re.fullmatch(r"\d+(?:\.\d+)?", s):
        n = float(s)
        if n < 1:
            raise _Bad("「%s」看起来是时间而不是日期" % s)
        return _serial_date(n, date1904)

    raise _Bad("「%s」不是有效日期" % s)


def _minutes_of_day(f: float) -> int:
    if f < 0:
        raise _Bad("时间数字 %s 无效" % f)
    if f < 1:  # Excel 小数时间（一天的比例）
        minutes = int(round(f * 1440))
    elif f < 24:  # 直接写成小时数，如 9.5 -> 09:30
        minutes = int(round(f * 60))
    else:  # 完整日期时间序列号，取小数部分
        minutes = int(round((f - int(f)) * 1440))
    return minutes % 1440


def _hm(minutes: int) -> str:
    return "%02d:%02d" % (minutes // 60, minutes % 60)


def _apply_period(hour: int, period: str) -> int:
    if period in ("下午", "晚上") and hour < 12:
        hour += 12
    elif period == "中午" and hour < 11:
        hour += 12
    elif period in ("上午", "早上", "凌晨") and hour == 12:
        hour = 0
    return hour


def _parse_time(v) -> str:
    if isinstance(v, bool):
        raise _Bad("「%s」不是有效时间" % _clean(v))
    if isinstance(v, (int, float)):
        return _hm(_minutes_of_day(float(v)))

    s = _fullwidth(_clean(v))
    if not s:
        raise _Bad("时间为空")
    s = s.replace(" ", "")

    if re.fullmatch(r"\d+(?:\.\d+)?", s):
        f = float(s)
        if f < 1:  # Excel 小数时间，如 0.3958333
            return _hm(_minutes_of_day(f))
        if "." in s:  # 9.30 / 9.3 当作 HH.MM
            hh, mm = s.split(".", 1)
            if len(mm) <= 2:
                h, mi = int(hh), int(mm.ljust(2, "0"))
                if 0 <= h <= 23 and 0 <= mi <= 59:
                    return _hm(h * 60 + mi)
        if 3 <= len(s) <= 4:  # 0930 / 930
            return _parse_time("%s:%s" % (s[:-2], s[-2:]))
        if f < 24:
            return _hm(_minutes_of_day(f))

    m = re.fullmatch(r"(上午|下午|中午|晚上|早上|凌晨)?(\d{1,2})[:.](\d{1,2})(?::(\d{1,2}))?", s)
    if m:
        period, h, mi = m.group(1) or "", int(m.group(2)), int(m.group(3))
    else:
        m = re.fullmatch(r"(上午|下午|中午|晚上|早上|凌晨)?(\d{1,2})[点时](\d{1,2})分?", s)
        if m:
            period, h, mi = m.group(1) or "", int(m.group(2)), int(m.group(3))
        else:
            m = re.fullmatch(r"(上午|下午|中午|晚上|早上|凌晨)?(\d{1,2})[点时]?", s)
            if not m:
                raise _Bad("「%s」不是有效时间" % s)
            period, h, mi = m.group(1) or "", int(m.group(2)), 0

    h = _apply_period(h, period)
    if not (0 <= h <= 23 and 0 <= mi <= 59):
        raise _Bad("「%s」不是有效时间" % s)
    return _hm(h * 60 + mi)


def _parse_duration(v):
    """返回分钟整数；无法识别返回 None。"""
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        n = int(round(float(v)))
        return n if n > 0 else None

    s = _fullwidth(_clean(v))
    if not s:
        return None
    s = s.lower().replace(" ", "")

    # 1小时30分 / 1.5小时 / 90分钟 / 1h
    m = re.fullmatch(
        r"(?:(\d+(?:\.\d+)?)(?:小时|h|hr))?(?:(\d+)(?:分钟|分|min))?", s
    )
    if m and (m.group(1) or m.group(2)):
        total = float(m.group(1) or 0) * 60 + int(m.group(2) or 0)
        n = int(round(total))
        return n if n > 0 else None

    m = re.fullmatch(r"(\d+(?:\.\d+)?)", s)
    if m:
        n = int(round(float(m.group(1))))
        return n if n > 0 else None
    return None


# 英文表里的项目、岗位、工位名称 → 系统里的中文名称
_VALUE_ALIASES = {
    "hearing assessment": "听力评估", "hearing test": "听力评估",
    "retest": "复测", "re-test": "复测", "follow-up test": "复测", "follow up test": "复测",
    "fitting": "验配", "hearing aid fitting": "验配",
    "repair": "维修", "hearing aid repair": "维修",
    "audiologist": "听力师", "fitter": "验配师", "hearing aid fitter": "验配师",
    "test booth": "测听室", "booth": "测听室", "sound booth": "测听室", "testing room": "测听室",
    "fitting bench": "验配台", "repair bench": "验配台", "bench": "验配台",
}


def _zh_value(v: str) -> str:
    return _VALUE_ALIASES.get(re.sub(r"\s+", " ", (v or "").strip().lower()), v)


def _project_info(projects, name: str) -> dict:
    """从项目口径里取 {dur, role, room}，找不到返回空 dict。"""
    if not isinstance(projects, dict) or not name:
        return {}
    val = projects.get(name)
    if val is None:
        lowered = {str(k).strip().lower(): v for k, v in projects.items()}
        val = lowered.get(name.strip().lower())
    if val is None:
        return {}
    if isinstance(val, dict):
        info = {}
        dur = val.get("dur") or val.get("时长") or val.get("预计时长分钟")
        role = val.get("role") or val.get("岗位") or val.get("所需岗位")
        room = val.get("room") or val.get("工位") or val.get("所需工位")
        parsed = _parse_duration(dur)
        if parsed:
            info["dur"] = parsed
        if _clean(role):
            info["role"] = _clean(role)
        if _clean(room):
            info["room"] = _clean(room)
        return info
    parsed = _parse_duration(val)
    return {"dur": parsed} if parsed else {}


def _parse_reg(v, date_s: str, time_s: str, date1904: bool = False) -> str:
    """登记时间规范成 YYYY-MM-DD HH:MM；为空时用 日期 + 开始时间。"""
    if isinstance(v, bool):
        raise _Bad("「%s」不是有效登记时间" % _clean(v))
    if isinstance(v, (int, float)):
        f = float(v)
        if f >= 1:
            d = _serial_date(f, date1904)
            return "%s %s" % (d.isoformat(), _hm(_minutes_of_day(f - int(f))))
        return "%s %s" % (date_s, _hm(_minutes_of_day(f)))

    s = _fullwidth(_clean(v))
    if not s:
        return "%s %s" % (date_s, time_s)

    s = re.sub(r"^(\d{4}[-/.]\d{1,2}[-/.]\d{1,2})[Tt]", r"\1 ", s)
    parts = s.split()
    if len(parts) >= 2:
        d = _parse_date(parts[0], date1904)
        t = _parse_time(parts[1])
        return "%s %s" % (d.isoformat(), t)

    try:
        d = _parse_date(s, date1904)
        return "%s 00:00" % d.isoformat()
    except _Bad:
        pass
    try:
        return "%s %s" % (date_s, _parse_time(s))
    except _Bad:
        raise _Bad("「%s」不是有效的登记时间（应为 YYYY-MM-DD HH:MM）" % s)


# ------------------------------------------------------------------ CSV
def _decode_text(data: bytes) -> str:
    for enc in ("utf-8-sig", "gbk"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    raise _Bad("CSV 编码无法识别（支持 UTF-8 / GBK），请在 Excel 里另存为「CSV UTF-8」后重试。")


def _detect_delimiter(text: str) -> str:
    for line in text.splitlines()[:20]:
        if not line.strip():
            continue
        tabs, commas = line.count("\t"), line.count(",")
        if tabs and tabs >= commas:
            return "\t"
        if commas:
            return ","
        if tabs:
            return "\t"
        if line.count(";") > 1:
            return ";"
        break
    return ","


def _read_csv_rows(text: str):
    delim = _detect_delimiter(text)
    try:
        return [list(r) for r in csv.reader(io.StringIO(text), delimiter=delim)]
    except csv.Error as ex:
        # 12-12：以前把 Python 的英文报错直接甩给店长（new-line character seen in unquoted field…），
        # 看不明白。现在说人话，并告诉怎么改。
        raise _Bad("这个文件读不出来（第 %s 行附近的内容不是正常表格）。"
                   "如果是从别的软件导出的，请用 Excel / WPS 打开后另存为「CSV UTF-8」或 .xlsx 再导入。（原始提示：%s）"
                   % (getattr(ex, 'line_num', '?') or '?', ex))


# ------------------------------------------------------------------ XLSX
def _col_index(ref):
    m = re.match(r"^([A-Za-z]+)", ref or "")
    if not m:
        return None
    n = 0
    for ch in m.group(1).upper():
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def _sheet_sort_key(name: str) -> int:
    m = re.search(r"(\d+)\.xml$", name or "")
    return int(m.group(1)) if m else 0


def _rich_text(el) -> str:
    """取 <si>/<is> 里的文本：普通 <t> 或富文本 <r><t>，忽略注音 <rPh>。"""
    parts = []
    for child in el:
        tag = _local(child.tag)
        if tag == "t":
            parts.append(child.text or "")
        elif tag == "r":
            for sub in child:
                if _local(sub.tag) == "t":
                    parts.append(sub.text or "")
    return "".join(parts)


def _si_text(si) -> str:
    return _rich_text(si)


def _read_shared_strings(read) -> list:
    try:
        raw = read("xl/sharedStrings.xml")
    except KeyError:
        return []
    root = ET.fromstring(raw)
    out = []
    for si in root:
        if _local(si.tag) == "si":
            out.append(_si_text(si))
    return out


def _cell_value(c, shared):
    t = (c.get("t") or "").strip()
    if t == "inlineStr":
        for child in c:
            if _local(child.tag) == "is":
                return _rich_text(child)
        return ""

    v_el = None
    for child in c:
        if _local(child.tag) == "v":
            v_el = child
            break
    if v_el is None or v_el.text is None:
        return ""
    raw = v_el.text

    if t == "s":
        try:
            idx = int(raw.strip())
        except ValueError:
            return raw
        return shared[idx] if 0 <= idx < len(shared) else ""
    if t == "b":
        return "TRUE" if raw.strip() in ("1", "true", "TRUE") else "FALSE"
    if t in ("str", "e", "d"):
        return raw

    txt = raw.strip()
    try:
        f = float(txt)
    except ValueError:
        return raw
    return int(f) if f.is_integer() else f


def _sheet_target(sheet_el, read):
    rid = None
    for key, val in sheet_el.attrib.items():
        if key == "r:id" or (key.startswith("{") and key.endswith("}id")):
            rid = val
            break
    if not rid:
        return None
    try:
        raw = read("xl/_rels/workbook.xml.rels")
    except KeyError:
        return None
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return None
    for el in root:
        if _local(el.tag) == "Relationship" and el.get("Id") == rid:
            return el.get("Target")
    return None


def _resolve_sheet_path(target, names, lower) -> str:
    if target:
        t = target.replace("\\", "/").strip()
        if t.startswith("/"):
            path = t[1:]
        elif t.lower().startswith("xl/"):
            path = t
        else:
            path = posixpath.normpath(posixpath.join("xl", t))
        if path.lower() in lower:
            return path

    cands = [n for n in names if re.fullmatch(r"(?i)xl/worksheets/sheet\d+\.xml", n)]
    if not cands:
        cands = [
            n
            for n in names
            if n.lower().startswith("xl/worksheets/") and n.lower().endswith(".xml")
        ]
    if not cands:
        raise _Bad("Excel 文件里没有可读取的工作表。")
    return sorted(cands, key=_sheet_sort_key)[0]


def _read_sheet_rows(read, path: str, shared) -> list:
    root = ET.fromstring(read(path))
    sheet_data = None
    for el in root.iter():
        if _local(el.tag) == "sheetData":
            sheet_data = el
            break
    if sheet_data is None:
        return []

    rows = []
    for row_el in sheet_data:
        if _local(row_el.tag) != "row":
            continue
        cells = {}
        seq = 0
        for c in row_el:
            if _local(c.tag) != "c":
                continue
            col = _col_index(c.get("r"))
            if col is None:
                col = seq
            seq = col + 1
            cells[col] = _cell_value(c, shared)

        try:
            row_no = int(row_el.get("r"))
        except (TypeError, ValueError):
            row_no = len(rows) + 1

        if not cells:
            while len(rows) < row_no:
                rows.append([])
            continue

        while len(rows) < row_no - 1:
            rows.append([])
        width = max(cells) + 1
        rows.append([cells.get(i, "") for i in range(width)])
    return rows


def _read_xlsx(data: bytes):
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise _Bad("不是有效的 .xlsx 文件（可能已损坏或被改了扩展名）。")

    with zf:
        names = zf.namelist()
        lower = {n.lower(): n for n in names}

        def read(name):
            actual = lower.get(name.lower())
            if actual is None:
                raise KeyError(name)
            return zf.read(actual)

        try:
            wb_root = ET.fromstring(read("xl/workbook.xml"))
        except KeyError:
            raise _Bad("不是有效的 .xlsx 文件（缺少 xl/workbook.xml）。")

        date1904 = False
        for el in wb_root.iter():
            if _local(el.tag) == "workbookPr":
                date1904 = str(el.get("date1904") or "").lower() in ("1", "true")
                break

        sheet_el = next((e for e in wb_root.iter() if _local(e.tag) == "sheet"), None)
        if sheet_el is None:
            raise _Bad("Excel 文件里没有工作表。")

        shared = _read_shared_strings(read)
        target = _sheet_target(sheet_el, read)
        path = _resolve_sheet_path(target, names, lower)
        try:
            rows = _read_sheet_rows(read, path, shared)
        except KeyError:
            raise _Bad("Excel 文件里找不到第一个工作表的内容。")

    return rows, date1904


# ------------------------------------------------------------------ 表头与逐行解析
def _map_headers(row) -> dict:
    mapping = {}
    for i, cell in enumerate(row):
        key = _norm_header(cell)
        if not key:
            continue
        col = _ALIAS_INDEX.get(key)
        if col and col not in mapping:
            mapping[col] = i
    return mapping


def _locate_header(rows):
    """找表头行：前 8 个非空行里，能映射出最多标准列的那一行。"""
    best = None
    seen = 0
    for idx, row in enumerate(rows):
        if _is_empty_row(row):
            continue
        seen += 1
        mapping = _map_headers(row)
        score = len(mapping)
        if best is None or score > best[0]:
            best = (score, idx, row, mapping)
        if score >= 3 or seen >= 8:
            break
    if best is None:
        return None, [], {}
    _, idx, row, mapping = best
    headers = [_clean(c) for c in row]
    while headers and headers[-1] == "":
        headers.pop()
    return idx, headers, mapping


def _label(line_no: int, appt_id: str) -> str:
    base = "第 %d 行" % line_no
    return base + ("（%s）" % appt_id if appt_id else "")


def _parse_grid(raw_rows, projects, date1904: bool) -> dict:
    errors = []
    header_idx, headers, mapping = _locate_header(raw_rows)
    out = {
        "ok": False,
        "errors": errors,
        "headers": headers,
        "week_start": None,
        "weeks": [],
        "rows": [],
        "count": 0,
    }
    if header_idx is None:
        errors.append("文件是空的，没有表头行；表头应包含 预约编号、日期、开始时间、项目 等列。")
        return out

    missing = [c for c in _REQUIRED_HEADERS if c not in mapping]
    if missing:
        shown = "、".join(h for h in headers if h) or "（空）"
        errors.append(
            "表头缺少必需列：%s。当前表头：%s。"
            " 可用的列名见 web/README.md 或 数据/S01/预约明细.csv。" % ("、".join(missing), shown)
        )
        return out

    # 先把所有显式预约编号收进“已占用”，自动编号时避开它们
    explicit_ids = set()
    for row in raw_rows[header_idx + 1:]:
        if _is_empty_row(row):
            continue
        pid = _clean(_cell(row, mapping, "预约编号"))
        if pid:
            explicit_ids.add(pid)

    parsed = []
    weeks = set()
    week_anchor = None

    for pos, row in enumerate(raw_rows[header_idx + 1:]):
        line_no = header_idx + 2 + pos
        if _is_empty_row(row):
            continue

        raw_id = _clean(_cell(row, mapping, "预约编号"))
        label = _label(line_no, raw_id)
        bad = False

        date_s = None
        try:
            d = _parse_date(_cell(row, mapping, "日期"), date1904)
            date_s = d.isoformat()
        except _Bad as ex:
            _add_error(errors, "%s：日期无法识别（%s）。" % (label, ex))
            bad = True
            d = None

        if d is not None:
            monday = d - dt.timedelta(days=d.weekday())
            weeks.add(monday)
            if d.weekday() == 6:
                _add_error(
                    errors,
                    "%s：日期 %s 是周日，预约只能排在周一到周六。" % (label, date_s),
                )
                bad = True
            elif week_anchor is None:
                week_anchor = monday
            elif monday != week_anchor:
                _add_error(
                    errors,
                    "%s：日期 %s 属于 %s 那一周，与本周（周一 %s）不一致；"
                    "一次只能导入同一周（周一到周六）的预约。"
                    % (label, date_s, monday.isoformat(), week_anchor.isoformat()),
                )
                bad = True

        time_s = None
        try:
            time_s = _parse_time(_cell(row, mapping, "开始时间"))
        except _Bad as ex:
            _add_error(errors, "%s：开始时间无法识别（%s）。" % (label, ex))
            bad = True

        proj = _zh_value(_clean(_cell(row, mapping, "项目")))
        info = _project_info(projects, proj)
        if not proj:
            _add_error(
                errors,
                "%s：缺少项目（表里没填，也无法从项目口径推断）。" % label,
            )
            bad = True

        dur = _parse_duration(_cell(row, mapping, "预计时长分钟"))
        dur_src = "导入表"
        if dur is None:
            dur = info.get("dur")
            dur_src = "按项目口径补"     # D1 例外：顾客只说时间点，时长按项目标准时长补，并标出来
        if dur is None:
            _add_error(
                errors,
                "%s：缺少预计时长分钟%s。"
                % (label, "，项目口径里也没有「%s」的时长" % proj if proj else ""),
            )
            bad = True

        role = _zh_value(_clean(_cell(row, mapping, "所需岗位"))) or info.get("role", "")
        if not role:
            _add_error(
                errors,
                "%s：缺少所需岗位%s。"
                % (label, "，项目口径里也没有「%s」的岗位" % proj if proj else ""),
            )
            bad = True

        room = _zh_value(_clean(_cell(row, mapping, "所需工位"))) or info.get("room", "")
        if not room:
            _add_error(
                errors,
                "%s：缺少所需工位%s。"
                % (label, "，项目口径里也没有「%s」的工位" % proj if proj else ""),
            )
            bad = True

        reg = ""
        if date_s and time_s:
            try:
                reg = _parse_reg(
                    _cell(row, mapping, "登记时间"), date_s, time_s, date1904
                )
            except _Bad as ex:
                _add_error(errors, "%s：登记时间无法识别（%s）。" % (label, ex))
                bad = True

        if bad:
            continue

        parsed.append(
            {
                "预约编号": raw_id,
                "日期": date_s,
                "开始时间": time_s,
                "项目": proj,
                "预计时长分钟": dur,
                "所需岗位": role,
                "所需工位": room,
                "登记时间": reg,
                "顾客编号": _clean(_cell(row, mapping, "顾客编号")),
                "时长来源": dur_src,
                "_line": line_no,
                "_order": pos,
            }
        )

    # 重复编号检查 + 自动编号（A0001、A0002……避开已有编号）
    seen_ids = {}
    deduped = []
    for p in parsed:
        pid = p["预约编号"]
        if pid:
            if pid in seen_ids:
                _add_error(
                    errors,
                    "%s：预约编号 %s 与第 %d 行重复。"
                    % (_label(p["_line"], pid), pid, seen_ids[pid]),
                )
                continue
            seen_ids[pid] = p["_line"]
        deduped.append(p)

    taken = set(explicit_ids) | set(seen_ids)
    counter = 1
    for p in deduped:
        if p["预约编号"]:
            continue
        while True:
            cand = "A%04d" % counter
            counter += 1
            if cand not in taken:
                break
        p["预约编号"] = cand
        taken.add(cand)

    if not deduped and not errors:
        _add_error(errors, "表头下面没有预约数据（只有表头，没有内容行）。")

    ok = not errors
    out["ok"] = ok
    if ok:
        deduped.sort(key=lambda r: (r["日期"], r["开始时间"], r["_order"]))
        out["rows"] = [dict({k: r[k] for k in COLUMNS}, 时长来源=r.get("时长来源", "导入表")) for r in deduped]
        out["count"] = len(out["rows"])

    out["weeks"] = sorted(w.isoformat() for w in weeks)
    if week_anchor is not None:
        out["week_start"] = week_anchor.isoformat()
    elif out["weeks"]:
        out["week_start"] = out["weeks"][0]
    return out


# ------------------------------------------------------------------ 对外入口
def _guess_format(data: bytes, filename) -> str:
    name = (filename or "").lower()
    if data[:4] == b"PK\x03\x04" or name.endswith((".xlsx", ".xlsm")):
        return "xlsx"
    if data[:4] == b"\xd0\xcf\x11\xe0":
        return "xls"
    return "csv"


def parse_file(data: bytes, filename: str, projects: dict | None = None) -> dict:
    """解析一张（一周的）预约表，返回标准 9 列数据与错误说明。

    参数：
        data     — 文件原始字节
        filename — 原始文件名，用来判断 csv / xlsx
        projects — 项目口径 {项目名: {"dur":60,"role":"听力师","room":"测听室"}}，
                   用来补全缺失的项目、时长、岗位、工位；可为 None。

    返回见模块文档。ok=False 时 rows 为空列表，errors 里是中文原因。
    """
    errors = []
    fmt = _guess_format(data, filename)
    out = {
        "ok": False,
        "errors": errors,
        "format": fmt if fmt in ("csv", "xlsx") else "",
        "headers": [],
        "week_start": None,
        "weeks": [],
        "rows": [],
        "count": 0,
    }

    if fmt == "xls":
        errors.append("暂不支持旧版 .xls，请在 Excel/WPS 里另存为 .xlsx 或 .csv 后再导入。")
        return out
    if not data:
        errors.append("文件是空的，请重新选择文件。")
        return out

    try:
        if fmt == "xlsx":
            raw_rows, date1904 = _read_xlsx(data)
        else:
            text = _decode_text(data)
            raw_rows = _read_csv_rows(text)
            date1904 = False
    except _Bad as ex:
        errors.append(str(ex))
        return out
    except (zipfile.BadZipFile, ET.ParseError) as ex:
        errors.append("文件解析失败：%s" % ex)
        return out

    parsed = _parse_grid(raw_rows, projects, date1904)
    out.update(parsed)
    out["format"] = fmt
    return out


if __name__ == "__main__":  # 手工调试：python3 web/importer.py 文件.csv
    import sys

    if len(sys.argv) < 2:
        print("用法：python3 web/importer.py <预约表.csv|预约表.xlsx>")
        sys.exit(1)
    path = sys.argv[1]
    with open(path, "rb") as fh:
        result = parse_file(fh.read(), path)
    import json

    print(json.dumps(result, ensure_ascii=False, indent=2))

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""web/importer.py 的离线单元测试（只用标准库，不读写 数据/ 和 结果/）。"""

import importlib.util
import io
import unittest
import zipfile
from datetime import date
from pathlib import Path
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "web_importer", ROOT / "web" / "importer.py"
)
importer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(importer)

parse_file = importer.parse_file
COLUMNS = importer.COLUMNS

HEADER = "预约编号,日期,开始时间,项目,预计时长分钟,所需岗位,所需工位,登记时间,顾客编号"
PROJECTS = {"复测": {"dur": 30, "role": "听力师", "room": "测听室"}}


def csv_bytes(text, encoding="utf-8-sig"):
    return text.encode(encoding)


# ------------------------------------------------------------------ XLSX 构造
def _col_letter(idx):
    """0 -> A, 25 -> Z, 26 -> AA。"""
    s = ""
    idx += 1
    while idx:
        idx, rem = divmod(idx - 1, 26)
        s = chr(65 + rem) + s
    return s


def _cell_xml(ref, cell):
    kind, value = cell
    if kind == "s":
        return '<c r="%s" t="s"><v>%d</v></c>' % (ref, value)
    if kind == "n":
        return '<c r="%s"><v>%s</v></c>' % (ref, value)
    if kind == "inline":
        return '<c r="%s" t="inlineStr"><is><t>%s</t></is></c>' % (
            ref,
            escape(str(value)),
        )
    raise ValueError("未知单元格类型：%r" % (kind,))


def _excel_serial(d):
    """1900 日期系统的序列号（Excel 把它显示成日期）。"""
    return (d - date(1899, 12, 30)).days


def build_xlsx(rows, shared):
    """手工拼一个最小可用的 .xlsx（zip 包）。

    rows  — 二维数组，单元格是 ("s", shared索引) / ("n", 数字) / ("inline", 文本)
    shared — sharedStrings 文本列表
    """
    sheet_rows = []
    for r_i, row in enumerate(rows, start=1):
        cells = "".join(
            _cell_xml("%s%d" % (_col_letter(c_i), r_i), cell)
            for c_i, cell in enumerate(row)
        )
        sheet_rows.append('<row r="%d">%s</row>' % (r_i, cells))

    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        "<sheetData>%s</sheetData></worksheet>" % "".join(sheet_rows)
    )
    shared_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
        ' count="%d" uniqueCount="%d">%s</sst>'
        % (
            len(shared),
            len(shared),
            "".join("<si><t>%s</t></si>" % escape(s) for s in shared),
        )
    )
    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
        ' xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="预约" sheetId="1" r:id="rId1"/></sheets></workbook>'
    )
    workbook_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1"'
        ' Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet"'
        ' Target="worksheets/sheet1.xml"/></Relationships>'
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1"'
        ' Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument"'
        ' Target="xl/workbook.xml"/></Relationships>'
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels"'
        ' ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml"'
        ' ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml"'
        ' ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/sharedStrings.xml"'
        ' ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
        "</Types>"
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("xl/workbook.xml", workbook_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", workbook_rels)
        zf.writestr("xl/sharedStrings.xml", shared_xml)
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)
    return buf.getvalue()


# ------------------------------------------------------------------ 测试
class CsvTests(unittest.TestCase):
    def test_standard_9_columns(self):
        text = (
            HEADER
            + "\n"
            + "A0002,2026/9/14,10:40,验配,90,验配师,测听室,2026-09-07 11:50,C021\n"
            + "A0001,2026年9月14日,9:30,听力评估,60,听力师,测听室,2026-09-07 09:30,C001\n"
        )
        res = parse_file(csv_bytes(text), "预约明细.csv")

        self.assertTrue(res["ok"], res["errors"])
        self.assertEqual(res["format"], "csv")
        self.assertEqual(res["count"], 2)
        self.assertEqual(res["headers"], COLUMNS)
        self.assertEqual(res["week_start"], "2026-09-14")
        self.assertEqual(res["weeks"], ["2026-09-14"])

        # 按日期、开始时间排序，9:30 在 10:40 前面
        first, second = res["rows"]
        self.assertEqual(first["预约编号"], "A0001")
        self.assertEqual(first["日期"], "2026-09-14")
        self.assertEqual(first["开始时间"], "09:30")
        self.assertEqual(first["预计时长分钟"], 60)
        self.assertEqual(first["登记时间"], "2026-09-07 09:30")
        self.assertEqual(second["开始时间"], "10:40")

    def test_simplified_headers_fill_from_projects_and_gbk(self):
        text = (
            "日期,时间,项目,顾客\n"
            "2026-09-15,9点30,复测,C034\n"
        )
        res = parse_file(csv_bytes(text, "gbk"), "简化预约.csv", PROJECTS)

        self.assertTrue(res["ok"], res["errors"])
        self.assertEqual(res["count"], 1)
        row = res["rows"][0]
        self.assertEqual(row["预约编号"], "A0001")  # 自动生成
        self.assertEqual(row["日期"], "2026-09-15")
        self.assertEqual(row["开始时间"], "09:30")
        self.assertEqual(row["预计时长分钟"], 30)  # 项目口径补
        self.assertEqual(row["所需岗位"], "听力师")
        self.assertEqual(row["所需工位"], "测听室")
        self.assertEqual(row["登记时间"], "2026-09-15 09:30")  # 日期+开始时间补
        self.assertEqual(row["顾客编号"], "C034")

    def test_tab_delimited(self):
        text = "日期\t开始\t项目\t时长\t岗位\t工位\n" "2026-09-16\t14:00\t验配\t90\t验配师\t测听室\n"
        res = parse_file(csv_bytes(text), "预约.tsv")
        self.assertTrue(res["ok"], res["errors"])
        self.assertEqual(res["rows"][0]["日期"], "2026-09-16")
        self.assertEqual(res["rows"][0]["开始时间"], "14:00")

    def test_time_formats(self):
        text = (
            HEADER
            + "\n"
            + "A0001,2026-09-16,9:30,复测,30,听力师,测听室,,C001\n"
            + "A0002,2026-09-16,09:30,复测,30,听力师,测听室,,C002\n"
            + "A0003,2026-09-16,9点30,复测,30,听力师,测听室,,C003\n"
            + "A0004,2026-09-16,9.30,复测,30,听力师,测听室,,C004\n"
            + "A0005,2026-09-16,下午2:00,复测,30,听力师,测听室,,C005\n"
        )
        res = parse_file(csv_bytes(text), "时间格式.csv")
        self.assertTrue(res["ok"], res["errors"])
        self.assertEqual(
            [r["开始时间"] for r in res["rows"]],
            ["09:30", "09:30", "09:30", "09:30", "14:00"],
        )

    def test_auto_id_avoids_existing(self):
        text = (
            HEADER
            + "\n"
            + "A0001,2026-09-14,09:30,听力评估,60,听力师,测听室,2026-09-07 09:30,C001\n"
            + ",2026-09-14,11:00,复测,30,听力师,测听室,,C002\n"
        )
        res = parse_file(csv_bytes(text), "预约.csv")
        self.assertTrue(res["ok"], res["errors"])
        self.assertEqual([r["预约编号"] for r in res["rows"]], ["A0001", "A0002"])
        self.assertEqual(res["rows"][1]["登记时间"], "2026-09-14 11:00")


class ErrorTests(unittest.TestCase):
    def test_cross_week_reports_line(self):
        text = (
            HEADER
            + "\n"
            + "A0001,2026-09-14,09:30,听力评估,60,听力师,测听室,2026-09-07 09:30,C001\n"
            + "A0002,2026-09-21,09:30,听力评估,60,听力师,测听室,2026-09-07 09:30,C002\n"
        )
        res = parse_file(csv_bytes(text), "跨周.csv")
        joined = "\n".join(res["errors"])

        self.assertFalse(res["ok"])
        self.assertEqual(res["rows"], [])
        self.assertEqual(res["count"], 0)
        self.assertIn("第 3 行", joined)
        self.assertIn("2026-09-21", joined)
        self.assertIn("2026-09-14", joined)
        self.assertEqual(res["weeks"], ["2026-09-14", "2026-09-21"])

    def test_sunday_rejected(self):
        text = (
            HEADER
            + "\n"
            + "A0001,2026-09-20,09:30,听力评估,60,听力师,测听室,2026-09-07 09:30,C001\n"
        )
        res = parse_file(csv_bytes(text), "周日.csv")
        self.assertFalse(res["ok"])
        self.assertIn("周日", "\n".join(res["errors"]))

    def test_missing_project(self):
        text = (
            HEADER
            + "\n"
            + "A0001,2026-09-14,09:30,,60,听力师,测听室,2026-09-07 09:30,C001\n"
        )
        res = parse_file(csv_bytes(text), "缺项目.csv")
        joined = "\n".join(res["errors"])

        self.assertFalse(res["ok"])
        self.assertEqual(res["rows"], [])
        self.assertIn("缺少项目", joined)
        self.assertIn("第 2 行", joined)

    def test_missing_required_header(self):
        text = "姓名,电话\n张三,13800000000\n"
        res = parse_file(csv_bytes(text), "错误表头.csv")
        self.assertFalse(res["ok"])
        self.assertEqual(res["headers"], ["姓名", "电话"])
        self.assertIn("表头缺少必需列", "\n".join(res["errors"]))

    def test_empty_file(self):
        res = parse_file(b"", "空.csv")
        self.assertFalse(res["ok"])
        self.assertTrue(res["errors"])
        self.assertEqual(res["rows"], [])

    def test_header_only_file(self):
        res = parse_file(csv_bytes(HEADER + "\n\n"), "只有表头.csv")
        self.assertFalse(res["ok"])
        self.assertIn("没有预约数据", "\n".join(res["errors"]))
        self.assertEqual(res["headers"], COLUMNS)
        self.assertEqual(res["week_start"], None)
        self.assertEqual(res["weeks"], [])


class XlsxTests(unittest.TestCase):
    def test_minimal_xlsx_with_shared_strings_and_serial_date(self):
        appt_day = date(2026, 9, 15)
        reg_day = date(2026, 9, 7)
        shared = list(COLUMNS) + ["复测", "听力师", "测听室"]
        rows = [
            [("s", i) for i in range(len(COLUMNS))],
            [
                ("inline", "X0001"),
                ("n", _excel_serial(appt_day)),               # 数字日期
                ("n", round((9 * 60 + 30) / 1440.0, 10)),     # Excel 小数时间 09:30
                ("s", shared.index("复测")),
                ("n", 30),
                ("s", shared.index("听力师")),
                ("s", shared.index("测听室")),
                ("n", _excel_serial(reg_day) + 10 / 24.0),    # 数字日期时间
                ("inline", "C034"),
            ],
        ]

        data = build_xlsx(rows, shared)
        res = parse_file(data, "预约.xlsx")

        self.assertTrue(res["ok"], res["errors"])
        self.assertEqual(res["format"], "xlsx")
        self.assertEqual(res["count"], 1)
        self.assertEqual(res["headers"], COLUMNS)
        self.assertEqual(res["week_start"], "2026-09-14")
        row = res["rows"][0]
        self.assertEqual(row["预约编号"], "X0001")
        self.assertEqual(row["日期"], "2026-09-15")
        self.assertEqual(row["开始时间"], "09:30")
        self.assertEqual(row["项目"], "复测")
        self.assertEqual(row["预计时长分钟"], 30)
        self.assertEqual(row["所需岗位"], "听力师")
        self.assertEqual(row["所需工位"], "测听室")
        self.assertEqual(row["登记时间"], "2026-09-07 10:00")
        self.assertEqual(row["顾客编号"], "C034")

    def test_bad_xlsx_bytes(self):
        res = parse_file(b"not a zip", "假的.xlsx")
        self.assertFalse(res["ok"])
        self.assertIn("xlsx", "\n".join(res["errors"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)

"""The workbook written by hand (SHEETTAILOR.md 功能 4): Excel must open it without repairing it.

openpyxl and LibreOffice are only used to check the result, where they happen to be installed;
neither is a requirement of the engine.
"""
import io
import posixpath
import re
import shutil
import subprocess
import zipfile
from xml.etree import ElementTree as ET

import pytest

from pdftailor_engine.service import EngineError
from pdftailor_engine.sheet import api, xlsxout
from pdftailor_engine.sheet.model import SheetCell, SheetTable
from pdftailor_engine.sheet.normalize import normalize

NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}


def table(rows, header=1, roles=None, title="", meta=None, merges=(), roc="keep"):
    covered = {(r + a, c + b) for r, c, rs, cs in merges for a in range(rs) for b in range(cs) if a or b}
    spans = {(r, c): (rs, cs) for r, c, rs, cs in merges}
    cells = [SheetCell(r, c, *spans.get((r, c), (1, 1)), raw=v) for r, row in enumerate(rows)
             for c, v in enumerate(row) if (r, c) not in covered]
    roles = roles or ["header"] * header + ["data"] * (len(rows) - header)
    t = SheetTable(rows=len(rows), cols=len(rows[0]), header_rows=header, row_roles=roles, cells=cells,
                   title=title, meta=meta or [])
    return normalize(t, roc)


def sales(**kw):
    rows = [["編號", "客戶", "日期", "金額", "比例", "單價", "備註"],
            ["00123", "大同<公司> & \"行\"", "2019/5/7", "(1,234)", "5%", "1.50", "########"],
            ["00124", "=1+1", "113/05/08", "△2,500", "12.5%", "2.25", "第一行\n第二行"],
            ["1234567890123456789", "", "", "76,500", "6%", "3", "_x000D_"]]
    return table(rows, **kw)


def parts(data: bytes) -> dict:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        assert z.testzip() is None
        return {n: ET.fromstring(z.read(n)) for n in z.namelist()}


def cells(sheet) -> dict:
    """reference -> (type, shown value, style)"""
    out = {}
    for c in sheet.iterfind("m:sheetData/m:row/m:c", NS):
        v = c.findtext("m:v", None, NS) if c.get("t") != "inlineStr" else c.findtext("m:is/m:t", "", NS)
        out[c.get("r")] = (c.get("t") or "n", v, int(c.get("s", 0)))
    return out


def format_of(book: dict, style: int) -> str:
    styles = book["xl/styles.xml"]
    number = int(styles.findall("m:cellXfs/m:xf", NS)[style].get("numFmtId"))
    custom = {int(f.get("numFmtId")): f.get("formatCode") for f in styles.iterfind("m:numFmts/m:numFmt", NS)}
    return custom.get(number) or {0: "General", 3: "#,##0", 4: "#,##0.00", 9: "0%", 10: "0.00%", 49: "@"}[number]


def box(ref: str):
    a, b = ref.split(":")
    def at(s):
        letters, digits = re.fullmatch(r"([A-Z]+)(\d+)", s).groups()
        col = 0
        for ch in letters:
            col = col * 26 + ord(ch) - 64
        return int(digits), col
    return at(a), at(b)


def check_structure(data: bytes) -> dict:
    """What Excel repairs a workbook for, as far as this writer could get it wrong."""
    book = parts(data)
    types = book["[Content_Types].xml"]
    declared = {o.get("PartName").lstrip("/") for o in types if o.get("PartName")}
    for name in book:
        assert name in declared or name.endswith(".rels") or name == "[Content_Types].xml", name
    assert declared <= set(book)
    for name, xml in book.items():
        if not name.endswith(".rels"):
            continue
        base = posixpath.dirname(posixpath.dirname(name))
        for rel in xml:
            assert posixpath.normpath(posixpath.join(base, rel.get("Target"))) in book, rel.get("Target")
    styles = book["xl/styles.xml"]
    for group in styles:
        assert int(group.get("count")) == len(group), group.tag
    order = ["dimension", "sheetViews", "sheetFormatPr", "cols", "sheetData", "mergeCells", "pageMargins",
             "ignoredErrors", "drawing"]
    count = len(styles.findall("m:cellXfs/m:xf", NS))
    for name, xml in book.items():
        if not name.startswith("xl/worksheets/sheet"):
            continue
        tags = [e.tag.split("}")[1] for e in xml]
        assert tags == [t for t in order if t in tags], tags
        rows = [int(r.get("r")) for r in xml.iterfind("m:sheetData/m:row", NS)]
        assert rows == sorted(set(rows))
        for row in xml.iterfind("m:sheetData/m:row", NS):
            cols = [box(f"{c.get('r')}:{c.get('r')}")[0] for c in row]
            assert cols == sorted(set(cols)) and all(r == int(row.get("r")) for r, _c in cols)
            assert all(int(c.get("s", 0)) < count for c in row)
        taken = set()
        merged = xml.findall("m:mergeCells/m:mergeCell", NS)
        for m in merged:
            (r0, c0), (r1, c1) = box(m.get("ref"))
            area = {(r, c) for r in range(r0, r1 + 1) for c in range(c0, c1 + 1)}
            assert r1 >= r0 and c1 >= c0 and len(area) > 1 and not area & taken, m.get("ref")
            taken |= area
        if merged:
            assert int(xml.find("m:mergeCells", NS).get("count")) == len(merged)
    return book


def test_cells_keep_their_type():
    book = check_structure(xlsxout.package([sales()]))
    got = cells(book["xl/worksheets/sheet1.xml"])
    assert got["A2"][:2] == ("inlineStr", "00123") and format_of(book, got["A2"][2]) == "@"
    assert got["A4"][:2] == ("inlineStr", "1234567890123456789")
    assert got["B2"][1] == "大同<公司> & \"行\""
    assert got["B3"][:2] == ("inlineStr", "=1+1")  # text, never a formula
    assert got["C2"][:2] == ("n", "43592") and format_of(book, got["C2"][2]) == r"yyyy\/mm\/dd"
    assert got["C3"][:2] == ("inlineStr", "113/05/08")  # a ROC date that is kept
    assert got["D2"][:2] == ("n", "-1234") and format_of(book, got["D2"][2]) == "#,##0"
    assert got["E2"][:2] == ("n", "0.05") and format_of(book, got["E2"][2]) == "0%"
    assert got["E3"][:2] == ("n", "0.125") and format_of(book, got["E3"][2]) == "0.0%"
    assert float(got["F2"][1]) == 1.5 and format_of(book, got["F2"][2]) == "#,##0.00"
    assert got["G2"][:2] == ("inlineStr", "########")
    assert got["G3"][1] == "第一行\n第二行"
    assert got["G4"][1] == "_x005F_x000D_"
    assert not book["xl/worksheets/sheet1.xml"].findall(".//m:f", NS)


def test_roc_dates_become_dates_when_asked():
    book = parts(xlsxout.package([sales(roc="ad")]))
    got = cells(book["xl/worksheets/sheet1.xml"])
    assert got["C3"][:2] == ("n", "45420")  # 2024/05/08


def test_title_and_notes_stand_above_the_table_and_month_stays_text():
    meta = [{"key": "部門", "value": "行銷一部"}, {"key": "結算月份", "value": "2019.1"}, {"key": "", "value": "附註"}]
    book = check_structure(xlsxout.package([sales(title="銷售提成結算清單", meta=meta)]))
    sheet = book["xl/worksheets/sheet1.xml"]
    got = cells(sheet)
    assert [got[r][1] for r in ("A1", "A2", "A3", "A4")] == ["銷售提成結算清單", "部門：行銷一部", "結算月份：2019.1", "附註"]
    assert "A5" not in got and got["A6"][1] == "編號"
    assert [m.get("ref") for m in sheet.iterfind("m:mergeCells/m:mergeCell", NS)] == ["A1:G1"]
    assert book["xl/workbook.xml"].find("m:sheets/m:sheet", NS).get("name") == "銷售提成結算清單"


def test_merged_cells_and_ignored_rows():
    rows = [["項目", "上半年", "", "下半年", ""], ["", "收入", "支出", "收入", "支出"], ["略", "略", "略", "略", "略"],
            ["北區", "1,000", "800", "1,100", "900"], ["備註", "", "", "", ""]]
    t = table(rows, roles=["header", "header", "ignore", "data", "data"],
              merges=[(0, 0, 2, 1), (0, 1, 1, 2), (0, 3, 1, 2), (4, 0, 1, 5)])
    book = check_structure(xlsxout.package([t]))
    sheet = book["xl/worksheets/sheet1.xml"]
    assert sorted(m.get("ref") for m in sheet.iterfind("m:mergeCells/m:mergeCell", NS)) == [
        "A1:A2", "A4:E4", "B1:C1", "D1:E1"]
    got = cells(sheet)
    assert got["A3"][1] == "北區" and "略" not in [v for _t, v, _s in got.values()]
    # every place of the table carries a frame, also under the merged cells
    assert {f"{c}{r}" for c in "ABCDE" for r in range(1, 5)} <= set(got)


def test_a_merged_cell_over_an_ignored_row_shrinks():
    t = table([["a", "b"], ["c", "d"], ["", "e"], ["", "f"]], roles=["header", "data", "ignore", "data"],
              merges=[(1, 0, 3, 1)])
    book = check_structure(xlsxout.package([t]))
    assert [m.get("ref") for m in book["xl/worksheets/sheet1.xml"].iterfind("m:mergeCells/m:mergeCell", NS)] == ["A2:A3"]


def test_overlapping_cells_never_make_overlapping_merges():
    t = table([["a", "b", "c"], ["d", "e", "f"]])
    t.cells[0].cs = 3  # covers b and c, which are still there
    t.cells[1].rs = 2
    check_structure(xlsxout.package([t]))


def test_several_tables_are_several_sheets_with_usable_names():
    long = "甲/乙[丙]:丁?*\\" + "戊" * 40
    tables = [sales(title=long), sales(title=long), sales(title="History"), sales(), sales(title="'引號'")]
    book = check_structure(xlsxout.package(tables))
    names = [s.get("name") for s in book["xl/workbook.xml"].iterfind("m:sheets/m:sheet", NS)]
    assert len(names) == 5 == len({n.lower() for n in names})
    assert all(0 < len(n) <= 31 and not set(n) & set("\\/?*[]:") and n[0] != "'" and n[-1] != "'" for n in names)
    assert names[3] == "表格4" and names[2] == "History(2)"


def test_odd_content_still_gives_a_sound_file():
    t = table([["\x00\x0b控制", "x" * 40000], ["1899/12/31", "9" * 15]], header=0)
    book = check_structure(xlsxout.package([t]))
    got = cells(book["xl/worksheets/sheet1.xml"])
    assert got["A1"][1] == "控制" and len(got["B1"][1]) == 32767
    assert got["A2"][:2] == ("inlineStr", "1899/12/31")
    empty = table([["a"], ["b"]], roles=["ignore", "ignore"])
    check_structure(xlsxout.package([empty]))


def test_a_file_in_use_is_reported_and_nothing_is_left_behind(tmp_path, monkeypatch):
    out = tmp_path / "a.xlsx"
    out.write_bytes(b"old")

    def busy(*_a):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(xlsxout.os, "replace", busy)
    with pytest.raises(EngineError, match="無法寫入檔案"):
        api.table_export([sales().to_json()], "xlsx", str(out))
    assert out.read_bytes() == b"old" and [p.name for p in tmp_path.iterdir()] == ["a.xlsx"]


def test_a_missing_folder_is_reported(tmp_path):
    with pytest.raises(EngineError, match="無法寫入檔案"):
        api.table_export([sales().to_json()], "xlsx", str(tmp_path / "no" / "a.xlsx"))


def test_long_text_in_a_merged_cell_wraps_and_a_long_title_spills():
    t = table([["a", "b"], ["很長的備註" * 20, ""]], merges=[(1, 0, 1, 2)], title="很長的標題" * 6)
    book = check_structure(xlsxout.package([t]))
    sheet = book["xl/worksheets/sheet1.xml"]
    assert [m.get("ref") for m in sheet.iterfind("m:mergeCells/m:mergeCell", NS)] == ["A4:B4"]
    row = sheet.find("m:sheetData/m:row[@r='4']", NS)
    assert float(row.get("ht")) > 100
    style = book["xl/styles.xml"].findall("m:cellXfs/m:xf", NS)[int(row[0].get("s"))]
    assert style.find("m:alignment", NS).get("wrapText") == "1"


def full():
    meta = [{"key": "部門", "value": "行銷一部"}]
    merged = table([["組", "數", ""], ["甲", "1", "2"]], merges=[(0, 1, 1, 2)])
    return [sales(title="銷售清單", meta=meta), merged]


def test_openpyxl_reads_it(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    out = tmp_path / "a.xlsx"
    api.table_export([t.to_json() for t in full()], "xlsx", str(out))
    book = openpyxl.load_workbook(out)
    assert book.sheetnames == ["銷售清單", "表格2"]
    s = book["銷售清單"]
    assert s["A1"].value == "銷售清單" and s["A4"].value == "編號" and s["A4"].font.b
    assert s["D5"].value == -1234 and s["C5"].value.year == 2019 and s["E5"].number_format == "0%"
    assert s["A5"].value == "00123" and s["B6"].data_type == "s"
    assert "B1:C1" in [str(r) for r in book["表格2"].merged_cells.ranges]


@pytest.mark.skipif(not shutil.which("soffice"), reason="LibreOffice is not installed")
def test_libreoffice_opens_it(tmp_path):
    out = tmp_path / "a.xlsx"
    api.table_export([t.to_json() for t in full()], "xlsx", str(out))
    run = subprocess.run(["soffice", "--headless", f"-env:UserInstallation=file://{tmp_path}/profile",
                          "--convert-to", "csv:Text - txt - csv (StarCalc):44,34,76,1,,1033,false,true,true,false,false,-1",
                          "--outdir", str(tmp_path / "csv"), str(out)], capture_output=True, text=True, timeout=180)
    assert run.returncode == 0, run.stderr
    text = (tmp_path / "csv" / "a-銷售清單.csv").read_text(encoding="utf-8")
    assert "銷售清單" in text and "00123" in text and "2019/05/07" in text and "-1,234" in text and "12.5%" in text

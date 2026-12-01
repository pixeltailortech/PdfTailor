"""When a table can be charted, and the Excel chart written for it (SHEETTAILOR.md 功能 9)."""
import io
import shutil
import subprocess
import zipfile
from xml.etree import ElementTree as ET

import pytest

from pdftailor_engine.service import EngineError
from pdftailor_engine.sheet import api, chart, xlsxout

from test_sheet_xlsx import NS, cells, check_structure, table

C = "{http://schemas.openxmlformats.org/drawingml/2006/chart}"
D = "{http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing}"

HEAD = ["姓名", "銷售日期", "客戶", "數量", "銷售金額", "提成比例"]
ROWS = [HEAD,
        ["A", "2019/5/7", "廣東A", "255", "76,500", "5%"],
        ["B", "########", "浙江B", "300", "90,000", "5%"],
        ["C", "########", "上海C", "285", "85,500", "6%"],
        ["合計", "", "合計", "840", "252,000", ""]]
ROLES = ["header", "data", "data", "data", "total"]


def sales(**kw):
    return table([r[:] for r in ROWS], roles=ROLES, **kw)


def test_defaults_avoid_percentages_and_columns_with_missing_figures():
    o = chart.options(sales())
    assert o["enabled"] and not o["reason"]
    assert [x["col"] for x in o["labels"]] == [0, 1, 2]
    assert [(x["col"], x["percent"]) for x in o["values"]] == [(3, False), (4, False), (5, True)]
    assert o["defaults"] == {"type": "bar", "labelCol": 0, "valueCols": [3, 4]}
    assert {t["type"]: t["enabled"] for t in o["types"]} == {"bar": True, "line": True, "pie": False}
    assert o["types"][2]["reason"] == "圓餅圖只能選 1 個數值欄"


def test_choosing_a_column_with_lost_cells_says_so():
    o = chart.options(sales(), label_col=1)
    assert not o["enabled"] and o["fixable"] and o["reason"] == "銷售日期欄有 2 格原圖資料遺失"
    o = chart.options(sales(), label_col=2, value_cols=[4])
    assert o["enabled"] and {t["type"] for t in o["types"] if t["enabled"]} == {"bar", "line", "pie"}
    o = chart.options(sales(), value_cols=[])
    assert not o["enabled"] and o["fixable"] and o["reason"] == "請至少選一個數值欄"


def test_reasons_about_the_table_itself():
    only_words = table([["a", "b"], ["x", "y"], ["z", "w"]])
    assert chart.options(only_words)["reason"] == "沒有可作圖的數字欄"
    one = table([["a", "b"], ["x", "1"], ["合計", "1"]], roles=["header", "data", "total"])
    assert chart.options(one)["reason"] == "資料列太少"
    only_figures = table([["a", "b"], ["1", "2"], ["3", "4"]])
    assert chart.options(only_figures)["reason"] == "找不到分類或日期欄"
    two_heads = table([["a", "b"], ["c", "d"], ["x", "1"], ["y", "2"]], header=2)
    assert chart.options(two_heads)["reason"] == "表格結構太複雜，暫不支援"
    merged = table([["a", "b"], ["x", "1"], ["", "2"], ["z", "3"]], merges=[(1, 0, 2, 1)])
    o = chart.options(merged)
    assert o["reason"] == "表格結構太複雜，暫不支援" and not o["fixable"] and not o["types"]
    # a merged label in the total row is no obstacle
    tail = table([["a", "b", "c"], ["x", "甲", "1"], ["y", "乙", "2"], ["合計", "", "3"]],
                 roles=["header", "data", "data", "total"], merges=[(3, 0, 1, 2)])
    assert chart.options(tail)["enabled"]


def test_type_limits():
    rows = [["名", "值"]] + [[f"n{i}", str(i)] for i in range(31)]
    o = chart.options(table(rows))
    why = {t["type"]: t["reason"] for t in o["types"]}
    assert why["bar"] == "分類超過 30 個" and why["pie"] == "圓餅圖只能有 2～7 塊" and not why["line"]
    assert o["defaults"]["type"] == "line"
    two = table([["名", "值"], ["a", "1"], ["b", "-2"]])
    why = {t["type"]: t["reason"] for t in chart.options(two)["types"]}
    assert not why["bar"] and why["line"] == "標籤欄不是日期，且資料少於 3 列" and why["pie"] == "圓餅圖的數值必須全部大於 0"
    dated = table([["日期", "值"], ["2019/5/7", "1"], ["2019/5/8", "2"]])
    assert chart.options(dated)["defaults"]["type"] == "line"


def test_running_numbers_are_not_a_default_value():
    t = table([["序號", "姓名", "金額"], ["1", "甲", "10"], ["2", "乙", "20"]])
    assert chart.options(t)["defaults"]["valueCols"] == [2]


def test_doubtful_cells_are_counted_not_refused():
    t = sales()
    next(c for c in t.cells if (c.r, c.c) == (1, 4)).conf = 40
    o = api.table_chart_options(t.to_json(), 2, [4])
    assert o["enabled"] and o["unconfirmed"] == 1


def chart_of(data: bytes) -> ET.Element:
    return check_structure(data)["xl/charts/chart1.xml"]


def refs(root) -> list:
    return [f.text for f in root.iter(C + "f")]


def build(tables, **request):
    loaded = [api._load(t.to_json(), "keep") for t in tables]
    return xlsxout.package(loaded, api._chart(loaded, request))


def test_the_chart_points_at_the_cells_and_leaves_the_total_out():
    data = build([sales(title="銷售清單")], type="bar", labelCol=2, valueCols=[3, 4])
    root = chart_of(data)
    # title in row 1, an empty row, header in row 3, data in rows 4 to 6, total in row 7
    assert refs(root) == ["'銷售清單'!$D$3", "'銷售清單'!$C$4:$C$6", "'銷售清單'!$D$4:$D$6",
                          "'銷售清單'!$E$3", "'銷售清單'!$C$4:$C$6", "'銷售清單'!$E$4:$E$6"]
    assert root.find(f".//{C}barChart/{C}barDir").get("val") == "col"
    first = root.findall(f".//{C}ser")[0]
    assert [v.text for v in first.find(C + "val").iter(C + "v")] == ["255", "300", "285"]
    assert [v.text for v in first.find(C + "cat").iter(C + "v")] == ["廣東A", "浙江B", "上海C"]
    assert "銷售金額" in "".join(root.find(f".//{C}title").itertext())
    book = check_structure(data)
    sheet = book["xl/worksheets/sheet1.xml"]
    got = cells(sheet)
    assert got["D3"][1] == "數量" and got["C4"][1] == "廣東A" and got["D4"][1] == "255" and got["C7"][1] == "合計"
    anchor = book["xl/drawings/drawing1.xml"].find(D + "twoCellAnchor")
    assert int(anchor.findtext(f"{D}from/{D}row")) >= 8 - 1  # below the last row, with a gap
    assert int(anchor.findtext(f"{D}to/{D}col")) >= 6


def test_rows_broken_by_subtotals_and_dates_as_labels():
    t = table([["日期", "金額"], ["2019/5/7", "1"], ["小計", "1"], ["2019/5/8", "2"], ["2019/5/9", "3"]],
              roles=["header", "data", "subtotal", "data", "data"])
    root = chart_of(build([t], type="line", labelCol=0, valueCols=[1]))
    assert "('表格1'!$A$2,'表格1'!$A$4:$A$5)" in refs(root)
    assert root.find(f".//{C}lineChart") is not None
    cat = root.find(f".//{C}cat")
    assert cat.find(f"{C}numRef/{C}numCache/{C}formatCode").text == "yyyy/mm/dd"
    assert [v.text for v in cat.iter(C + "v")] == ["43592", "43593", "43594"]


def test_pie_and_which_sheet():
    second = sales(title="O'Neil 表")
    data = build([sales(), second], table=1, type="pie", labelCol=2, valueCols=[4])
    book = check_structure(data)
    assert "xl/worksheets/_rels/sheet2.xml.rels" in book and "xl/worksheets/_rels/sheet1.xml.rels" not in book
    root = book["xl/charts/chart1.xml"]
    assert root.find(f".//{C}pieChart") is not None and root.find(f".//{C}catAx") is None
    assert "'O''Neil 表'!$E$4:$E$6" in refs(root)


def test_a_percent_column_can_be_chosen():
    root = chart_of(build([sales()], type="bar", labelCol=2, valueCols=[5]))
    assert [v.text for v in root.find(f".//{C}val").iter(C + "v")] == ["0.05", "0.05", "0.06"]
    assert root.find(f".//{C}valAx/{C}numFmt").get("formatCode") == "0%"


def test_export_refuses_what_cannot_be_drawn(tmp_path):
    t = sales().to_json()
    out = str(tmp_path / "a.xlsx")
    for request, words in ((dict(labelCol=1, valueCols=[4]), "資料遺失"), (dict(type="pie", valueCols=[3, 4]), "圓餅圖"),
                           (dict(type="radar"), "不支援"), (dict(table=3), "不存在"), (dict(labelCol="x"), "參數")):
        with pytest.raises(EngineError, match=words):
            api.table_export([t], "xlsx", out, chart=request)
    with pytest.raises(EngineError, match="xlsx"):
        api.table_export([t], "csv", str(tmp_path / "a.csv"), chart={"type": "bar"})
    assert not list(tmp_path.iterdir())
    api.table_export([t], "xlsx", out, chart={"type": "bar", "labelCol": 2, "valueCols": [4]})
    with zipfile.ZipFile(out) as z:
        assert "xl/charts/chart1.xml" in z.namelist()


def test_openpyxl_reads_the_chart():
    openpyxl = pytest.importorskip("openpyxl")
    for kind, values in (("bar", [3, 4]), ("line", [4]), ("pie", [4])):
        data = build([sales()], type=kind, labelCol=2, valueCols=values)
        book = openpyxl.load_workbook(io.BytesIO(data))
        drawn = book.worksheets[0]._charts
        assert len(drawn) == 1 and type(drawn[0]).__name__.lower().startswith(kind)
        assert len(drawn[0].series) == len(values)


def test_libreoffice_opens_the_workbook_with_its_chart(tmp_path):
    office = shutil.which("soffice")
    if not office:
        pytest.skip("LibreOffice is not installed")
    path = tmp_path / "c.xlsx"
    path.write_bytes(build([sales()], type="bar", labelCol=2, valueCols=[3, 4]))
    subprocess.run([office, "--headless", "--convert-to", "ods", "--outdir", str(tmp_path), str(path)],
                   check=True, capture_output=True, timeout=120)
    with zipfile.ZipFile(tmp_path / "c.ods") as z:
        objects = [n for n in z.namelist() if n.startswith("Object") and n.endswith("content.xml")]
        assert objects and b"chart:bar" in z.read(objects[0])

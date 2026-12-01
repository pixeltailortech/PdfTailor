"""Every rule of SHEETTAILOR.md 3 (功能 2、3), plus the row structure and the text output."""
import re

import pytest

from pdftailor_engine.sheet import api, textout
from pdftailor_engine.sheet.model import SheetCell, SheetTable
from pdftailor_engine.sheet.normalize import normalize, parse, total_role
from pdftailor_engine.sheet.structure import Above, analyze


def table(rows, header=1, roles=None, conf=99.0):
    cells = [SheetCell(r, c, raw=v, conf=conf) for r, row in enumerate(rows) for c, v in enumerate(row)]
    roles = roles or ["header"] * header + ["data"] * (len(rows) - header)
    return SheetTable(rows=len(rows), cols=len(rows[0]), header_rows=header, row_roles=roles, cells=cells)


def column(values, head="金額", roc="keep"):
    t = normalize(table([[head]] + [[v] for v in values]), roc)
    return t.cells[1:], t.columns[0]


def one(value, head="金額", roc="keep"):
    return column([value], head, roc)[0][0]


@pytest.mark.parametrize("raw, value", [
    ("１２３", 123), ("1,234,567", 1234567), ("(1,234)", -1234), ("（1,234）", -1234), ("△1,234", -1234),
    ("▲1,234", -1234), ("-1,234", -1234), ("−1,234", -1234), ("NT$1,200", 1200), ("$1,200", 1200),
    ("1,200元", 1200), ("NT$ 50,000", 50000), ("-NT$ 1,550", -1550), ("￥20,000", 20000), ("¥ 3,000.00", 3000),
    ("¥ -", 0), ("￥ 一", 0), ("0", 0), ("12.50", 12.5), ("-0.5", -0.5),
])
def test_numbers(raw, value):
    c = one(raw)
    assert (c.kind, c.value, c.flags) == ("number", value, [])
    assert c.raw == raw  # the reading is never rewritten


def test_decimals_are_kept_as_written():
    c = one("1,100.00")
    assert c.text == "1100.00" and c.decimals == 2


@pytest.mark.parametrize("raw, value, text", [("5%", 0.05, "5%"), ("12.5%", 0.125, "12.5%"), ("０．５０％", 0.005, "0.50%"),
                                              ("(3%)", -0.03, "-3%")])
def test_percent(raw, value, text):
    c = one(raw)
    assert (c.kind, c.value, c.text) == ("percent", value, text)


@pytest.mark.parametrize("raw", ["1,23,456", "12,34", "1,2345"])
def test_bad_thousands_separators_stay_text_and_are_flagged(raw):
    c = one(raw)
    assert c.kind == "text" and c.text == raw and "low" in c.flags


def test_digits_with_a_space_are_not_joined():
    c = column(["100", "200", "300", "400", "12 345"])[0][-1]
    assert c.kind == "text" and c.flags == ["low"]


@pytest.mark.parametrize("raw", ["113/05/07", "113.5.7", "民國113年5月7日", "113年5月7日"])
def test_roc_date_kept_as_text_or_converted(raw):
    cells, col = column([raw], "日期")
    assert (cells[0].kind, cells[0].text, cells[0].flags) == ("text", raw, [])
    assert col["dateOrder"] == "roc"
    c = one(raw, "日期", roc="ad")
    assert (c.kind, c.value, c.text) == ("date", "2024-05-07", "2024/05/07")


def test_switching_the_roc_option_back_and_forth_loses_nothing():
    t = table([["日期"], ["113/05/07"]])
    for roc, text in (("ad", "2024/05/07"), ("keep", "113/05/07"), ("ad", "2024/05/07")):
        assert normalize(t, roc).cells[1].text == text


def test_western_dates():
    assert one("2019/5/7", "日期").value == "2019-05-07"
    assert one("2019年5月7日", "日期").value == "2019-05-07"


def test_day_or_month_first_is_decided_by_the_whole_column():
    cells, col = column(["5/7/2019", "25/7/2019"], "日期")
    assert col["dateOrder"] == "dmy" and [c.value for c in cells] == ["2019-07-05", "2019-07-25"]
    assert all(not c.flags for c in cells)
    cells, col = column(["5/7/2019", "5/25/2019"], "日期")
    assert col["dateOrder"] == "mdy" and cells[0].value == "2019-05-07" and not cells[0].flags


def test_undecidable_dates_are_month_first_and_flagged():
    cells, col = column(["5/7/2019", "5/8/2019"], "日期")
    assert col["dateOrder"] == "ambiguous"
    assert [c.value for c in cells] == ["2019-05-07", "2019-05-08"] and all(c.flags == ["ambiguous"] for c in cells)


def test_impossible_dates_are_not_invented():
    assert one("2019/2/30", "日期").kind == "text"
    assert parse("13/13/2019").kind == "text"


def test_leading_zeros_make_the_whole_column_text():
    cells, col = column(["00123", "456", "789"], "編號")
    assert col["kind"] == "text" and [(c.kind, c.text) for c in cells] == [("text", "00123"), ("text", "456"), ("text", "789")]


@pytest.mark.parametrize("head, values", [
    ("帳號", ["1234567890123456789", "9876"]), ("卡號", ["4111111111111111"]), ("身分證字號", ["123456789"]),
    ("聯絡電話", ["0912345678", "22345678"]), ("統一編號", ["12345678"]),
])
def test_identifiers_are_text(head, values):
    cells, col = column(values, head)
    assert col["kind"] == "text" and [c.text for c in cells] == values and all(c.kind == "text" for c in cells)


def test_more_than_fifteen_digits_is_text_in_any_column():
    c = one("1234567890123456")
    assert c.kind == "text" and c.value == "1234567890123456"


def test_notes_above_the_table_stay_text():
    t = table([["部門：", "行銷一部", "結算月份：", "2019.1"], ["姓名", "銷售金額", "數量", "備註"],
               ["A", "100", "1", "無"], ["B", "200", "2", "無"]])
    analyze(t)
    assert t.meta == [{"key": "部門", "value": "行銷一部"}, {"key": "結算月份", "value": "2019.1"}]
    assert t.rows == 3 and t.header_rows == 1


def test_column_types_ignore_header_and_total_rows():
    t = table([["項目", "金額"], ["甲", "1"], ["乙", "2"], ["丙", "3"], ["丁", "4"], ["戊", "l5O"], ["合計", "10"]],
              roles=["header", "data", "data", "data", "data", "data", "total"])
    normalize(t)
    assert [c["kind"] for c in t.columns] == ["text", "number"]
    bad = [c for c in t.cells if c.raw == "l5O"][0]
    assert bad.kind == "text" and bad.flags == ["low"]  # unparsed in a numeric column
    assert [c for c in t.cells if c.raw == "合計"][0].flags == []


def test_a_column_below_eighty_percent_numbers_is_text_and_unflagged():
    cells, col = column(["1", "2", "甲", "乙"])
    assert col["kind"] == "text" and all(not c.flags for c in cells)


@pytest.mark.parametrize("raw", ["########", "###", "＃＃＃＃", "# # # #"])
def test_hashes_are_lost_data(raw):
    t = table([["日期"], [raw]], conf=40.0)
    c = normalize(t).cells[1]
    assert (c.kind, c.text, c.value, c.flags) == ("lost", "########", None, ["lost"])
    c.flags.append("confirmed")  # confirming cannot bring the figure back
    assert "lost" in normalize(t).cells[1].flags


def test_low_confidence_is_flagged_and_confirm_or_edit_clears_it():
    t = table([["金額"], ["100"]], conf=79.9)
    c = normalize(t).cells[1]
    assert c.flags == ["low"]
    c.flags.append("confirmed")
    assert normalize(t).cells[1].flags == ["confirmed"]
    t = table([["金額"], ["l00"], ["2"], ["3"], ["4"], ["5"]], conf=50.0)
    c = normalize(t).cells[1]
    c.edit, c.flags = "100", ["edited"]
    c = normalize(t).cells[1]
    assert (c.value, c.raw, c.text, c.flags) == (100, "l00", "100", ["edited"])
    assert normalize(table([["金額"], ["100"]], conf=80.0)).cells[1].flags == []


@pytest.mark.parametrize("text, role", [("合計", "total"), ("總計：", "total"), ("小 計", "subtotal"), ("累計", "total"),
                                        ("Total", "total"), ("Sub total", "subtotal"), ("Grand Total", "total"),
                                        ("本表合計金額請依照公司規定辦理", None), ("合約", None)])
def test_total_words(text, role):
    assert total_role(text) == role


def test_structure_title_header_and_totals():
    t = table([["銷售清單", "", ""], ["品名", "數量", "金額"], ["甲", "1", "10"], ["小計", "1", "10"], ["總計", "1", "10"]])
    t.cells = [c for c in t.cells if not (c.r == 0 and c.c > 0)]
    t.cells[0].cs = 3
    analyze(t)
    assert t.title == "銷售清單" and t.rows == 4
    assert t.row_roles == ["header", "data", "subtotal", "total"]


def test_a_form_has_no_header_row():
    t = table([["項目名稱", "", "主責部門", ""], ["合約簽訂日期", "", "", ""], ["備註", "", "", ""]])
    analyze(t)
    assert t.header_rows == 0


def test_title_is_taken_from_the_lines_above_but_not_from_a_subtitle_or_form_line():
    t = table([["序號", "分數"], ["1", "20"], ["2", "16"]])
    t.bounds = [0, 300, 500, 120]
    above = [Above("績效考核表", 100, 80, 400, 140), Above("（考核週期）", 100, 150, 400, 185),
             Above("姓名： 部門：", 0, 220, 300, 250)]
    analyze(t, above, 24)
    assert t.title == "績效考核表"
    assert [m["value"] for m in t.meta] == ["（考核週期）", "姓名： 部門："]


# --------------------------------------------------------------------------- output
def sample():
    t = table([["品名", "金額", "比例", "日期", "編號"], ["=1+1", "(1,234)", "5%", "2019/5/7", "00123"],
               ["刪掉", "1", "1%", "2019/5/7", "00124"], ["合計", "-1,233", "", "", ""]],
              roles=["header", "data", "ignore", "total"])
    t.cells = [c for c in t.cells if not (c.r == 3 and c.c in (3, 4))]
    t.cells.append(SheetCell(3, 3, 1, 2, raw="a<b"))
    return normalize(t)


def test_tsv_has_clean_values_skips_ignored_rows_and_blocks_formulas():
    assert textout.tsv([sample()]).split("\r\n") == [
        "品名\t金額\t比例\t日期\t編號", "'=1+1\t-1234\t5%\t2019/05/07\t00123", "合計\t-1233\t\ta<b\t", ""]


def test_html_keeps_merges_and_types():
    h = textout.html([sample()])
    assert 'colspan="2"' in h and "a&lt;b" in h and "刪掉" not in h
    assert "<th" in h and "mso-number-format:\"\\@\"'>00123<" in h
    assert "yyyy\\/mm\\/dd\"'>2019/05/07<" in h and "0%\"'>5%<" in h


def test_html_merge_across_an_ignored_row_shrinks():
    t = table([["a", "b"], ["c", "d"], ["e", "f"]], header=0, roles=["data", "ignore", "data"])
    t.cells = [c for c in t.cells if c.c == 1] + [SheetCell(0, 0, 3, 1, raw="併")]
    h = textout.html([normalize(t)])
    assert 'rowspan="2"' in h and h.count("<tr>") == 2


def row_widths(h):
    """How many columns each row of the HTML fills, the way a spreadsheet lays it out."""
    widths = []
    for part in h.split("<table")[1:]:
        taken: set = set()
        for r, row in enumerate(re.findall(r"<tr>(.*?)</tr>", part)):
            c = 0
            for attrs in re.findall(r"<t[hd](?![a-z])([^>]*)>", row):
                while (r, c) in taken:
                    c += 1
                cs = int((re.findall(r'colspan="(\d+)"', attrs) or [1])[0])
                rs = int((re.findall(r'rowspan="(\d+)"', attrs) or [1])[0])
                taken |= {(r + i, c + j) for i in range(rs) for j in range(cs)}
                c += cs
            widths.append(1 + max(k for i, k in taken if i == r))
    return widths


@pytest.mark.parametrize("roles", [["header", "header", "data", "data"], ["header", "ignore", "data", "data"],
                                   ["ignore", "header", "data", "data"]])
def test_html_rows_with_merges_are_exactly_as_wide_as_the_table(roles):
    t = table([["a", "b", "c", "d", "e"]] * 4, roles=roles)
    merged = [(0, 0, 2, 1), (0, 1, 1, 2), (0, 3, 2, 2), (3, 0, 1, 5)]
    covered = {(r + i, c + j) for r, c, rs, cs in merged for i in range(rs) for j in range(cs)}
    t.cells = [x for x in t.cells if (x.r, x.c) not in covered]
    t.cells += [SheetCell(r, c, rs, cs, raw="併") for r, c, rs, cs in merged]
    h = textout.html([normalize(t)])
    shown = sum(1 for x in roles if x != "ignore")
    assert row_widths(h) == [5] * shown
    assert h.count(">併<") == sum(any(roles[r + i] != "ignore" for i in range(rs)) for r, _c, rs, _cs in merged)


def test_commands_round_trip(tmp_path):
    data = sample().to_json()
    again = api.table_normalize(data, "keep")["table"]
    assert again == data
    r = api.table_export([data], "tsv")
    assert r["tsv"].startswith("品名") and r["html"].startswith("<table")
    out = tmp_path / "a.csv"
    assert api.table_export([data, data], "csv", str(out)) == {"out": str(out)}
    raw = out.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf") and b"\r\n\r\n" in raw and b"\r\r" not in raw


def test_csv_quotes_commas_quotes_and_line_breaks():
    t = table([["a,b", 'c"d', "e\nf"]], header=0)
    assert textout.csv_text([normalize(t)]) == '"a,b","c""d","e\nf"\r\n'


@pytest.mark.parametrize("kwargs", [dict(fmt="ods", out="x.ods"), dict(fmt="xlsx"), dict(fmt="csv"), dict(fmt="tsv", mask={"types": []}),
                                    dict(fmt="tsv", chart={"type": "bar"}),
                                    dict(fmt="xlsx", out="x.xlsx", mode="zip"),
                                    dict(fmt="csv", out="x.csv", source_column=True)])
def test_export_refuses_what_it_cannot_do(kwargs):
    from pdftailor_engine.service import EngineError

    fmt = kwargs.pop("fmt")
    with pytest.raises(EngineError):
        api.table_export([sample().to_json()], fmt, **kwargs)


def test_a_column_named_total_does_not_make_the_heading_a_total_row():
    t = table([["Species", "HP", "Speed", "Total"], ["Springheel", "90", "130", "600"], ["Hopskin", "90", "150", "700"]])
    analyze(t)
    assert t.row_roles == ["header", "data", "data"]
    assert not any(c.flags for c in normalize(t).cells)  # nor are its words doubtful figures


@pytest.mark.parametrize("row, role", [
    (["合計", "", "100"], "total"),
    (["", "合計", "100"], "total"),
    (["", "本頁 Total", "100"], "total"),
    (["小計", "", ""], "subtotal"),
    (["", "小計", "########"], "subtotal"),
    (["王小明", "合計", "備註"], "data"),
])
def test_which_rows_sum_up_others(row, role):
    t = table([["姓名", "項目", "金額"], ["甲", "x", "60"], ["乙", "y", "40"], row])
    analyze(t)
    assert t.row_roles[-1] == role

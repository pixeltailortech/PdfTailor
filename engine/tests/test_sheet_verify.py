"""Totals that add up, and the ones that do not (SHEETTAILOR.md 功能 5)."""
from pdftailor_engine.sheet import api, verify

from test_sheet_xlsx import table


def run(rows, roles, header=1):
    return verify.verify(table(rows, header=header, roles=roles))


def roles(*tail, data=2):
    return ["header"] + ["data"] * data + list(tail)


SALES = [["客戶", "數量", "單價", "銷售金額", "提成比例"],
         ["甲", "255", "300", "76,500", "5%"],
         ["乙", "300", "300", "90,000", "5%"],
         ["合計", "555", "", "166,500", "10%"]]


def test_matching_totals():
    r = run(SALES, roles("total"))
    assert [(c["col"], c["ok"]) for c in r["checks"]] == [(1, True), (3, True)]
    # an empty total (unit price) and a column of rates are not checked
    assert r["summary"] == "驗算 ✓ 2 欄相符" and (r["matched"], r["wrong"], r["unsure"]) == (2, 0, 0)


def test_a_wrong_total_says_by_how_much_and_points_at_doubtful_cells():
    rows = [r[:] for r in SALES]
    rows[3][3] = "166,000"
    t = table(rows, roles=roles("total"))
    next(c for c in t.cells if (c.r, c.c) == (2, 3)).flags.append("low")
    r = verify.verify(t)
    bad = [c for c in r["checks"] if c["ok"] is False]
    assert [(c["row"], c["col"], c["sum"], c["total"]) for c in bad] == [(3, 3, 166500, 166000)]
    assert bad[0]["message"] == "加總 166,500 ≠ 合計 166,000（差 500）" and bad[0]["suspects"] == [[2, 3]]
    assert r["summary"] == "驗算 ✗ 1 欄不符，1 欄相符"


def test_only_wrong():
    r = run([["a", "金額"], ["x", "1"], ["y", "2"], ["合計", "4"]], roles("total"))
    assert r["summary"] == "驗算 ✗ 1 欄不符"


def test_whole_numbers_must_agree_exactly_and_decimals_may_round():
    rows = [["項目", "金額"], ["a", "0.33"], ["b", "0.33"], ["c", "0.33"], ["合計", "1.00"]]
    assert run(rows, roles("total", data=3))["matched"] == 1  # off by 0.01 over three rounded rows
    rows[4][1] = "1.02"
    r = run(rows, roles("total", data=3))
    assert r["wrong"] == 1 and r["checks"][0]["message"] == "加總 0.99 ≠ 合計 1.02（差 0.03）"
    rows = [["項目", "金額"], ["a", "100"], ["b", "100"], ["合計", "201"]]
    assert run(rows, roles("total"))["wrong"] == 1
    # no floating point surprises
    rows = [["項目", "金額"], ["a", "0.1"], ["b", "0.2"], ["合計", "0.3"]]
    assert run(rows, roles("total"))["matched"] == 1


def test_subtotals_each_cover_their_own_rows_and_the_grand_total_covers_both_ways():
    rows = [["項目", "金額"], ["a", "1"], ["b", "2"], ["小計", "3"], ["c", "10"], ["d", "20"], ["小計", "30"],
            ["總計", "33"]]
    r = run(rows, ["header", "data", "data", "subtotal", "data", "data", "subtotal", "total"])
    assert [(c["row"], c["ok"]) for c in r["checks"]] == [(3, True), (6, True), (7, True)]
    # a row after the last subtotal belongs to the grand total
    rows = rows[:-1] + [["e", "100"], ["總計", "133"]]
    r = run(rows, ["header", "data", "data", "subtotal", "data", "data", "subtotal", "data", "total"])
    assert all(c["ok"] for c in r["checks"]) and len(r["checks"]) == 3
    # a wrong subtotal does not make a right grand total wrong
    rows[3][1] = "4"
    r = run(rows, ["header", "data", "data", "subtotal", "data", "data", "subtotal", "data", "total"])
    assert [(c["row"], c["ok"]) for c in r["checks"]] == [(3, False), (6, True), (8, True)]


def test_a_subtotal_blank_in_one_column_does_not_hide_its_rows_from_the_total():
    rows = [["項目", "甲", "乙"], ["a", "1", "1"], ["小計", "1", ""], ["b", "2", "2"], ["小計", "2", "2"],
            ["總計", "3", "3"]]
    r = run(rows, ["header", "data", "subtotal", "data", "subtotal", "total"])
    assert all(c["ok"] for c in r["checks"]) and r["matched"] == 2


def test_a_total_that_adds_to_an_earlier_total():
    rows = [["項目", "金額"], ["a", "100"], ["合計", "100"], ["稅", "5"], ["總計", "105"]]
    r = run(rows, ["header", "data", "total", "data", "total"])
    assert [c["ok"] for c in r["checks"]] == [True, True]


def test_lost_or_unreadable_figures_cannot_be_checked():
    rows = [["項目", "甲", "乙", "丙"], ["a", "########", "1", "1"], ["b", "2", "2", "2"],
            ["c", "3", "3", "3"], ["d", "4", "4", "4"], ["e", "5", "5", "5"], ["合計", "20", "########", "15"]]
    r = run(rows, roles("total", data=5))
    got = {c["col"]: (c["ok"], c["message"]) for c in r["checks"]}
    assert got[1] == (None, "第 2 列原圖資料遺失，無法驗算")
    assert got[2] == (None, "合計格原圖資料遺失，無法驗算")
    assert got[3] == (True, "")
    assert r["summary"] == "驗算 ✓ 1 欄相符，2 欄無法驗算"


def test_dashes_and_blanks_are_nothing_and_ignored_rows_are_left_out():
    rows = [["項目", "金額"], ["a", "5"], ["b", "-"], ["c", ""], ["d", "7"], ["略", "1000"], ["e", "1"],
            ["f", "2"], ["合計", "15"]]
    r = run(rows, ["header", "data", "data", "data", "data", "ignore", "data", "data", "total"])
    assert r["matched"] == 1, r


def test_nothing_to_check():
    assert run([["a", "b"], ["x", "1"], ["y", "2"]], ["header", "data", "data"]) == {
        "checks": [], "matched": 0, "wrong": 0, "unsure": 0, "summary": ""}
    # a total row of words only
    assert run([["a", "b"], ["x", "1"], ["合計", "合計"]], ["header", "data", "total"])["checks"] == []
    # a total with nothing above it
    assert run([["a", "b"], ["合計", "1"], ["x", "1"]], ["header", "total", "data"])["checks"] == []


def test_the_command_normalises_first():
    t = table(SALES, roles=roles("total")).to_json()
    for c in t["cells"]:
        if (c["r"], c["c"]) == (1, 1):
            c["edit"] = "１,２５５"  # typed in full width
    r = api.table_verify(t)
    assert r["wrong"] == 1 and r["checks"][0]["sum"] == 1555

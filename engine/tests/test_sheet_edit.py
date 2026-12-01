"""Changing a table's shape by hand (SHEETTAILOR.md 5.4) and line breaks inside a cell."""
import random

import numpy as np
import pytest

from pdftailor_engine.service import EngineError
from pdftailor_engine.sheet import api, cells, edit, textout
from pdftailor_engine.sheet.model import SheetCell, SheetTable
from pdftailor_engine.sheet.normalize import normalize


def table(rows, header=1):
    made = [SheetCell(r, c, raw=v, conf=99.0, box=[c * 100, r * 30, 100, 30])
            for r, row in enumerate(rows) for c, v in enumerate(row)]
    roles = ["header"] * header + ["data"] * (len(rows) - header)
    return SheetTable(rows=len(rows), cols=len(rows[0]), header_rows=header, row_roles=roles, cells=made)


def plain():
    return table([["品名", "數量", "金額"], ["甲", "1", "10"], ["乙", "2", "20"], ["丙", "3", "30"]])


def said(t):
    """The grid as the sources of the cells, None where a merged cell covers the place."""
    grid = [[None] * t.cols for _ in range(t.rows)]
    for c in t.cells:
        grid[c.r][c.c] = c.source()
    return grid


def whole(t):
    """Every place belongs to exactly one cell."""
    places = [(r, k) for c in t.cells for r in range(c.r, c.r + c.rs) for k in range(c.c, c.c + c.cs)]
    assert sorted(places) == [(r, k) for r in range(t.rows) for k in range(t.cols)]
    assert len(t.row_roles) == t.rows


def cell(t, r, c):
    return next(x for x in t.cells if (x.r, x.c) == (r, c))


def test_a_row_that_swallowed_two_is_cut_at_the_line_break():
    """The report that led here: a heading and the row under it read as one row."""
    t = table([["Species", "Skulls"], ["Springheel", "12"], ["Crawler", "3"]], header=1)
    first = cell(t, 0, 0)
    first.raw, first.lines = "Species Springheel", ["Species", "Springheel"]
    second = cell(t, 0, 1)
    second.raw, second.lines = "Skulls 20", ["Skulls", "20"]
    t = SheetTable.from_json(t.to_json())  # the lines travel with the table
    t.cells = [c for c in t.cells if c.r != 1]
    for c in t.cells:
        c.r = max(0, c.r - 1)
    t.rows, t.row_roles = 2, ["header", "data"]

    edit.apply(t, "splitRow", {"r": 0})
    normalize(t)

    whole(t)
    assert said(t) == [["Species", "Skulls"], ["Springheel", "20"], ["Crawler", "3"]]
    assert t.row_roles == ["header", "data", "data"] and t.header_rows == 1
    assert (cell(t, 1, 1).kind, cell(t, 1, 1).value) == ("number", 20)
    a, b = cell(t, 0, 0).box, cell(t, 1, 0).box
    assert a[1] + a[3] == b[1] and a[3] + b[3] == 30  # the two share the old box


def test_split_follows_the_line_breaks_the_user_typed():
    t = plain()
    cell(t, 1, 1).edit, cell(t, 1, 1).flags = "1\n9\n8", ["edited"]
    edit.apply(t, "splitRow", {"r": 1})
    whole(t)
    assert said(t)[1:3] == [["甲", "1", "10"], ["", "9\n8", ""]]
    assert cell(t, 1, 1).raw == "1"  # what was read stays


def test_split_makes_a_merged_cell_taller():
    t = plain()
    edit.apply(t, "merge", {"r": 1, "c": 0, "rs": 2, "cs": 1})
    edit.apply(t, "splitRow", {"r": 2})
    whole(t)
    assert (cell(t, 1, 0).rs, t.rows) == (3, 5)


def test_merging_rows_keeps_both_on_lines_of_their_own_and_splits_back():
    t = plain()
    edit.apply(t, "mergeRows", {"r": 1})
    whole(t)
    assert said(t)[1] == ["甲\n乙", "1\n2", "10\n20"] and t.rows == 3
    assert normalize(t).cells and cell(t, 1, 2).kind == "text"
    edit.apply(t, "splitRow", {"r": 1})
    whole(t)
    assert said(t) == said(plain())


def test_merging_rows_when_only_the_lower_one_speaks():
    t = plain()
    cell(t, 1, 0).raw = ""
    cell(t, 2, 0).conf = 55.0
    edit.apply(t, "mergeRows", {"r": 1})
    c = cell(t, 1, 0)
    assert (c.raw, c.edit, c.conf) == ("乙", None, 55.0)


def test_rows_with_different_merges_are_not_merged():
    t = plain()
    edit.apply(t, "merge", {"r": 1, "c": 0, "rs": 1, "cs": 2})
    with pytest.raises(edit.EditError):
        edit.apply(t, "mergeRows", {"r": 1})
    whole(t)


def test_insert_and_delete_rows():
    t = plain()
    edit.apply(t, "insertRow", {"r": 0})
    whole(t)
    assert t.row_roles == ["header", "header", "data", "data", "data"] and said(t)[0] == ["", "", ""]
    edit.apply(t, "deleteRow", {"r": 0})
    edit.apply(t, "insertRow", {"r": 4})
    edit.apply(t, "insertRow", {"r": 1})
    whole(t)
    assert t.header_rows == 1 and t.rows == 6
    edit.apply(t, "deleteRow", {"r": 5})
    edit.apply(t, "deleteRow", {"r": 1})
    assert said(t) == said(plain())


def test_insert_and_delete_columns():
    t = plain()
    edit.apply(t, "insertColumn", {"c": 3})
    edit.apply(t, "insertColumn", {"c": 0})
    whole(t)
    assert said(t)[1] == ["", "甲", "1", "10", ""]
    edit.apply(t, "deleteColumn", {"c": 4})
    edit.apply(t, "deleteColumn", {"c": 0})
    assert said(t) == said(plain())


def test_deleting_through_a_merged_cell_keeps_what_it_says():
    t = plain()
    edit.apply(t, "merge", {"r": 1, "c": 0, "rs": 2, "cs": 2})
    edit.apply(t, "deleteRow", {"r": 1})
    edit.apply(t, "deleteColumn", {"c": 0})
    whole(t)
    assert cell(t, 1, 0).source() == "甲 1\n乙 2" and (cell(t, 1, 0).rs, cell(t, 1, 0).cs) == (1, 1)


def test_the_last_row_and_column_stay():
    t = table([["x"]], header=0)
    for op in ("deleteRow", "deleteColumn"):
        with pytest.raises(edit.EditError):
            edit.apply(t, op, {"r": 0, "c": 0})


def test_merge_takes_in_whole_cells_and_unmerge_leaves_the_text_in_the_corner():
    t = plain()
    edit.apply(t, "merge", {"r": 1, "c": 0, "rs": 1, "cs": 2})
    edit.apply(t, "merge", {"r": 1, "c": 1, "rs": 2, "cs": 1})  # cuts through the merged cell
    whole(t)
    big = cell(t, 1, 0)
    assert (big.rs, big.cs) == (2, 2) and big.edit == "甲 1\n乙 2"
    assert big.box == [0, 30, 200, 60]
    edit.apply(t, "unmerge", {"r": 2, "c": 1})
    whole(t)
    assert said(t)[1][:2] == ["甲 1\n乙 2", ""] and said(t)[2][:2] == ["", ""]
    assert cell(t, 2, 1).box == [100, 60, 100, 30]
    with pytest.raises(edit.EditError):
        edit.apply(t, "unmerge", {"r": 2, "c": 1})


def test_merge_moves_the_only_text_to_the_corner_unchanged():
    t = plain()
    cell(t, 1, 0).raw = ""
    edit.apply(t, "merge", {"r": 1, "c": 0, "rs": 1, "cs": 2})
    c = cell(t, 1, 0)
    assert (c.raw, c.edit, c.cs) == ("1", None, 2)


def test_row_roles():
    t = plain()
    edit.apply(t, "setRole", {"r": 1, "role": "header"})
    assert t.header_rows == 2
    edit.apply(t, "setRole", {"r": 0, "role": "ignore"})
    assert t.header_rows == 0
    with pytest.raises(edit.EditError):
        edit.apply(t, "setRole", {"r": 0, "role": "boss"})


@pytest.mark.parametrize("op, args", [
    ("insertRow", {"r": 9}), ("deleteRow", {"r": -1}), ("splitRow", {"r": 4}), ("mergeRows", {"r": 3}),
    ("insertColumn", {"c": 4}), ("merge", {"r": 0, "c": 0, "rs": 9, "cs": 1}), ("merge", {"r": 0, "c": 0, "rs": 0, "cs": 1}),
    ("unmerge", {"r": 9, "c": 0}), ("dance", {}),
])
def test_out_of_range_changes_nothing(op, args):
    t = plain()
    before = t.to_json()
    with pytest.raises(edit.EditError):
        edit.apply(t, op, args)
    assert t.to_json() == before


def test_any_sequence_of_changes_leaves_a_whole_grid():
    rng = random.Random(7)
    done = {}
    t = plain()
    for i in range(4000):
        if i % 80 == 0:
            t = table([[f"{r}{c}" for c in range(5)] for r in range(6)])
        op = rng.choice([*edit.OPERATIONS, "setRole"])
        args = {"r": rng.randrange(t.rows + 1), "c": rng.randrange(t.cols + 1),
                "rs": rng.randrange(1, 4), "cs": rng.randrange(1, 4), "role": rng.choice(edit.ROLES)}
        before = t.to_json()
        try:
            edit.apply(t, op, args)
        except edit.EditError:
            assert t.to_json() == before, op
            continue
        whole(t)
        normalize(t)
        textout.html([t]), textout.tsv([t])
        t = SheetTable.from_json(t.to_json())
        done[op] = done.get(op, 0) + 1
    assert set(done) == {*edit.OPERATIONS, "setRole"}


def test_command_changes_and_normalises():
    data = normalize(plain()).to_json()
    out = api.table_edit(data, "insertRow", {"r": 2})["table"]
    assert out["rows"] == 5 and len(out["cells"]) == 15 and out["columns"][1]["kind"] == "number"
    assert data["rows"] == 4  # the table sent in is not touched
    with pytest.raises(EngineError):
        api.table_edit(data, "deleteRow", {"r": 99})
    with pytest.raises(EngineError):
        api.table_edit(data, "deleteRow", {"r": "x"})
    with pytest.raises(KeyError):
        api.table_edit(data, "deleteRow", {})


# --------------------------------------------------------------------------- line breaks
def test_a_typed_line_break_stays_in_its_cell_when_pasted_or_saved():
    t = plain()
    c = cell(t, 1, 0)
    c.edit, c.flags = "甲\r\n乙<", ["edited"]
    t = normalize(SheetTable.from_json(t.to_json()))
    assert cell(t, 1, 0).text == "甲\n乙<"
    html = textout.html([t])
    assert '甲<br style="mso-data-placement:same-cell;" />乙&lt;' in html and html.count("<tr>") == 4
    assert '"甲\n乙<"\t1\t10\r\n' in textout.tsv([t])
    assert '"甲\n乙<",1,10\r\n' in textout.csv_text([t])


def test_the_reader_keeps_the_lines_of_a_cell_apart():
    rgb = np.full((120, 200, 3), 255, np.uint8)
    rgb[20:40, 30:90] = 0
    rgb[70:90, 30:120] = 0
    answers = iter(["Species", "Springheel"] * 2)
    reader = cells.Reader(lambda picture, careful: (next(answers), 99.0), two_models=False)
    assert reader.cell_lines(rgb, (0, 0, 200, 120), 22.0)[0] == ["Species", "Springheel"]
    assert reader.cell(rgb, (0, 0, 200, 120), 22.0)[0] == "Species Springheel"


def test_one_line_is_not_stored_twice():
    c = SheetCell(0, 0, raw="a", lines=["a"])
    assert "lines" not in c.to_json()

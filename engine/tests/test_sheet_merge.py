import xml.etree.ElementTree as ET
import zipfile

import pytest

from pdftailor_engine.service import Cancelled, EngineError, Session
from pdftailor_engine.sheet import api, batch, edit, merge
from pdftailor_engine.sheet.model import SheetCell, SheetTable
from pdftailor_engine.sheet.normalize import normalize

NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
HEAD = ["姓名", "部門", "金額"]


def table(rows, head=1, roles=None, label="", path="", image="", flags=()):
    cells = [SheetCell(r, c, raw=v) for r, row in enumerate(rows) for c, v in enumerate(row)]
    cols = max(len(r) for r in rows)
    roles = roles or ["header" if r < head else "data" for r in range(len(rows))]
    source = {"kind": "image", "path": path or f"/x/{label or 'a'}.png"}
    if label:
        source["label"] = label
    return normalize(SheetTable(source=source, image=image, rows=len(rows), cols=cols, header_rows=head,
                                row_roles=roles, cells=cells))


def grid(t):
    out = [[""] * t.cols for _ in range(t.rows)]
    for c in t.cells:
        out[c.r][c.c] = c.text
    return out


def first(label="第 1 張"):
    return table([HEAD, ["王小明", "業務", "100"], ["本頁小計", "", "100"]], label=label,
                 roles=["header", "data", "subtotal"], image="/img/1.png")


def test_repeated_header_and_carry_rows_are_left_out():
    second = table([HEAD, ["承上頁", "", "100"], ["李小華", "會計", "250"], ["合計", "", "350"]],
                   label="第 2 張", roles=["header", "data", "data", "total"], image="/img/2.png")
    joined, conflicts, notes = merge.merge([first(), second])
    normalize(joined)
    assert conflicts == []
    assert [r[0] for r in grid(joined)] == ["姓名", "王小明", "本頁小計", "李小華", "合計"]
    assert joined.row_roles == ["header", "data", "subtotal", "data", "total"]
    assert joined.header_rows == 1
    assert any("移除了 1 列" in n for n in notes)
    assert [p["label"] for p in joined.pages] == ["第 1 張", "第 2 張"]
    assert joined.row_pages == [0, 0, 0, 1, 1]
    assert joined.pages[1]["image"] == "/img/2.png"


def test_header_with_a_misread_character_counts_as_the_same():
    long_head = ["姓名", "銷售日期", "回款日期", "客戶名稱", "銷售金額"]
    a = table([long_head, ["A", "2019/5/7", "2019/5/9", "甲", "1"]])
    b = table([["姓名", "銷售曰期", "回款日期", "客戶名稱", "銷售金額"], ["B", "2019/5/8", "2019/5/9", "乙", "2"]])
    joined, _c, notes = merge.merge([a, b])
    assert joined.rows == 3 and notes == []


def test_header_is_kept_when_asked():
    second = table([HEAD, ["李小華", "會計", "250"]])
    joined, _c, _n = merge.merge([first(), second], drop_header=False)
    assert joined.rows == 5
    assert joined.row_roles[3] == "header"


def test_two_header_rows_and_only_the_second_repeated():
    top = [SheetCell(0, 0, 2, 1, raw="姓名"), SheetCell(0, 1, 1, 2, raw="本月業績"),
           SheetCell(1, 1, raw="件數"), SheetCell(1, 2, raw="金額"),
           SheetCell(2, 0, raw="王"), SheetCell(2, 1, raw="1"), SheetCell(2, 2, raw="2")]
    a = normalize(SheetTable(rows=3, cols=3, header_rows=2, row_roles=["header", "header", "data"], cells=top))
    b = table([["姓名", "件數", "金額"], ["李", "3", "4"]])
    joined, conflicts, notes = merge.merge([a, b])
    assert not conflicts and joined.rows == 4
    assert grid(joined)[3] == ["李", "3", "4"]


def test_a_different_first_row_stays_as_data_with_a_note():
    second = table([["陳大文", "總務", "辦公"], ["李小華", "會計", "250"]])
    joined, conflicts, notes = merge.merge([first(), second])
    assert not conflicts
    assert [r[0] for r in grid(joined)][3:] == ["陳大文", "李小華"]
    assert joined.row_roles[3] == "data"
    assert any("已當成資料列保留" in n for n in notes)


def test_page_subtotal_can_be_removed():
    second = table([["李小華", "會計", "250"], ["本頁合計", "", "250"]], head=0)
    kept, _c, _n = merge.merge([first(), second])
    assert kept.row_roles == ["header", "data", "subtotal", "data", "subtotal"]
    gone, _c, _n = merge.merge([first(), table([["李小華", "會計", "250"], ["本頁合計", "", "250"]], head=0)],
                              keep_page_subtotal=False)
    assert [r[0] for r in grid(gone)] == ["姓名", "王小明", "李小華"]


@pytest.mark.parametrize("row, carried", [
    (["(續)", "", ""], True), (["續表", "", ""], True), (["承上頁", "", "1,000"], True),
    (["接下頁", "", ""], True), (["過次頁合計", "", "500"], True), (["續", "", ""], True),
    (["王小明", "續", "100"], False), (["續約", "", "100"], False), (["王小明", "續表", "1"], False),
    (["", "", "100"], False),
])
def test_what_counts_as_a_continued_row(row, carried):
    assert merge.is_carried(table([HEAD, row]), 1) is carried


def test_a_different_number_of_columns_is_never_guessed():
    wide = table([["姓名", "部門", "備註", "金額"], ["李小華", "會計", "x", "250"]], label="第 2 張")
    joined, conflicts, _n = merge.merge([first(), wide])
    assert joined.rows == 3
    assert conflicts[0]["index"] == 1 and "欄數不同" in conflicts[0]["reason"]
    assert [c["title"] for c in conflicts[0]["base"]] == HEAD
    assert [c["title"] for c in conflicts[0]["columns"]] == ["姓名", "部門", "備註", "金額"]
    assert conflicts[0]["suggest"] == [0, 1, None, 2]


def test_column_map_drops_adds_and_moves():
    wide = table([["姓名", "部門", "備註", "金額"], ["李小華", "會計", "x", "250"]], label="第 2 張")
    joined, conflicts, notes = merge.merge([first(), wide], maps=[None, [0, 1, None, 2]])
    assert not conflicts and grid(joined)[3] == ["李小華", "會計", "250"]
    assert any("沒有匯入的欄位：備註" in n for n in notes)

    wide = table([["姓名", "部門", "備註", "金額"], ["李小華", "會計", "x", "250"]], label="第 2 張")
    joined, conflicts, _n = merge.merge([first(), wide], maps=[None, [0, 1, "new", 2]])
    normalize(joined)
    assert joined.cols == 4 and not conflicts
    assert grid(joined)[0] == ["姓名", "部門", "金額", "備註"]
    assert grid(joined)[1] == ["王小明", "業務", "100", ""]
    assert grid(joined)[3] == ["李小華", "會計", "250", "x"]


def test_third_table_after_an_added_column_needs_no_second_answer():
    def wide():
        return table([["姓名", "部門", "金額", "備註"], ["李", "會計", "2", "x"]])

    joined, conflicts, _n = merge.merge([first(), wide(), wide()], maps=[None, [0, 1, 2, "new"], None])
    assert not conflicts and joined.rows == 5


def test_reordered_columns_are_a_conflict():
    moved = table([["部門", "姓名", "金額"], ["會計", "李小華", "250"]])
    joined, conflicts, _n = merge.merge([first(), moved])
    assert conflicts[0]["reason"] == "欄位順序和第一張不同"
    assert conflicts[0]["suggest"] == [1, 0, 2]


@pytest.mark.parametrize("given", [[0, 0, 1], [0, 1], [0, 1, 9], [None, None, None], [0, 1, True]])
def test_bad_column_maps_are_refused(given):
    with pytest.raises(merge.MergeError):
        merge.merge([first(), table([HEAD, ["李", "會計", "1"]])], maps=[None, given])


def test_rows_keep_their_source_through_edits_and_json():
    joined, _c, _n = merge.merge([first(), table([HEAD, ["李小華", "會計", "250"]], label="第 2 張")])
    again = SheetTable.from_json(joined.to_json())
    assert again.row_pages == [0, 0, 0, 1]
    edit.apply(again, "insertRow", {"r": 1})
    assert again.row_pages == [0, -1, 0, 0, 1]
    edit.apply(again, "deleteRow", {"r": 1})
    edit.apply(again, "splitRow", {"r": 3})
    assert again.row_pages == [0, 0, 0, 1, 1]
    edit.apply(again, "mergeRows", {"r": 3})
    assert again.row_pages == [0, 0, 0, 1]
    assert "pages" not in table([HEAD, ["a", "b", "1"]]).to_json()


def test_verify_works_across_pages():
    a = table([HEAD, ["甲", "x", "100"], ["本頁小計", "", "100"]], roles=["header", "data", "subtotal"])
    b = table([HEAD, ["乙", "y", "50"], ["本頁小計", "", "50"], ["總計", "", "150"]],
              roles=["header", "data", "subtotal", "total"])
    result = api.table_merge([a.to_json(), b.to_json()])
    checks = api.table_verify(result["table"])
    assert checks["wrong"] == 0 and checks["matched"] == 1


def sheets_of(path):
    with zipfile.ZipFile(path) as z:
        book = ET.fromstring(z.read("xl/workbook.xml"))
        names = [s.get("name") for s in book.iter(NS + "sheet")]
        out = {}
        for i, name in enumerate(names, start=1):
            root = ET.fromstring(z.read(f"xl/worksheets/sheet{i}.xml"))
            rows = []
            for row in root.iter(NS + "row"):
                rows.append(["".join(c.itertext()) for c in row.iter(NS + "c")])
            out[name] = rows
    return out


def test_source_column_is_xlsx_only_and_optional(tmp_path):
    joined = api.table_merge([first().to_json(),
                              table([HEAD, ["李小華", "會計", "250"]], label="第 2 張").to_json()])["table"]
    out = tmp_path / "a.xlsx"
    api.table_export([joined], "xlsx", str(out), source_column=True)
    rows = next(iter(sheets_of(out).values()))
    assert rows[0][-1] == "來源" and rows[1][-1] == "第 1 張" and rows[-1][-1] == "第 2 張"
    api.table_export([joined], "xlsx", str(out))
    assert next(iter(sheets_of(out).values()))[0] == HEAD
    with pytest.raises(EngineError):
        api.table_export([joined], "csv", str(tmp_path / "a.csv"), source_column=True)


def test_export_can_append_but_not_silently(tmp_path):
    a, b = first().to_json(), table([HEAD, ["李小華", "會計", "250"]]).to_json()
    assert api.table_export([a, b], "tsv", mode="append")["tsv"].count("姓名") == 1
    other = table([["x", "y"], ["1", "2"]], label="另一張").to_json()
    with pytest.raises(EngineError, match="另一張"):
        api.table_export([a, other], "tsv", mode="append")


# ------------------------------------------------------------------------------------ batch
@pytest.fixture
def session(tmp_path):
    s = Session(workdir=str(tmp_path / "work"))
    yield s
    s.close()


@pytest.fixture
def reader(monkeypatch):
    """table_scan answered from a dictionary of file name → tables (or an exception)."""
    answers = {}

    def fake(session, source, quality="auto", roc_date="keep", progress=None):
        if progress is not None and progress("ocr", 0.5) is False:
            raise Cancelled()
        name = source["path"].replace("\\", "/").rsplit("/", 1)[-1]
        found = answers[name]
        if isinstance(found, dict):
            found = found[source.get("page", 1)]
        if isinstance(found, Exception):
            raise found
        tables = []
        for t in found:
            t.source = {"kind": source["kind"], "path": source["path"], "page": source.get("page", 1)}
            tables.append(t.to_json())
        return {"tables": tables, "image": source["path"], "elapsed": 0}

    monkeypatch.setattr(api, "table_scan", fake)
    monkeypatch.setattr(api, "_engine", lambda session: object())
    return answers


def files(folder, *names):
    folder.mkdir(exist_ok=True)
    for n in names:
        (folder / n).write_bytes(b"x")
    return folder


def test_batch_one_sheet_per_table(tmp_path, reader, session):
    folder = files(tmp_path / "in", "10月.png", "2月.png", "壞的.png", "空.png", "~$x.png", "readme.txt")
    (folder / "sub").mkdir()
    (folder / "sub" / "深.png").write_bytes(b"x")
    reader.update({"2月.png": [table([HEAD, ["甲", "x", "100"], ["合計", "", "100"]], roles=["header", "data", "total"])],
                   "10月.png": [table([HEAD, ["乙", "y", "1"]]), table([["a", "b"], ["1", "2"]])],
                   "壞的.png": EngineError("圖片打不開"), "空.png": []})
    out = tmp_path / "out.xlsx"
    seen = []
    result = batch.run(session, str(out), folder=str(folder), progress=lambda st, f: seen.append((st, f)) or True)
    sheets = sheets_of(out)
    assert list(sheets) == ["2月_p1", "10月_p1", "10月_p1(2)", "處理結果"]
    assert [r["file"] for r in result["summary"]] == ["2月.png", "10月.png", "壞的.png", "空.png"]
    assert result["errors"] == 1 and result["tables"] == 3
    log = sheets["處理結果"]
    assert log[0][:3] == ["檔案", "頁", "找到表格數"]
    assert "驗算 ✓" in log[1][4]
    assert "圖片打不開" in log[3][6]
    assert "已跳過" in log[4][6]
    fractions = [f for _s, f in seen]
    assert fractions == sorted(fractions) and fractions[-1] == 1.0


def test_batch_append(tmp_path, reader, session):
    folder = files(tmp_path / "in", "1.png", "2.png", "3.png", "4.png")
    reader.update({
        "1.png": [table([HEAD, ["甲", "x", "100"]])],
        "2.png": [table([HEAD, ["乙", "y", "200"]])],
        "3.png": [table([["a", "b"], ["1", "2"]])],
        "4.png": [table([["部門", "姓名", "金額"], ["z", "丙", "300"]])],
    })
    out = tmp_path / "out.xlsx"
    result = batch.run(session, str(out), folder=str(folder), mode="append")
    sheets = sheets_of(out)
    assert list(sheets) == ["總表", "待處理", "處理結果"]
    main = sheets["總表"]
    assert main[0] == [*HEAD, "來源"]
    assert [r[0] for r in main[1:]] == ["甲", "乙", "丙"]
    assert [r[1] for r in main[1:]] == ["x", "y", "z"]
    assert [r[-1] for r in main[1:]] == ["1.png", "2.png", "4.png"]
    assert result["pending"] == 1
    assert any("3.png：欄數不同" in c for row in sheets["待處理"] for c in row)


def test_batch_pdf_pages_and_picked_files(tmp_path, reader, monkeypatch, session):
    folder = files(tmp_path / "in", "很長的檔名" * 8 + ".pdf", "b.docx")
    pdf = next(folder.glob("*.pdf"))
    monkeypatch.setattr(api, "pdf_info", lambda path: {"pageCount": 12, "pages": []})
    reader[pdf.name] = {p: ([table([HEAD, ["甲", "x", "1"]])] if p in (1, 11) else []) for p in range(1, 13)}
    out = tmp_path / "out.xlsx"
    result = batch.run(session, str(out), paths=[str(pdf), str(pdf), str(folder / "b.docx"), str(folder / "none.png")])
    names = list(sheets_of(out))
    assert names[0].endswith("_p1") and names[1].endswith("_p11") and all(len(n) <= 31 for n in names)
    assert len(result["summary"]) == 14 and result["errors"] == 2


def test_batch_cancel_leaves_no_file(tmp_path, reader, session):
    folder = files(tmp_path / "in", "1.png", "2.png")
    reader.update({"1.png": [table([HEAD, ["甲", "x", "1"]])], "2.png": []})
    out = tmp_path / "out.xlsx"
    with pytest.raises(Cancelled):
        batch.run(session, str(out), folder=str(folder), progress=lambda st, f: f < 0.4)
    assert not out.exists()


@pytest.mark.parametrize("kwargs, words", [
    (dict(out="x.csv", folder="."), "xlsx"), (dict(out="/no/such/dir/x.xlsx", folder="."), "不存在"),
    (dict(out="x.xlsx", mode="zip", folder="."), "模式"), (dict(out="x.xlsx"), "沒有指定"),
    (dict(out="x.xlsx", folder="/no/such"), "找不到資料夾"), (dict(out="x.xlsx", paths=[]), "沒有可以處理"),
])
def test_batch_refuses_bad_requests(kwargs, words, session):
    with pytest.raises(EngineError, match=words):
        batch.run(session, **kwargs)

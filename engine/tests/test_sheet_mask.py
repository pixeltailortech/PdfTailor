"""個資遮碼 for table output (SHEETTAILOR.md 功能 8): every way out is masked, the table on
screen is not, and the log of masking holds no original value."""

import copy
import io
import json
import xml.etree.ElementTree as ET
import zipfile

import pytest

from pdftailor_engine.service import Cancelled, EngineError, Session
from pdftailor_engine.sheet import api, batch, maskcells
from pdftailor_engine.sheet.model import SheetCell, SheetTable
from pdftailor_engine.sheet.normalize import normalize

NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
HEAD = ["姓名", "手機", "身分證字號", "金額"]
SECRETS = ("王小明", "李大華", "0912-345-678", "A123456789")


def table(rows, head=1, roles=None, title="", meta=None, path="", spans=()):
    cells = [SheetCell(r, c, raw=v) for r, row in enumerate(rows) for c, v in enumerate(row) if v is not None]
    for cell in cells:
        for r, c, rs, cs in spans:
            if (cell.r, cell.c) == (r, c):
                cell.rs, cell.cs = rs, cs
    roles = roles or ["header" if r < head else "data" for r in range(len(rows))]
    source = {"kind": "image", "path": path} if path else {}
    return normalize(SheetTable(title=title, meta=meta or [], source=source, rows=len(rows),
                                cols=max(len(r) for r in rows), header_rows=head, row_roles=roles, cells=cells))


def people(**kw):
    return table([HEAD, ["王小明", "0912-345-678", "A123456789", "1,000"], ["李大華", "無", "同上", "2,000"],
                  ["合計", "", "", "3,000"]], roles=["header", "data", "data", "total"], **kw)


def grid(t):
    out = [[""] * t.cols for _ in range(t.rows)]
    for c in t.cells:
        out[c.r][c.c] = c.text
    return out


def masked(t, **kw):
    return maskcells.apply(t, maskcells.request(kw))


def unzip(path):
    with zipfile.ZipFile(path) as z:
        assert z.testzip() is None
        return {n: z.read(n).decode("utf-8") for n in z.namelist()}


def sheets_of(path):
    """sheet name -> {reference: text}"""
    parts = unzip(path)
    names = [s.get("name") for s in ET.fromstring(parts["xl/workbook.xml"].encode()).iter(NS + "sheet")]
    out = {}
    for n, name in enumerate(names, start=1):
        root = ET.fromstring(parts[f"xl/worksheets/sheet{n}.xml"].encode())
        out[name] = {c.get("r"): "".join(x.text or "" for x in c.iter(NS + "t")) or (c.findtext(NS + "v") or "")
                     for c in root.iter(NS + "c")}
    return out


def nowhere(text, secrets=SECRETS):
    found = [s for s in secrets if s in text]
    assert not found, found


# --------------------------------------------------------------------------- the request
def test_no_request_means_no_masking():
    assert maskcells.request(None) is None and maskcells.request(False) is None


def test_a_request_without_types_uses_the_default_ones():
    m = maskcells.request({})
    assert "name" in m.types and "ubn" not in m.types and not m.log


def test_terms_alone_are_enough():
    m = maskcells.request({"types": [], "terms": [" 專案甲 ", "", "專案甲"], "log": True})
    assert m.types == () and m.terms == ("專案甲",) and m.log


@pytest.mark.parametrize("data", [{"types": []}, {"types": ["custom"]}, {"types": ["nope"]}, {"types": "name"}, [1],
                                  "yes", {"types": [], "terms": ["  "]}])
def test_a_request_that_would_mask_nothing_or_makes_no_sense_is_refused(data):
    with pytest.raises(maskcells.MaskError):
        maskcells.request(data)


# --------------------------------------------------------------------------- what is masked
def test_columns_named_for_personal_data_are_masked_in_full():
    t = people()
    before = t.to_json()
    out, records = masked(t)
    assert grid(out)[1] == ["＊＊＊", "************", "**********", "1000"]
    assert grid(out)[2] == ["＊＊＊", "無", "同上", "2000"]
    assert grid(out)[0] == HEAD and grid(out)[3] == ["合計", "", "", "3000"]
    assert t.to_json() == before  # the table being edited keeps its values
    amount = next(c for c in out.cells if (c.r, c.c) == (1, 3))
    assert amount.kind == "number" and amount.value == 1000
    assert {k for _p, k in records} == {"name", "mobile", "id"}
    nowhere(json.dumps(out.to_json(), ensure_ascii=False))  # nothing travels along, raw text included


def test_what_the_user_typed_does_not_travel_with_the_copy():
    t = people()
    cell = next(c for c in t.cells if (c.r, c.c) == (1, 0))
    cell.edit, cell.flags = "王小明", ["edited"]
    out, _r = masked(t)
    nowhere(json.dumps(out.to_json(), ensure_ascii=False))


@pytest.mark.parametrize("value, shown", [
    ("王 小明", "＊ ＊＊"), ("王小明、李大華", "＊＊＊、＊＊＊"), ("王小明\n李大華", "＊＊＊\n＊＊＊"),
    ("王小明1", "＊＊＊*"), ("王大明（業務）", "＊＊＊（業務）"),
    ("無", "無"), ("-", "-"),
])
def test_a_name_column_masks_whatever_is_written_there(value, shown):
    out, _r = masked(table([["姓名", "備註"], [value, "x"]]))
    assert grid(out)[1][0] == shown


def test_only_the_chosen_types_are_masked():
    out, records = masked(people(), types=["mobile"])
    assert grid(out)[1] == ["王小明", "************", "A123456789", "1000"]
    assert {k for _p, k in records} == {"mobile"}


def test_content_is_masked_where_no_heading_says_so():
    t = table([["項目", "備註"], ["1", "聯絡 0912345678 或 a.b@example.com"], ["2", "身分證 A12345\n6789"]])
    out, _r = masked(t)
    assert grid(out)[1][1] == "聯絡 ********** 或 ***************"
    assert grid(out)[2][1] == "身分證 ******\n****"


def test_a_form_is_read_by_the_labels_beside_its_values():
    t = table([["姓名", "王小明", "電話", "02-2345-6789"], ["地址", "台北市信義區信義路五段7號", "部門", "業務"]], head=1)
    out, _r = masked(t)
    assert grid(out)[0] == ["姓名", "＊＊＊", "電話", "************"]
    assert grid(out)[1][0] == "地址" and set(grid(out)[1][1]) == {"＊", "*"}
    assert grid(out)[1][2:] == ["部門", "業務"]


def test_a_table_without_a_header_row_still_looks_at_its_top_rows():
    t = table([["姓名", "金額"], ["王小明", "1"], ["李大華", "2"], ["張美玲", "3"]], head=0)
    out, _r = masked(t)
    assert [r[0] for r in grid(out)] == ["姓名", "＊＊＊", "＊＊＊", "＊＊＊"]


def test_a_forms_next_label_is_not_taken_for_a_name():
    t = table([["員工編號", "EMP-007", "員工姓名", "陳大文"], ["部門", "市場部", "職位", "專員"]], head=0)
    out, _r = masked(t)
    assert grid(out) == [["員工編號", "EMP-007", "員工姓名", "＊＊＊"], ["部門", "市場部", "職位", "專員"]]


def test_a_note_across_columns_is_not_taken_for_a_name():
    t = table([["姓名", "金額"], ["王小明", "1"], ["以下空白", None]], spans=[(2, 0, 1, 2)])
    out, _r = masked(t)
    assert grid(out)[2][0] == "以下空白"


def test_title_notes_and_own_words():
    t = table([["品名", "金額"], ["專案甲設備", "5"]], title="A123456789 明細",
              meta=[{"key": "承辦人", "value": "王小明"}, {"key": "單位", "value": "元"}])
    out, records = masked(t, terms=["專案甲"])
    assert out.title == "********** 明細"
    assert out.meta == [{"key": "承辦人", "value": "＊＊＊"}, {"key": "單位", "value": "元"}]
    assert grid(out)[1][0] == "＊＊＊設備"
    assert (("title",), "id") in records and (("meta", 0), "name") in records
    assert t.title == "A123456789 明細" and t.meta[0]["value"] == "王小明"


# --------------------------------------------------------------------------- the ways out
def test_the_clipboard_is_masked():
    result = api.table_export([people().to_json()], "tsv", mask={})
    nowhere(result["tsv"] + result["html"])
    assert result["masked"] == 4 and "1000" in result["tsv"]


def test_without_a_request_nothing_is_masked_and_nothing_is_counted():
    result = api.table_export([people().to_json()], "tsv")
    assert "王小明" in result["tsv"] and "masked" not in result


def test_csv_is_masked(tmp_path):
    out = tmp_path / "a.csv"
    result = api.table_export([people().to_json()], "csv", out=str(out), mask={})
    text = out.read_text(encoding="utf-8-sig")
    nowhere(text)
    assert "＊＊＊" in text and result["masked"] == 4


def test_xlsx_is_masked_and_its_log_says_where_but_not_what(tmp_path):
    t = people(title="業績", meta=[{"key": "承辦人", "value": "張美玲"}])
    out = tmp_path / "a.xlsx"
    result = api.table_export([t.to_json()], "xlsx", out=str(out), mask={"log": True})
    nowhere("".join(unzip(out).values()), SECRETS + ("張美玲",))
    book = sheets_of(out)
    assert list(book) == ["業績", "遮碼紀錄"]
    sheet = book["業績"]
    # title in row 1, the note in row 2, an empty row, the header in row 4
    assert sheet["A4"] == "姓名" and sheet["A5"] == "＊＊＊"
    log = book["遮碼紀錄"]
    rows = [(log[f"A{i}"], log[f"B{i}"], log[f"C{i}"]) for i in range(1, len(log) // 3 + 1)]
    assert rows == [("工作表", "儲存格", "類型"), ("業績", "A2", "姓名"), ("業績", "A5", "姓名"),
                    ("業績", "B5", "手機"), ("業績", "C5", "身分證／居留證"), ("業績", "A6", "姓名")]
    assert result["masked"] == 5


def test_no_log_unless_asked(tmp_path):
    out = tmp_path / "a.xlsx"
    api.table_export([people().to_json()], "xlsx", out=str(out), mask={})
    assert list(sheets_of(out)) == ["表格1"]


def test_a_log_with_nothing_found_says_so(tmp_path):
    out = tmp_path / "a.xlsx"
    api.table_export([table([["品名", "金額"], ["筆", "5"]]).to_json()], "xlsx", out=str(out), mask={"log": True})
    assert sheets_of(out)["遮碼紀錄"]["A2"] == "沒有找到需要遮碼的內容"


def test_a_table_titled_like_the_log_keeps_its_name(tmp_path):
    out = tmp_path / "a.xlsx"
    api.table_export([people(title="遮碼紀錄").to_json()], "xlsx", out=str(out), mask={"log": True})
    assert list(sheets_of(out)) == ["遮碼紀錄", "遮碼紀錄(2)"]


def test_the_source_column_hides_a_name_in_a_file_name(tmp_path):
    t = people(path="/x/A123456789.png")
    out = tmp_path / "a.xlsx"
    api.table_export([t.to_json()], "xlsx", out=str(out), mask={"log": True}, source_column=True)
    book = sheets_of(out)
    nowhere("".join(unzip(out).values()))
    assert book["表格1"]["E2"] == "**********.png"
    assert any(book["遮碼紀錄"].get(f"B{i}") == "E2" for i in range(2, 20))


def test_a_chart_is_drawn_from_the_masked_table(tmp_path):
    out = tmp_path / "a.xlsx"
    api.table_export([people().to_json()], "xlsx", out=str(out), mask={},
                     chart={"type": "bar", "labelCol": 0, "valueCols": [3]})
    parts = unzip(out)
    assert "xl/charts/chart1.xml" in parts
    nowhere("".join(parts.values()))


def test_a_chart_of_masked_figures_is_refused_with_a_reason(tmp_path):
    t = table([["品名", "手機"], ["甲", "912345678"], ["乙", "922345678"]])
    with pytest.raises(EngineError, match="遮碼"):
        api.table_export([t.to_json()], "xlsx", out=str(tmp_path / "a.xlsx"), mask={"types": ["mobile"]},
                         chart={"type": "bar", "labelCol": 0, "valueCols": [1]})
    assert not (tmp_path / "a.xlsx").exists()


def test_masking_does_not_change_what_was_handed_in():
    sent = [people(title="王小明的表").to_json()]
    kept = copy.deepcopy(sent)
    api.table_export(sent, "tsv", mask={})
    api.table_mask_preview(sent[0], {})
    assert sent == kept


def test_preview_names_places_and_kinds_only():
    t = people(meta=[{"key": "承辦人", "value": "張美玲"}])
    result = api.table_mask_preview(t.to_json(), {})
    assert result["cells"] == [{"r": 1, "c": 0, "types": ["name"]}, {"r": 1, "c": 1, "types": ["mobile"]},
                               {"r": 1, "c": 2, "types": ["id"]}, {"r": 2, "c": 0, "types": ["name"]}]
    assert result["meta"] == [0] and result["title"] is False and result["count"] == 5
    nowhere(json.dumps(result, ensure_ascii=False), SECRETS + ("張美玲",))


@pytest.mark.parametrize("mask", [None, {"types": []}])
def test_preview_needs_a_usable_request(mask):
    with pytest.raises(EngineError):
        api.table_mask_preview(people().to_json(), mask)


# --------------------------------------------------------------------------- batches
@pytest.fixture
def session():
    s = Session()
    yield s
    s.close()


@pytest.fixture
def reader(monkeypatch):
    answers = {}

    def fake(session, source, quality="auto", roc_date="keep", progress=None):
        if progress is not None and progress("ocr", 0.5) is False:
            raise Cancelled()
        name = source["path"].replace("\\", "/").rsplit("/", 1)[-1]
        found = answers[name]
        if isinstance(found, Exception):
            raise found
        tables = []
        for t in found:
            t = SheetTable.from_json(t.to_json())
            t.source = {"kind": "image", "path": source["path"], "page": 1}
            tables.append(t.to_json())
        return {"tables": tables, "image": source["path"], "elapsed": 0}

    monkeypatch.setattr(api, "table_scan", fake)
    monkeypatch.setattr(api, "_engine", lambda session: object())
    return answers


def folder_of(tmp_path, *names):
    folder = tmp_path / "in"
    folder.mkdir()
    for n in names:
        (folder / n).write_bytes(b"x")
    return folder


@pytest.mark.parametrize("mode", ["sheets", "append"])
def test_batch_masks_every_sheet_file_names_included(tmp_path, reader, session, mode):
    folder = folder_of(tmp_path, "A123456789.png", "b.png", "c.png", "d.png")
    reader.update({
        "A123456789.png": [people(title="業績", meta=[{"key": "承辦人", "value": "張美玲"}])],
        "b.png": [table([HEAD, ["李大華", "0912-345-678", "A123456789", "7"]])],
        "c.png": [table([["姓名", "備註"], ["王小明", "x"]])],  # does not fit when appending
        "d.png": EngineError("王小明的檔案打不開 A123456789"),
    })
    out = tmp_path / "out.xlsx"
    result = batch.run(session, str(out), folder=str(folder), mode=mode,
                       mask={"terms": ["王小明"], "log": True})
    everything = "".join(unzip(out).values())
    nowhere(everything, SECRETS + ("張美玲",))
    book = sheets_of(out)
    assert list(book)[-1] == "遮碼紀錄" and "處理結果" in book
    assert ("總表" in book and "待處理" in book) if mode == "append" else len(book) == 5
    assert result["masked"] > 5
    # what the shell shows on this computer is not output: it names the files as they are
    assert result["summary"][0]["file"] == "A123456789.png"
    # every entry of the log points at a cell that really is masked
    log = book["遮碼紀錄"]
    entries = [(log[f"A{i}"], log[f"B{i}"]) for i in range(2, len(log) // 3 + 1)]
    assert entries
    for sheet, ref in entries:
        assert "*" in book[sheet][ref] or "＊" in book[sheet][ref], (sheet, ref, book[sheet].get(ref))


def test_batch_checks_totals_before_masking(tmp_path, reader, session):
    folder = folder_of(tmp_path, "a.png")
    reader["a.png"] = [people()]
    result = batch.run(session, str(tmp_path / "o.xlsx"), folder=str(folder), mask={})
    assert "驗算 ✓" in result["summary"][0]["verify"]


def test_batch_refuses_an_empty_mask_before_reading_anything(tmp_path, reader, session):
    folder = folder_of(tmp_path, "a.png")
    with pytest.raises(EngineError):
        batch.run(session, str(tmp_path / "o.xlsx"), folder=str(folder), mask={"types": []})
    assert not (tmp_path / "o.xlsx").exists()

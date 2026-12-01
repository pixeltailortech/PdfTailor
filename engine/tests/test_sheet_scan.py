"""Table structure on drawn samples (no OCR needed), reading accuracy (needs PP-OCR) and PDF pages."""
import numpy as np
import pytest

import sheetgen as G
from pdftailor_engine.service import EngineError, Session
from pdftailor_engine.sheet import normalize, scan
from pdftailor_engine.sheet.model import SheetCell, SheetTable

pytestmark = pytest.mark.skipif(not G.HAVE_FONT, reason="Noto CJK is not installed")

STYLES = ("ruled", "excel", "hlines", "zebra", "borderless")


def read(spec, engine=None):
    d = G.draw(spec)
    tables = scan.picture_tables(d.rgb, engine or G.TruthEngine(d), "auto", lambda s, f: None)
    return d, [normalize.normalize(t) for t in tables]


@pytest.mark.parametrize("style", STYLES)
@pytest.mark.parametrize("make, shape", [(G.sales, (6, 7)), (G.accounts, (4, 4))])
def test_rows_and_columns(style, make, shape):
    d, tables = read(make(style))
    assert [(t.rows, t.cols) for t in tables] == [shape]
    assert tables[0].ruled == (style != "borderless")
    if style in ("ruled", "excel"):
        t = tables[0]
        assert abs(t.bounds[0] - d.xs[0]) <= 4 and abs(t.bounds[1] - d.ys[0]) <= 4
        assert all(c.rs == c.cs == 1 for c in t.cells)


def test_merged_cells():
    _d, tables = read(G.merged())
    t = tables[0]
    assert (t.rows, t.cols, t.header_rows) == (5, 5, 2)
    assert sorted((c.r, c.c, c.rs, c.cs) for c in t.cells if c.rs > 1 or c.cs > 1) == [
        (0, 0, 2, 1), (0, 1, 1, 2), (0, 3, 1, 2), (4, 0, 1, 5)]


# (font size, row height, thickness of the divider): from a hair to a third of a row
DIVIDERS = [(14, 28, 5), (14, 28, 9), (14, 28, 12), (18, 36, 7), (18, 36, 12),
            (28, 56, 7), (28, 56, 12), (40, 80, 9)]


@pytest.mark.parametrize("axis", ["rows", "columns"])
@pytest.mark.parametrize("style", ["ruled", "excel"])
@pytest.mark.parametrize("size, row_h, thick", DIVIDERS)
def test_a_thick_grey_divider_is_one_rule(axis, style, size, row_h, thick):
    """The bar under a frozen heading row (or beside a frozen column) has an edge on each side."""
    spec = G.sales(style, total_fill=False, header=0, size=size, row_h=row_h)
    spec.widths = [w * size // 18 for w in G.SALES_W]
    d = G.draw(spec)
    rgb = d.rgb.copy()
    if axis == "rows":
        y = d.ys[1] - thick // 2
        rgb[y:y + thick, d.xs[0]:d.xs[-1] + 1] = 199
    else:
        x = d.xs[1] - thick // 2
        rgb[d.ys[0]:d.ys[-1] + 1, x:x + thick] = 199
    tables = scan.picture_tables(rgb, G.TruthEngine(G.Drawn(rgb, d.boxes, d.xs, d.ys)), "auto", lambda s, f: None)
    assert [(t.rows, t.cols) for t in tables] == [(6, 7)]
    assert all(c.rs == c.cs == 1 for c in tables[0].cells)


def test_a_narrow_blank_column_is_not_taken_for_a_thick_rule():
    spec = G.sales("excel", total_fill=False, header=0, size=28, row_h=56)
    spec.rows = [row[:3] + [""] + row[3:] for row in spec.rows]
    widths = [w * 28 // 18 for w in G.SALES_W]
    spec.widths = widths[:3] + [24] + widths[3:]
    _d, tables = read(spec)
    assert [(t.rows, t.cols) for t in tables] == [(6, 8)]


def test_two_tables_one_above_the_other_stay_two():
    a, b = G.draw(G.accounts()), G.draw(G.accounts())
    w = max(a.rgb.shape[1], b.rgb.shape[1])
    rgb = np.vstack([a.rgb, b.rgb])
    dy = a.rgb.shape[0]
    both = G.Drawn(rgb, a.boxes + [(x0, y0 + dy, x1, y1 + dy) for x0, y0, x1, y1 in b.boxes], a.xs, a.ys)
    assert rgb.shape[1] == w
    tables = scan.picture_tables(rgb, G.TruthEngine(both), "auto", lambda s, f: None)
    assert [(t.rows, t.cols) for t in tables] == [(4, 4), (4, 4)]


def test_a_blank_picture_has_no_table():
    blank = G.Drawn(np.full((300, 500, 3), 255, np.uint8), [], [], [])
    assert scan.picture_tables(blank.rgb, G.TruthEngine(blank), "auto", lambda s, f: None) == []


def test_reading_can_be_stopped():
    class Stop(Exception):
        pass

    def step(stage, f):
        if stage == "ocr":
            raise Stop()

    d = G.draw(G.sales())
    with pytest.raises(Stop):
        scan.picture_tables(d.rgb, G.TruthEngine(d), "auto", step)


# --------------------------------------------------------------------------- reading
@pytest.fixture(scope="module")
def ocr():
    try:
        from pdftailor_engine.ocr.rapid import RapidOcr

        return RapidOcr()
    except Exception as ex:
        pytest.skip(f"PP-OCR is not available: {ex}")


def _wrong(spec, table):
    got = {(c.r, c.c): c for c in table.cells}
    bad = []
    for r, row in enumerate(spec.rows):
        for c, want in enumerate(row):
            if (r, c) not in got:
                continue
            cell = got[r, c]
            same = (cell.kind == "lost") if want.startswith("###") else cell.raw.replace(" ", "") == want.replace(" ", "")
            if not same:
                bad.append((r, c, want, cell.raw, cell.flags))
    return bad


@pytest.mark.parametrize("style", STYLES)
@pytest.mark.parametrize("make", [G.sales, G.accounts])
def test_reading_accuracy(ocr, style, make):
    spec = make(style)
    _d, tables = read(spec, ocr)
    assert len(tables) == 1 and tables[0].rows == len(spec.rows)
    bad = _wrong(spec, tables[0])
    assert len(bad) <= 0.04 * sum(len(r) for r in spec.rows), bad
    # a figure that is wrong without being marked is the one thing that must not happen
    assert [b for b in bad if any(ch.isdigit() for ch in b[2]) and "low" not in b[4]] == []


def test_figures_become_values(ocr):
    _d, tables = read(G.sales(), ocr)
    at = {(c.r, c.c): c for c in tables[0].cells}
    assert at[1, 0].value == "00123" and at[1, 0].kind == "text"
    assert at[1, 3].value == 1200 and at[1, 4].value == -1234 and at[2, 4].value == -2500
    assert at[1, 5].value == 0.05 and at[2, 5].value == 0.125
    assert at[1, 2].text == "113/05/07" and at[2, 6].kind == "lost"
    assert tables[0].row_roles[-1] == "total" and at[5, 4].value == 180766


def test_long_account_numbers_stay_text(ocr):
    _d, tables = read(G.accounts(), ocr)
    at = {(c.r, c.c): c for c in tables[0].cells}
    assert at[1, 2].kind == "text" and at[1, 2].value == "0123456789012345678"
    assert at[1, 3].value == 52300


def test_title_and_notes_above_the_table(ocr):
    _d, tables = read(G.sales(above=[("銷售提成結算清單", 30), ("部門：行銷一部", 18)]), ocr)
    assert tables[0].title == "銷售提成結算清單" and tables[0].rows == 6


def test_command_on_a_picture_file(ocr, tmp_path):
    from PIL import Image

    pic = tmp_path / "sales.png"
    Image.fromarray(G.draw(G.accounts()).rgb).save(pic)
    s = Session(workdir=str(tmp_path / "work"))
    seen = []
    r = s.table_scan({"kind": "image", "path": str(pic)}, progress=lambda stage, f: seen.append(f) or True)
    t = r["tables"][0]
    assert r["image"] == str(pic) and t["id"] == "t1" and t["source"] == {"kind": "image", "path": str(pic), "page": 1}
    assert (t["rows"], t["cols"], t["headerRows"]) == (4, 4, 1) and r["elapsed"] > 0
    assert seen == sorted(seen) and seen[-1] == 1.0


# --------------------------------------------------------------------------- PDF
def _pdf(path):
    from docfix import grid as ruled
    from reportlab.pdfgen import canvas

    c = canvas.Canvas(str(path), pagesize=(595, 842))
    c.setFont("CJK", 16)
    c.drawString(72, 780, "薪資清冊")
    xs, ys = [72, 172, 322, 422], [760, 736, 712, 688, 664]
    ruled(c, xs, ys, merges=[(3, 0, 3, 1)])
    c.setFont("CJK", 11)
    rows = [["姓名", "帳號", "金額"], ["王小明", "00123456789", "52,300"], ["陳美玲", "00987654321", "48,150"],
            ["合計", "", "100,450"]]
    for r, row in enumerate(rows):
        for k, text in enumerate(row):
            c.drawString(xs[k] + 6, ys[r + 1] + 8, text)
    for r, row in enumerate([["級距", "比例"], ["一萬以下", "0.50%"], ["一萬以上", "1.00%"]]):
        c.drawString(72, 560 - 18 * r, row[0])
        c.drawString(250, 560 - 18 * r, row[1])
    c.showPage()
    c.save()


@pytest.fixture
def pdf_file(tmp_path):
    import docfix

    if not docfix.HAVE_FONTS:
        pytest.skip("test fonts are not installed")
    path = tmp_path / "pay.pdf"
    _pdf(path)
    return str(path)


def test_pdf_with_a_text_layer_needs_no_ocr(pdf_file, tmp_path, monkeypatch):
    s = Session(workdir=str(tmp_path / "work"))
    monkeypatch.setattr(s, "_ocr_engine", lambda *a: pytest.fail("OCR was asked for"))
    r = s.table_scan({"kind": "pdf", "path": pdf_file, "page": 1})
    ruled, loose = r["tables"]
    assert (ruled["rows"], ruled["cols"], ruled["title"], ruled["ruled"]) == (4, 3, "薪資清冊", True)
    at = {(c["r"], c["c"]): c for c in ruled["cells"]}
    assert at[1, 1]["value"] == "00123456789" and at[1, 2]["value"] == 52300 and at[3, 0]["cs"] == 2
    assert at[3, 2]["value"] == 100450 and ruled["rowRoles"] == ["header", "data", "data", "total"]
    assert all(c["conf"] == 100 for c in ruled["cells"])
    assert (loose["ruled"], loose["rows"], loose["cols"]) == (False, 3, 2)
    assert [c["raw"] for c in loose["cells"]] == ["級距", "比例", "一萬以下", "0.50%", "一萬以上", "1.00%"]
    assert s.doc is None and ruled["image"] == r["image"]
    assert ruled["scale"] == pytest.approx(200 / 72, abs=1e-4)


def test_pdf_region(pdf_file, tmp_path):
    s = Session(workdir=str(tmp_path / "work"))
    r = s.table_scan({"kind": "pdf", "path": pdf_file, "page": 1, "rect": [40, 250, 400, 80]})
    t, = r["tables"]
    assert (t["rows"], t["cols"]) == (3, 2) and t["source"]["rect"] == [40.0, 250.0, 400.0, 80.0]
    x, y, w, h = t["bounds"]  # in the picture of the whole page
    assert 250 * t["scale"] <= y and y + h <= 330 * t["scale"] + 2


def test_bad_requests(pdf_file, tmp_path):
    s = Session(workdir=str(tmp_path / "work"))
    for source in ({"kind": "pdf", "path": pdf_file, "page": 9}, {"kind": "image", "path": str(tmp_path / "no.png")},
                   {"kind": "pdf", "path": pdf_file, "page": 1, "rect": [0, 0, 3, 3]}, {"kind": "doc", "path": pdf_file}):
        with pytest.raises(EngineError):
            s.table_scan(source)


# --------------------------------------------------------------------------- cut screenshots
@pytest.mark.parametrize("side", ["bottom", "top"])
@pytest.mark.parametrize("style", ["ruled", "excel"])
@pytest.mark.parametrize("size, row_h", [(14, 28), (18, 36), (18, 30), (28, 56)])
def test_a_screenshot_cut_short_of_its_outer_rule_keeps_the_row(side, style, size, row_h):
    """The upright rules run on past the last level rule: there is still a row there."""
    spec = G.sales(style, total_fill=False, header=0, size=size, row_h=row_h)
    spec.widths = [w * size // 18 for w in G.SALES_W]
    d = G.draw(spec)
    if side == "bottom":
        rgb, boxes = d.rgb[:d.ys[-1] - 1], d.boxes
    else:
        cut = d.ys[0] + 2
        rgb, boxes = d.rgb[cut:], [(a, b - cut, c, e - cut) for a, b, c, e in d.boxes]
    rgb = rgb.copy()
    tables = scan.picture_tables(rgb, G.TruthEngine(G.Drawn(rgb, boxes, d.xs, d.ys)), "auto", lambda s, f: None)
    assert [(t.rows, t.cols) for t in tables] == [(6, 7)]


@pytest.mark.parametrize("style", ["ruled", "excel"])
def test_rules_that_stick_out_with_nothing_between_them_are_not_a_row(style):
    d = G.draw(G.sales(style, total_fill=False, header=0))
    rgb = d.rgb.copy()
    for x in d.xs:
        rgb[d.ys[-1]:d.ys[-1] + 26, x] = rgb[d.ys[2] + 8, d.xs[1]]  # the colour of an upright rule
    tables = scan.picture_tables(rgb, G.TruthEngine(G.Drawn(rgb, d.boxes, d.xs, d.ys)), "auto", lambda s, f: None)
    assert [(t.rows, t.cols) for t in tables] == [(6, 7)]


# --------------------------------------------------------------------------- column letters
def lettered(letters, second, third):
    t = SheetTable(ruled=True, rows=3, cols=len(letters), bounds=[0.0, 0.0, 100.0 * len(letters), 90.0])
    for r, row in enumerate((letters, second, third)):
        t.cells += [SheetCell(r, c, raw=v, box=[100.0 * c, 30.0 * r, 100.0, 30.0]) for c, v in enumerate(row)]
    return t


NAMES = ["Species", "Number", "Type", "HP", "Total", ""]
FIGURES = ["Hopskin", "#002", "Beast", "90", "700", "2"]


@pytest.mark.parametrize("merged", [False, True])
def test_column_letters_without_row_numbers_are_dropped(merged):
    t = lettered(list("BCDE1G"), NAMES, FIGURES)  # one letter misread
    if merged:
        t.cells[-2].cs = 2
        del t.cells[-1]
    [got] = scan._strip_sheet_chrome(t)
    assert got.rows == 2 and [c.raw for c in got.cells if c.r == 0] == NAMES
    assert got.bounds == [0.0, 30.0, 600.0, 60.0]


@pytest.mark.parametrize("letters, second", [
    (list("ABCDEF"), ["12", "15", "9", "30", "7", "8"]),  # headings over figures
    (list("ABCD"), NAMES[:4]),  # too few columns to tell
    (["選項", "A", "B", "C", "D", "E"], NAMES),
    (list("AAAAAA"), NAMES),
])
def test_other_letter_headings_stay(letters, second):
    [got] = scan._strip_sheet_chrome(lettered(letters, second, FIGURES[:len(letters)]))
    assert got.rows == 3

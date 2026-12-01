"""The page picker of SheetTailor: page sizes and pictures, and a region drawn on them."""
import cv2
import numpy as np
import pikepdf
import pytest
import sheetgen as G
from PIL import Image
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from pdftailor_engine.service import Cancelled, EngineError, Session
from pdftailor_engine.sheet import pdf
from test_server import Client


def _plain(path, pages=3):
    c = canvas.Canvas(str(path), pagesize=(595, 842))
    for i in range(pages):
        c.drawString(72, 780, f"page {i + 1}")
        c.showPage()
    c.save()


@pytest.fixture
def plain(tmp_path):
    path = tmp_path / "three.pdf"
    _plain(path)
    with pikepdf.open(path, allow_overwriting_input=True) as pk:
        pk.pages[1].obj["/Rotate"] = 90
        pk.save(path)
    return str(path)


def test_page_sizes_are_the_sizes_shown(plain, tmp_path):
    s = Session(workdir=str(tmp_path / "work"))
    r = s.table_pdf_info(plain)
    assert r["pageCount"] == 3
    assert [(p["page"], round(p["width"]), round(p["height"])) for p in r["pages"]] == [
        (1, 595, 842), (2, 842, 595), (3, 595, 842)]
    assert s.doc is None


def test_pictures_of_pages(plain, tmp_path):
    s = Session(workdir=str(tmp_path / "work"))
    seen = []
    r = s.table_pdf_render(plain, [2, 1], 36, progress=lambda stage, f: seen.append(f) or True)
    assert [i["page"] for i in r["images"]] == [2, 1] and seen[-1] == 1.0 and s.doc is None
    for i, (w, h) in zip(r["images"], [(421, 298), (298, 421)]):
        assert abs(i["width"] - w) <= 1 and abs(i["height"] - h) <= 1 and i["dpi"] == 36
        with Image.open(i["path"]) as im:
            assert im.size == (i["width"], i["height"])
    assert s.table_pdf_render(plain, [1], 9999)["images"][0]["dpi"] == 200
    # the file is not kept open: the user can move or replace it
    import os

    os.replace(plain, plain + ".moved")


def test_a_region_does_not_touch_the_open_editor(plain, tmp_path):
    s = Session(workdir=str(tmp_path / "work"))
    s.open(plain)
    s.table_pdf_render(plain, [1])
    assert s.doc is not None and s.doc.page_count == 3


def test_what_cannot_be_shown_is_said(plain, tmp_path):
    s = Session(workdir=str(tmp_path / "work"))
    with pytest.raises(EngineError, match="沒有第 4 頁"):
        s.table_pdf_render(plain, [4])
    with pytest.raises(Cancelled):
        s.table_pdf_render(plain, [1, 2], progress=lambda *a: False)
    locked = tmp_path / "locked.pdf"
    with pikepdf.open(plain) as pk:
        pk.save(locked, encryption=pikepdf.Encryption(owner="o", user="u"))
    for call in (lambda: s.table_pdf_info(str(locked)),
                 lambda: s.table_scan({"kind": "pdf", "path": str(locked), "page": 1})):
        with pytest.raises(EngineError, match="請先解除密碼"):
            call()


def test_server_commands(plain, tmp_path):
    client = Client(tmp_path)
    try:
        r = client.call(1, "tablePdfInfo", path=plain)
        assert r["ok"] and r["result"]["pageCount"] == 3
        r = client.call(2, "tablePdfRender", path=plain, pages=[3], dpi=36)
        assert r["ok"] and r["result"]["images"][0]["page"] == 3
        r = client.call(3, "tablePdfInfo", path=str(tmp_path / "no.pdf"))
        assert not r["ok"] and r["error"]["code"] == "user"
        r = client.call(4, "tablePdfRender", path=plain)
        assert not r["ok"] and r["error"]["code"] == "bad-request"
    finally:
        client.close()


# --------------------------------------------------------------------------- tilted scans
def test_a_rule_leaning_into_a_cell_is_not_writing():
    from pdftailor_engine.sheet import cells

    picture = np.full((70, 220, 3), 255, np.uint8)
    picture[22:44, 199:200] = 0  # one dot wide, against the side of the cell
    assert cells.cut(picture, (0, 0, 202, 70), 30.0) == []
    picture[22:44, 100:104] = 0  # a figure 1 in the middle is still read
    found, = cells.cut(picture, (0, 0, 202, 70), 30.0)
    assert len(found) == 1
def _tilted(rgb: np.ndarray, degrees: float) -> tuple[np.ndarray, np.ndarray]:
    h, w = rgb.shape[:2]
    m = cv2.getRotationMatrix2D((w / 2, h / 2), degrees, 1.0)
    return cv2.warpAffine(rgb, m, (w, h), flags=cv2.INTER_LINEAR, borderValue=(255, 255, 255)), m


@pytest.mark.parametrize("degrees", [-2.5, 1.2, 2.5])
def test_a_region_follows_the_page_when_it_is_levelled(degrees):
    page = np.full((2000, 1400, 3), 255, np.uint8)
    for y in range(150, 1200, 60):
        page[y:y + 3, 100:1300] = 0
    page[1600:1640, 1100:1160] = (255, 0, 0)  # a mark far from the middle, where turning moves it most
    shown, _m = _tilted(page, degrees)

    def red(im):
        ys, xs = np.nonzero((im[:, :, 0] > 200) & (im[:, :, 1] < 80))
        return xs.min(), ys.min(), xs.max() + 1, ys.max() + 1

    scale = 250 / 72
    x0, y0, x1, y1 = red(shown)
    rect = [(x0 - 4) / scale, (y0 - 4) / scale, (x1 - x0 + 8) / scale, (y1 - y0 + 8) / scale]  # drawn by the user
    level, turn = pdf._deskew(shown)
    assert turn is not None
    moved = pdf._follow(rect, turn, scale)
    assert moved[2:] == rect[2:]
    a, b, c, d = red(level)
    x, y, w, h = [v * scale for v in moved]
    assert x - 1 <= a and y - 1 <= b and c <= x + w + 1 and d <= y + h + 1
    assert pdf._follow(rect, None, scale) == rect and pdf._follow(None, turn, scale) is None


def test_a_region_of_a_tilted_scan_reads_the_whole_table(tmp_path):
    if not G.HAVE_FONT:
        pytest.skip("test font is not installed")
    try:
        from pdftailor_engine.ocr.rapid import RapidOcr

        RapidOcr()
    except Exception as ex:
        pytest.skip(f"PP-OCR is not available: {ex}")
    spec = G.sales("ruled", total_fill=False, size=22, row_h=46)
    spec.widths = [w * 22 // 18 for w in G.SALES_W]
    table = G.draw(spec).rgb
    dpi = 200
    page = np.full((int(842 / 72 * dpi), int(595 / 72 * dpi), 3), 255, np.uint8)
    h, w = table.shape[:2]
    left, top = (page.shape[1] - w) // 2, 1950
    page[top:top + h, left:left + w] = table
    shown, m = _tilted(page, 2.5)
    picture = tmp_path / "page.png"
    Image.fromarray(shown).save(picture)
    path = tmp_path / "scan.pdf"
    c = canvas.Canvas(str(path), pagesize=(595, 842))
    c.drawImage(ImageReader(str(picture)), 0, 0, 595, 842)
    c.save()
    corners = np.array([(x, y, 1) for x in (left + 25, left + w - 25) for y in (top + 25, top + h - 25)]) @ m.T
    (x0, y0), (x1, y1) = corners.min(axis=0) - 8, corners.max(axis=0) + 8
    pt = 72 / dpi
    s = Session(workdir=str(tmp_path / "work"))
    r = s.table_scan({"kind": "pdf", "path": str(path), "page": 1,
                      "rect": [x0 * pt, y0 * pt, (x1 - x0) * pt, (y1 - y0) * pt]})
    found, = r["tables"]
    assert (found["rows"], found["cols"]) == (len(spec.rows), len(spec.widths))
    # the outer columns are the ones a region left behind by the turning would cut
    got = {(c["r"], c["c"]): c["raw"].replace(" ", "") for c in found["cells"]}
    for c in (0, len(spec.widths) - 1):
        want = [row[c].replace(" ", "") for row in spec.rows if not row[c].startswith("###")]
        assert [got[r, c] for r, row in enumerate(spec.rows) if not row[c].startswith("###")] == want

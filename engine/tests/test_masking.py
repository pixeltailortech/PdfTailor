"""個資遮碼: detection rules and masking of PDF, Word and Excel files."""

import os
import re
import zipfile

import pytest

from pdftailor_engine import pii
from pdftailor_engine.ocr.tesseract import find_tesseract

import docfix

# Fake data only. A123456789 / A800000014 pass the ID check digit; 4111 1111 1111 1111 passes Luhn.
ID = "A123456789"


def types_of(text, **kw):
    return [(h.type, h.text) for h in pii.find(text, **kw)]


# --------------------------------------------------------------------------- detection
def test_ids_need_a_valid_check_digit():
    assert pii.tw_id_valid("A123456789") and pii.tw_id_valid("A800000014")
    assert not pii.tw_id_valid("A123456788")
    assert types_of("身分證 A123456789、錯誤 A123456788") == [("id", "A123456789")]
    assert types_of("ａ１２３４５６７８９") == [("id", "ａ１２３４５６７８９")]  # full-width forms


def test_contact_details():
    got = types_of("手機 0912-345-678，電話 (02)2345-6789 轉 123，Email: wang.xm@example.com.tw")
    assert got == [("mobile", "0912-345-678"), ("phone", "(02)2345-6789 轉 123"), ("email", "wang.xm@example.com.tw")]


def test_numbers_with_a_label_only():
    got = types_of("帳號：012-34567890123；護照號碼：312345678；健保卡號 0000 1234 5678；出生日期：民國75年3月4日")
    assert [t for t, _ in got] == ["bank", "passport", "nhi", "birthday"]
    # the same digits without a label are left alone
    assert types_of("訂單 34567890123，金額 1,234,567 元，日期 2026/11/23") == []


def test_cards_pass_luhn():
    assert types_of("卡號 4111 1111 1111 1111") == [("card", "4111 1111 1111 1111")]
    assert types_of("流水號 4111 1111 1111 1112") == []


def test_addresses():
    assert types_of("住址：台北市中正區重慶南路一段122號3樓。") == [("address", "台北市中正區重慶南路一段122號3樓")]
    assert types_of("新北市板橋區文化路一段188巷44號") == [("address", "新北市板橋區文化路一段188巷44號")]


def test_names_after_labels_and_before_titles():
    assert types_of("立約人：王小明（身分證字號：A123456789）") == [("name", "王小明"), ("id", ID)]
    assert types_of("陳美玲小姐與張簡志明先生") == [("name", "陳美玲"), ("name", "張簡志明")]
    assert types_of("姓名 李大同 性別 男") == [("name", "李大同")]
    assert types_of("王小姐您好，本公司產品說明") == []


def test_chosen_types_and_custom_terms():
    text = "立約人：王小明，手機 0912-345-678，案號 KH-2026-001"
    assert types_of(text, types=["mobile"]) == [("mobile", "0912-345-678")]
    assert ("custom", "KH-2026-001") in types_of(text, terms=["KH-2026-001"])
    assert types_of("統一編號：04595257", types=["ubn"]) == [("ubn", "04595257")]
    assert types_of("統一編號：04595257") == []  # off by default: a company, not a person


def test_masking_keeps_widths():
    text = "立約人：王小明 A123456789"
    hits = pii.find(text)
    assert pii.mask_text(text, hits) == "立約人：＊＊＊ **********"
    assert "A123" not in pii.context(text, hits[1], hits)


def test_column_headers():
    assert pii.column_type(" 姓 名 ") == "name"
    assert pii.column_type("身分證字號") == "id"
    assert pii.column_type("金額") is None
    assert pii.looks_like_value("name", "王小明") and not pii.looks_like_value("name", "同上")


# --------------------------------------------------------------------------- Word
def _docx(path):
    from docx import Document

    d = Document()
    p = d.add_paragraph()
    # Word splits text into runs anywhere; an ID across two runs must still be found
    p.add_run("立約人：王小明，身分證字號：A12345")
    p.add_run("6789").bold = True
    p.add_run("，本段其他文字保留。")
    t = d.add_table(rows=3, cols=3)
    for c, v in zip(t.rows[0].cells, ["姓名", "部門", "備註"]):
        c.text = v
    for c, v in zip(t.rows[1].cells, ["陳美玲", "資訊部", "無"]):
        c.text = v
    for c, v in zip(t.rows[2].cells, ["林志明", "業務部", "手機 0912-345-678"]):
        c.text = v
    d.sections[0].header.paragraphs[0].text = "聯絡人：張大華 02-2345-6789"
    d.add_paragraph("一般段落，沒有個資。")
    d.core_properties.author = "承辦人：林志玲"
    d.save(path)
    return path


def _all_xml(path):
    with zipfile.ZipFile(path) as z:
        return "".join(z.read(n).decode("utf-8", "ignore") for n in z.namelist() if n.endswith(".xml") or n.endswith(".rels"))


def test_word_is_masked_everywhere(tmp_path):
    from pdftailor_engine.masking import mask_docx

    src = _docx(str(tmp_path / "a.docx"))
    out = str(tmp_path / "b.docx")
    r = mask_docx(src, out, pii.DEFAULT_TYPES, [])
    xml = _all_xml(out)
    for secret in ["王小明", "12345", "6789", "陳美玲", "林志明", "0912-345-678", "張大華", "2345-6789", "林志玲"]:
        assert secret not in xml, secret
    for kept in ["立約人：", "本段其他文字保留", "資訊部", "業務部", "一般段落，沒有個資。", "姓名"]:
        assert kept in xml, kept
    kinds = sorted(f.type for f in r.found)
    assert kinds == sorted(["name", "id", "name", "name", "mobile", "name", "phone", "name"])
    table = [f for f in r.found if f.method == "表格欄位"]
    assert {f.text for f in table} == {"陳美玲", "林志明"}
    assert any(f.location.startswith("頁首") for f in r.found)
    from docx import Document

    d = Document(out)  # still a valid document
    assert d.paragraphs[0].text.startswith("立約人：＊＊＊，身分證字號：**********")
    assert d.paragraphs[0].runs[1].bold  # formatting kept


def test_word_tracked_deletions_and_links(tmp_path):
    from pdftailor_engine.masking import mask_docx

    src = _docx(str(tmp_path / "a.docx"))
    # add a tracked deletion and a mailto link by hand
    with zipfile.ZipFile(src) as z:
        files = {n: z.read(n) for n in z.namelist()}
    doc = files["word/document.xml"].decode()
    doc = doc.replace("</w:body>", '<w:p><w:del w:id="1" w:author="x" w:date="2026-01-01T00:00:00Z"><w:r><w:delText>手機 0987-654-321</w:delText></w:r></w:del></w:p></w:body>')
    files["word/document.xml"] = doc.encode()
    rels = files["word/_rels/document.xml.rels"].decode()
    rels = rels.replace("</Relationships>", '<Relationship Id="rIdX" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" Target="mailto:wang.xm@example.com.tw" TargetMode="External"/></Relationships>')
    files["word/_rels/document.xml.rels"] = rels.encode()
    with zipfile.ZipFile(src, "w") as z:
        for n, b in files.items():
            z.writestr(n, b)
    out = str(tmp_path / "b.docx")
    mask_docx(src, out, pii.DEFAULT_TYPES, [])
    xml = _all_xml(out)
    assert "0987-654-321" not in xml and "wang.xm@example.com.tw" not in xml


# --------------------------------------------------------------------------- Excel
_CT = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
<Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>
</Types>"""
_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>
</Relationships>"""
_WB = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
<sheets><sheet name="客戶名冊" sheetId="1" r:id="rId1"/></sheets></workbook>"""
_WB_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>
<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/>
</Relationships>"""
_SST = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="8" uniqueCount="8">
<si><t>姓名</t></si><si><t>身分證字號</t></si><si><t>備註</t></si><si><t>王小明</t></si>
<si><t>A123456789</t></si><si><r><t>手機 0912-</t></r><r><rPr><b/></rPr><t>345-678</t></r></si><si><t>陳美玲</t></si><si><t>卡號</t></si>
</sst>"""
_SHEET = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>
<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c><c r="C1" t="s"><v>2</v></c><c r="D1" t="s"><v>7</v></c></row>
<row r="2"><c r="A2" t="s"><v>3</v></c><c r="B2" t="s"><v>4</v></c><c r="C2" t="s"><v>5</v></c><c r="D2"><v>4111111111111111</v></c></row>
<row r="3"><c r="A3" t="s"><v>6</v></c><c r="B3" t="inlineStr"><is><t>A800000014</t></is></c><c r="C3" t="str"><f>"住址：台北市中正區重慶南路一段122號"</f><v>住址：台北市中正區重慶南路一段122號</v></c><c r="D3"><v>12345</v></c></row>
</sheetData><headerFooter><oddFooter>&amp;C承辦人：林志玲</oddFooter></headerFooter></worksheet>"""


def _xlsx(path, pivot=False):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("[Content_Types].xml", _CT)
        z.writestr("_rels/.rels", _RELS)
        z.writestr("xl/workbook.xml", _WB)
        z.writestr("xl/_rels/workbook.xml.rels", _WB_RELS)
        z.writestr("xl/sharedStrings.xml", _SST)
        z.writestr("xl/worksheets/sheet1.xml", _SHEET)
        if pivot:
            z.writestr("xl/pivotCache/pivotCacheRecords1.xml",
                       '<?xml version="1.0"?><pivotCacheRecords xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                       '<r><s v="A123456789"/><n v="1"/></r></pivotCacheRecords>')
    return path


def test_excel_cells_are_masked(tmp_path):
    from pdftailor_engine.masking import mask_xlsx

    src = _xlsx(str(tmp_path / "a.xlsx"), pivot=True)
    out = str(tmp_path / "b.xlsx")
    r = mask_xlsx(src, out, pii.DEFAULT_TYPES + ["card"], [])
    xml = _all_xml(out)
    for secret in ["王小明", "陳美玲", ID, "A800000014", "0912-", "345-678", "重慶南路", "4111111111111111", "林志玲"]:
        assert secret not in xml, secret
    for kept in ["姓名", "身分證字號", "備註", "手機 ", "12345", "住址："]:
        assert kept in xml, kept
    locs = {f.location for f in r.found}
    assert {"客戶名冊!A2", "客戶名冊!B2", "客戶名冊!C2", "客戶名冊!D2", "客戶名冊!A3", "客戶名冊!B3", "客戶名冊!C3"} <= locs
    assert any("樞紐" in f.location for f in r.found)
    assert any(f.method == "表格欄位" and f.text == "王小明" for f in r.found)
    with zipfile.ZipFile(out) as z:  # the card number became a text cell
        sheet = z.read("xl/worksheets/sheet1.xml").decode()
    assert re.search(r'<c r="D2" t="inlineStr"><is><t>\*{16}</t></is></c>', sheet)


# --------------------------------------------------------------------------- PDF
def _text_pdf(path):
    from reportlab.pdfgen import canvas

    c = canvas.Canvas(path, pagesize=(docfix.W, docfix.H))
    c.setFont("CJK", 12)
    y = docfix.H - 100
    for t in ["立約人：王小明（身分證字號：A123456789）同意下列條款。", "聯絡電話 0912-345-678，Email：wang.xm@example.com.tw",
              "住址：台北市中正區重慶南路一段122號3樓，本文不應消失。", "金額 1,234,567 元，日期 2026/11/23。"]:
        c.drawString(72, y, t)
        y -= 24
    c.setAuthor("承辦人：林志玲")
    c.showPage()
    c.save()
    return path


def _texts(path):
    from pdftailor_engine.masking import _page_texts

    return _page_texts(path)


def test_pdf_text_is_cut_out_glyph_by_glyph(tmp_path):
    from pdftailor_engine.service import Session

    src = _text_pdf(str(tmp_path / "a.pdf"))
    out = str(tmp_path / "b.pdf")
    s = Session()
    try:
        r = s.mask_file(src, out)
    finally:
        s.dispose()
    text = _texts(out)[0]
    for secret in ["王小明", ID, "0912", "wang.xm", "重慶南路", "122號"]:
        assert secret not in text, secret
    # the rest of every line is still real, selectable text
    for kept in ["立約人", "身分證字號", "同意下列條款", "聯絡電話", "本文不應消失", "1,234,567"]:
        assert kept in text, kept
    assert r["counts"] == {"name": 2, "id": 1, "mobile": 1, "email": 1, "address": 1}
    assert "original" not in r["found"][0]
    import pikepdf

    with pikepdf.open(out) as pdf:
        assert "林志玲" not in str(pdf.docinfo.get("/Author", ""))
    # black where the ID was
    import pypdfium2 as pdfium

    import numpy as np

    img = np.asarray(pdfium.PdfDocument(out)[0].render(scale=2).to_pil().convert("L"))
    assert img[100 * 2 - 30 : 100 * 2, 72 * 2 + 300 : 72 * 2 + 420].min() == 0


def test_original_values_only_when_asked(tmp_path):
    from pdftailor_engine.service import Session

    src = _text_pdf(str(tmp_path / "a.pdf"))
    s = Session()
    try:
        r = s.mask_file(src, str(tmp_path / "b.pdf"), types=["id"], keep_original=True)
    finally:
        s.dispose()
    assert [f["original"] for f in r["found"]] == [ID]


def test_bad_input_is_a_user_error(tmp_path):
    from pdftailor_engine.service import EngineError, Session

    p = tmp_path / "x.docx"
    p.write_bytes(b"not a zip")
    s = Session()
    try:
        with pytest.raises(EngineError, match="損壞"):
            s.mask_file(str(p), str(tmp_path / "y.docx"))
        assert not (tmp_path / "y.docx").exists()
        txt = tmp_path / "x.txt"
        txt.write_text("x")
        with pytest.raises(EngineError, match="不支援"):
            s.mask_file(str(txt), str(tmp_path / "y.txt"))
    finally:
        s.dispose()


def _cjk_font():
    import glob

    for pat in [r"C:\Windows\Fonts\msjh.ttc", "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", "/usr/share/fonts/**/NotoSansCJK*.ttc"]:
        hits = glob.glob(pat, recursive=True)
        if hits:
            return hits[0]
    return None


@pytest.mark.skipif(find_tesseract() is None or _cjk_font() is None, reason="needs an OCR engine and a CJK font")
def test_scanned_pdf_pixels_are_rewritten(tmp_path):
    from PIL import Image, ImageDraw, ImageFont
    from reportlab.pdfgen import canvas

    from pdftailor_engine.service import Session

    im = Image.new("RGB", (2480, 700), "white")
    d = ImageDraw.Draw(im)
    f = ImageFont.truetype(_cjk_font(), 60)
    d.text((150, 150), "身分證字號：A123456789", font=f, fill="black")
    d.text((150, 400), "本行沒有個資，應保留。", font=f, fill="black")
    png = str(tmp_path / "scan.png")
    im.save(png)
    src = str(tmp_path / "scan.pdf")
    c = canvas.Canvas(src, pagesize=(595.3, 168))
    c.drawImage(png, 0, 0, 595.3, 168)
    c.showPage()
    c.save()
    out = str(tmp_path / "out.pdf")
    s = Session()
    try:
        r = s.mask_file(src, out, types=["id"])
    finally:
        s.dispose()
    assert r["counts"].get("id") == 1 and r["found"][0]["method"] == "ocr"
    import pypdfium2 as pdfium

    import numpy as np

    pg = np.asarray(pdfium.PdfDocument(out)[0].render(scale=300 / 72).to_pil().convert("L"))
    id_area = pg[165:205, 540:850]  # where "A123456789" was drawn
    assert (id_area < 40).mean() > 0.95  # solid black
    keep = pg[400:470, 150:1200]
    assert keep.min() < 100 and keep.max() > 200  # the clean line is still there


# --------------------------------------------------------------------------- names: rules and statistics
def _names(text):
    from pdftailor_engine import names as nm

    return [(h.name, h.level) for h in nm.find_names(pii.fold(text))]


@pytest.mark.parametrize("text,expected", [
    ("原告 陳美玲，被告 林志明、張家豪。", [("陳美玲", "high"), ("林志明", "high"), ("張家豪", "high")]),
    ("書記官 黃淑芬", [("黃淑芬", "high")]),
    ("姓  名：王 小 明    性別：男", [("王小明", "high")]),  # a form that spaces out the characters
    ("張簡志明先生與歐陽淑惠女士出席。", [("張簡志明", "high"), ("歐陽淑惠", "high")]),
    ("王小明（A123456789）", [("王小明", "high")]),
    ("承辦人：陳怡君　分機 123", [("陳怡君", "high")]),
    ("受文者：林志玲", [("林志玲", "high")]),
    ("申請人：瓦歷斯·諾幹", [("瓦歷斯·諾幹", "high")]),
    ("English Name: WANG, HSIAO-MING", [("WANG, HSIAO-MING", "high")]),
    ("本案由李建宏負責，並請蔡雅婷協助。", [("李建宏", "medium"), ("蔡雅婷", "medium")]),
])
def test_names_found(text, expected):
    assert _names(text) == expected


@pytest.mark.parametrize("text", [
    "林業經理表示，陳列架已送達高雄。", "王經理請大家準時出席。", "許多人認為方案可行，周末再議。",
    "黃金價格上漲，陳先生表示…", "高雄市政府與方便麵公司", "簡單來說，方式不變。",
])
def test_words_that_start_with_a_surname_are_not_names(text):
    assert _names(text) == []


def test_name_scores_follow_the_statistics():
    from pdftailor_engine import names as nm

    assert nm.score("陳淑芬") == 1.0  # the most common surname and a top-ten given name
    assert nm.score("錢家豪") > 0.5 > nm.score("錢阿土")
    assert nm.score("林業") < 0.2 and nm.score("陳列") < 0.2
    assert nm.score("王的") == 0


def test_known_names_with_spaces_and_given_name():
    from pdftailor_engine import names as nm

    text = "王 小 明與小明，以及陳小明"
    hits = nm.find_known(text, {"王小明": "x"}, given_only=True)
    assert [(text[s:e], src) for s, e, _n, src in hits] == [("王 小 明", "x"), ("小明", "名字（簡稱）")]
    assert nm.find_known(text, {"王小明": "x"}) == [(0, 5, "王小明", "x")]


# --------------------------------------------------------------------------- review: scan, count, mask
def _two_docs(tmp_path):
    from docx import Document

    a = Document()
    a.add_paragraph("立約人：王小明，身分證字號：A123456789。")
    a.add_paragraph("林業經理說明產品規格。")  # an ordinary word, not offered as a name
    t = a.add_table(rows=2, cols=2)
    t.rows[0].cells[0].text, t.rows[0].cells[1].text = "姓名", "部門"
    t.rows[1].cells[0].text, t.rows[1].cells[1].text = "陳美玲", "資訊部"
    a.save(tmp_path / "a.docx")
    b = Document()
    b.add_paragraph("會議中王小明說明進度，陳美玲補充，小明另行回報。")  # no labels at all
    b.add_paragraph("本案由李建宏負責。")
    b.save(tmp_path / "b.docx")
    return str(tmp_path / "a.docx"), str(tmp_path / "b.docx")


def test_scan_offers_candidates_and_counts_them_across_files(tmp_path):
    from pdftailor_engine.service import Session

    a, b = _two_docs(tmp_path)
    s = Session()
    try:
        ra = s.mask_scan(a)
        rb = s.mask_scan(b)
        cands = {c["name"]: c for c in ra["names"] + rb["names"]}
        assert cands["王小明"]["level"] == "high" and cands["王小明"]["source"] == "標籤「立約人」"
        assert cands["陳美玲"]["source"] == "表格姓名欄"
        assert cands["李建宏"]["level"] == "medium"
        assert "林業" not in cands
        assert ra["counts"] == {"id": 1}
        assert not (tmp_path / "a_out.docx").exists()  # scanning writes nothing
        counts = s.mask_count([a, b], ["王小明", "陳美玲"])["names"]
        assert counts["王小明"]["count"] == 2 and counts["王小明"]["files"] == {a: 1, b: 1}
        assert counts["陳美玲"]["count"] == 2
        assert "【王小明】" in counts["王小明"]["contexts"][0]["context"]
    finally:
        s.dispose()


def test_confirmed_names_are_masked_everywhere_and_only_those(tmp_path):
    from docx import Document

    from pdftailor_engine.service import Session

    a, b = _two_docs(tmp_path)
    s = Session()
    try:
        s.mask_scan(a)
        s.mask_scan(b)
        names = {"王小明": "標籤「立約人」", "陳美玲": "表格姓名欄"}  # 李建宏 left unticked
        out = str(tmp_path / "b_out.docx")
        r = s.mask_file(b, out, names=names, given_only=True)
        text = "\n".join(p.text for p in Document(out).paragraphs)
        assert "王小明" not in text and "陳美玲" not in text and "小明" not in text
        assert "李建宏" in text  # the reviewer said no
        assert sorted(f["method"] for f in r["found"]) == sorted(["名字（簡稱）", "表格姓名欄", "標籤「立約人」"])
        out_a = str(tmp_path / "a_out.docx")
        s.mask_file(a, out_a, names={"王小明": "x"})  # 陳美玲 unticked: its column must not mask it anyway
        cells = Document(out_a).tables[0].rows[1].cells
        assert cells[0].text == "陳美玲"
        s.mask_forget()
        assert s.mask_count([a], ["王小明"])["names"]["王小明"]["count"] == 0
    finally:
        s.dispose()


def test_pdf_review_flow(tmp_path):
    from pdftailor_engine.service import Session

    src = _text_pdf(str(tmp_path / "a.pdf"))
    s = Session()
    try:
        scan = s.mask_scan(src)
        # the author in the document properties ("承辦人：林志玲") is offered too
        assert sorted(c["name"] for c in scan["names"]) == ["林志玲", "王小明"]
        assert scan["counts"].get("id") == 1
        out = str(tmp_path / "b.pdf")
        r = s.mask_file(src, out, names={"王小明": "標籤「立約人」"})
        text = _texts(out)[0]
        assert "王小明" not in text and ID not in text and "立約人" in text
        assert any(f["type"] == "name" and f["method"] == "標籤「立約人」" for f in r["found"])
    finally:
        s.dispose()


def test_form_rows_label_left_value_right(tmp_path):
    """Word forms put "作者姓名" in one cell and the name (with a note) in the next."""
    from docx import Document

    from pdftailor_engine.masking import mask_docx

    d = Document()
    t = d.add_table(rows=3, cols=2)
    for row, (k, v) in zip(t.rows, [("作 者 姓 名：", "王大明（範例作者）"), ("聯絡電話", "02-2345-6789"), ("部門", "資訊部")]):
        row.cells[0].text, row.cells[1].text = k, v
    head = d.add_table(rows=2, cols=2)  # a header row is not a label/value pair
    head.rows[0].cells[0].text, head.rows[0].cells[1].text = "姓名", "部門"
    head.rows[1].cells[0].text, head.rows[1].cells[1].text = "林志明", "業務部"
    src, out = str(tmp_path / "a.docx"), str(tmp_path / "b.docx")
    d.save(src)
    r = mask_docx(src, out, pii.DEFAULT_TYPES, [])
    o = Document(out)
    assert o.tables[0].rows[0].cells[1].text == "＊＊＊（範例作者）"
    assert "2345" not in o.tables[0].rows[1].cells[1].text
    assert o.tables[0].rows[2].cells[1].text == "資訊部"
    assert [c.text for c in o.tables[1].rows[0].cells] == ["姓名", "部門"]
    assert o.tables[1].rows[1].cells[0].text == "＊＊＊" and o.tables[1].rows[1].cells[1].text == "業務部"
    assert any(f.method == "表格欄位" and f.text == "王大明" for f in r.found)

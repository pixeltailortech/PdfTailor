"""個資遮碼: masking personal data in PDF, Word (.docx) and Excel (.xlsx) files.

Masking here means the data is gone from the output file, not hidden:

* PDF — every hit gets a black box. Under it the glyphs are cut out of the text
  (``glyphredact``; the rest of the line stays), and on scanned pages the pixels are
  rewritten black (``erase``). The output is read back afterwards; a hit whose text can
  still be extracted is removed again the blunt way (whole text runs) and reported.
  Form-field values, annotation texts and the document information are masked as text.
* Word / Excel — the characters are replaced by ＊ (wide) or * (narrow) in the XML of
  every part that holds text: body, tables, headers and footers, footnotes, comments,
  tracked deletions, field codes and mailto links; in Excel also inline strings, formula
  results, comments, chart caches and pivot-table caches (which keep a copy of the data).

The original is never written to. What was masked is returned per hit — type, page or
cell, and the text around it with the hit masked — for the shell's CSV log; the original
value only when ``keep_original`` asks for it.
"""

from __future__ import annotations

import contextvars
import io
import os
import re
import zipfile
from dataclasses import dataclass, field
from typing import Any, Callable

from lxml import etree

from . import pii
from .pii import Hit

Progress = Callable[[str, float], bool]

PDF_EXTS = (".pdf",)
WORD_EXTS = (".docx", ".docm")
EXCEL_EXTS = (".xlsx", ".xlsm")
SUPPORTED = PDF_EXTS + WORD_EXTS + EXCEL_EXTS


class MaskError(Exception):
    pass


@dataclass
class Found:
    type: str
    page: str  # page number, or "" when the format has none
    location: str
    text: str  # what was there
    context: str  # the surroundings, masked
    method: str  # text | ocr | table | annotation | metadata | …
    note: str = ""

    def to_json(self, keep_original: bool) -> dict[str, Any]:
        d = {
            "type": self.type, "label": pii.TYPES.get(self.type, self.type), "page": self.page,
            "location": self.location, "length": len(self.text), "context": self.context,
            "method": self.method, "note": self.note,
        }
        if keep_original:
            d["original"] = self.text
        return d


@dataclass
class MaskResult:
    out_path: str
    found: list[Found] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    pages: int = 0

    def to_json(self, keep_original: bool) -> dict[str, Any]:
        counts: dict[str, int] = {}
        for f in self.found:
            counts[f.type] = counts.get(f.type, 0) + 1
        return {
            "outPath": self.out_path, "pages": self.pages, "count": len(self.found), "counts": counts,
            "found": [f.to_json(keep_original) for f in self.found], "notes": self.notes,
        }


def _check(progress: Progress | None, stage: str, f: float) -> None:
    if progress is not None and progress(stage, f) is False:
        from .service import Cancelled

        raise Cancelled()


# ====================================================================================
# Office files: text in XML parts
# ====================================================================================
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
C = "{http://schemas.openxmlformats.org/drawingml/2006/chart}"
R_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
PKG_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"


class _Pieces:
    """The text of one paragraph (or cell) as it is split over XML nodes.

    Each piece is a node whose ``.text`` (or an attribute) holds part of the paragraph;
    virtual pieces (a tab, a line break) add a separator character that maps to no node.
    """

    def __init__(self) -> None:
        self.nodes: list[tuple[Any, str | None, int, int]] = []  # (element, attribute or None, start, end)
        self.parts: list[str] = []
        self.length = 0

    def add(self, el, attr: str | None = None) -> None:
        val = (el.get(attr) if attr else el.text) or ""
        self.nodes.append((el, attr, self.length, self.length + len(val)))
        self.parts.append(val)
        self.length += len(val)

    def sep(self, ch: str) -> None:
        self.parts.append(ch)
        self.length += len(ch)

    @property
    def text(self) -> str:
        return "".join(self.parts)

    def mask(self, spans: list[tuple[int, int]]) -> None:
        for el, attr, a, b in self.nodes:
            val = (el.get(attr) if attr else el.text) or ""
            chars = list(val)
            hit = False
            for s, e in spans:
                for i in range(max(a, s), min(b, e)):
                    chars[i - a] = pii.mask_char(chars[i - a])
                    hit = True
            if hit:
                if attr:
                    el.set(attr, "".join(chars))
                else:
                    el.text = "".join(chars)


@dataclass
class Unit:
    """One stretch of text as a scan sees it, with where it is."""

    text: str
    page: str
    location: str
    method: str
    forced: str | None = None  # the column header says what the whole text is


@dataclass
class _Run:
    names: dict[str, str] | None = None  # confirmed names (name → source); None: detect
    given_only: bool = False  # also "小明" for 王小明
    collect: list[Unit] | None = None  # scanning: record the text, mask and write nothing


_RUN: contextvars.ContextVar[_Run] = contextvars.ContextVar("pdftailor_mask_run", default=_Run())


def _hits(text: str, types: list[str], terms: list[str]) -> list[Hit]:
    r = _RUN.get()
    return pii.find(text, types, terms, names=r.names, given_only=r.given_only) if text.strip() else []


def _forced(kind: str | None) -> str | None:
    # with a confirmed list, a "姓名" column was already offered name by name; unticked stays unmasked
    return None if kind == "name" and _RUN.get().names is not None else kind


def _found_from(hits: list[Hit], text: str, page: str, location: str, method: str) -> list[Found]:
    return [Found(h.type, page, location, h.text, pii.context(text, h, hits), h.source or method) for h in hits]


def _apply(pieces: _Pieces, types, terms, page: str, location: str, method: str, forced: str | None = None) -> list[Found]:
    """Finds and masks personal data in one run of pieces. ``forced``: the whole text is of
    that type (a cell under a "姓名" header)."""
    text = pieces.text
    run = _RUN.get()
    if run.collect is not None:
        if text.strip():
            run.collect.append(Unit(text, page, location, method, forced))
        return []
    forced = _forced(forced)
    hits = _hits(text, types, terms)
    span = pii.forced_span(forced, text) if forced and text.strip() else None
    if span:
        whole = Hit(forced, span[0], span[1], text[span[0] : span[1]])  # type: ignore[arg-type]
        hits = [h for h in hits if h.end <= whole.start or h.start >= whole.end] + [whole]
        hits.sort(key=lambda h: h.start)
    if not hits:
        return []
    pieces.mask([(h.start, h.end) for h in hits])
    out = _found_from(hits, text, page, location, method)
    if span:
        for f, h in zip(out, hits):
            if h.type == forced and (h.start, h.end) == span:
                f.method = "表格欄位"
    return out


def _rewrite_zip(src: str, out: str, changed: dict[str, bytes]) -> None:
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(out, "w") as zout:
        for info in zin.infolist():
            data = changed.get(info.filename)
            if data is None:
                data = zin.read(info.filename)
            zi = zipfile.ZipInfo(info.filename, info.date_time)
            zi.compress_type = info.compress_type
            zi.external_attr = info.external_attr
            zout.writestr(zi, data)


def _xml(data: bytes):
    parser = etree.XMLParser(resolve_entities=False, remove_blank_text=False, huge_tree=True)
    return etree.fromstring(data, parser)


def _dump(root) -> bytes:
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def _mask_core_props(z: zipfile.ZipFile, changed: dict[str, bytes], types, terms, found: list[Found]) -> None:
    name = "docProps/core.xml"
    if name not in z.namelist():
        return
    root = _xml(z.read(name))
    hit = False
    for el in root:
        if el.text and el.text.strip():
            p = _Pieces()
            p.add(el)
            f = _apply(p, types, terms, "", "文件摘要資訊", "metadata")
            if f:
                found.extend(f)
                hit = True
    if hit:
        changed[name] = _dump(root)


def _mask_rels(z: zipfile.ZipFile, prefix: str, changed: dict[str, bytes], types, terms, found: list[Found]) -> None:
    """mailto: and other external link targets that carry personal data."""
    for name in z.namelist():
        if not (name.startswith(prefix) and name.endswith(".rels")):
            continue
        root = _xml(z.read(name))
        hit = False
        for rel in root.iter(PKG_REL + "Relationship"):
            if rel.get("TargetMode") != "External":
                continue
            p = _Pieces()
            p.add(rel, "Target")
            f = _apply(p, types, terms, "", "超連結", "link")
            if f:
                found.extend(f)
                hit = True
        if hit:
            changed[name] = _dump(root)


# ------------------------------------------------------------------------------- Word
_W_TEXT = {W + "t", W + "delText", W + "instrText"}


def _w_paragraph(p) -> _Pieces:
    pieces = _Pieces()
    for el in p.iter():
        if el is p:
            continue
        # text of a paragraph nested in a text box belongs to that paragraph, not this one
        owner = next(el.iterancestors(W + "p"), None)
        if owner is not p:
            continue
        if el.tag in _W_TEXT:
            pieces.add(el)
        elif el.tag == W + "tab":
            pieces.sep("\t")
        elif el.tag in (W + "br", W + "cr"):
            pieces.sep("\n")
    return pieces


def _cell_text(tc) -> str:
    return "".join(t.text or "" for t in tc.iter(W + "t"))


def mask_docx(src: str, out: str, types: list[str], terms: list[str], progress: Progress | None = None) -> MaskResult:
    res = MaskResult(out)
    changed: dict[str, bytes] = {}
    with zipfile.ZipFile(src) as z:
        names = z.namelist()
        parts = [n for n in names if re.fullmatch(r"word/(document|header\d*|footer\d*|footnotes|endnotes|comments\w*)\.xml", n)]
        parts.sort(key=lambda n: (n != "word/document.xml", n))
        for k, name in enumerate(parts):
            _check(progress, "mask", 0.1 + 0.8 * k / max(1, len(parts)))
            root = _xml(z.read(name))
            kind = re.match(r"word/([a-z]+)", name).group(1)  # type: ignore[union-attr]
            where = {"document": "內文", "header": "頁首", "footer": "頁尾", "footnotes": "註腳", "endnotes": "章節附註", "comments": "註解"}.get(kind, kind)
            body = kind == "document"

            # columns of tables whose header names a kind of personal data
            forced_cell: dict[Any, str] = {}
            for tbl in root.iter(W + "tbl"):
                rows = [tr for tr in tbl.iterchildren(W + "tr")]
                # a form has its labels down the first column ("姓名 | 王小明", "電話 | …");
                # a list has them across the first row ("姓名 | 部門" over the people)
                first = [next(tr.iterchildren(W + "tc"), None) for tr in rows]
                labelled = sum(1 for tc in first if tc is not None and pii.column_type(_cell_text(tc), types))
                form = len(rows) == 1 or labelled >= max(2, len(rows) / 2)
                for tr in rows if form else rows[1:]:
                    tcs = list(tr.iterchildren(W + "tc"))
                    for left, right in zip(tcs, tcs[1:]):
                        kind = pii.column_type(_cell_text(left), types)
                        if kind and pii.column_type(_cell_text(right), types) is None:
                            forced_cell.setdefault(right, kind)
                if form or len(rows) < 2:
                    continue
                head = [pii.column_type(_cell_text(tc), types) for tc in rows[0].iterchildren(W + "tc")]
                if not any(head):
                    continue
                for tr in rows[1:]:
                    for ci, tc in enumerate(tr.iterchildren(W + "tc")):
                        if ci < len(head) and head[ci]:
                            forced_cell.setdefault(tc, head[ci])  # type: ignore[arg-type]

            page = 1
            hit = False
            para_no = 0
            for el in root.iter(W + "p", W + "lastRenderedPageBreak", W + "br"):
                if el.tag == W + "lastRenderedPageBreak" or (el.tag == W + "br" and el.get(W + "type") == "page"):
                    page += 1
                    continue
                if el.tag != W + "p":
                    continue
                para_no += 1
                tc = next(el.iterancestors(W + "tc"), None)
                forced = forced_cell.get(tc) if tc is not None else None
                if tc is not None:
                    tr = tc.getparent()
                    tbl = tr.getparent() if tr is not None else None
                    ri = list(tbl.iterchildren(W + "tr")).index(tr) + 1 if tbl is not None else 0
                    ci = list(tr.iterchildren(W + "tc")).index(tc) + 1 if tr is not None else 0
                    loc = f"{where}表格 第 {ri} 列第 {ci} 欄"
                else:
                    loc = f"{where}第 {para_no} 段"
                f = _apply(_w_paragraph(el), types, terms, str(page) if body else "", loc, "text", forced)
                if f:
                    res.found.extend(f)
                    hit = True
            if body:
                res.pages = page
            if hit:
                changed[name] = _dump(root)
        _mask_rels(z, "word/", changed, types, terms, res.found)
        _mask_core_props(z, changed, types, terms, res.found)
    if _RUN.get().collect is not None:
        return res
    _rewrite_zip(src, out, changed)
    if res.pages:
        res.notes.append("Word 的頁碼取自最後一次存檔時的分頁，可能與列印時略有出入。")
    return res


# ------------------------------------------------------------------------------- Excel
def _col_index(ref: str) -> int:
    n = 0
    for ch in re.match(r"[A-Z]+", ref).group():  # type: ignore[union-attr]
        n = n * 26 + ord(ch) - 64
    return n


def _sheet_names(z: zipfile.ZipFile) -> dict[str, str]:
    """Worksheet part path → sheet name."""
    wb = _xml(z.read("xl/workbook.xml"))
    rels = _xml(z.read("xl/_rels/workbook.xml.rels"))
    target = {r.get("Id"): r.get("Target") for r in rels.iter(PKG_REL + "Relationship")}
    out = {}
    for sh in wb.iter(S + "sheet"):
        t = target.get(sh.get(R_NS + "id"), "")
        path = t.lstrip("/") if t.startswith("/") else "xl/" + t
        out[os.path.normpath(path).replace("\\", "/")] = sh.get("name", "")
    return out


def _si_pieces(si) -> _Pieces:
    p = _Pieces()
    for t in si.iter(S + "t"):
        if next(t.iterancestors(S + "rPh"), None) is None:  # phonetic guides repeat the text
            p.add(t)
    return p


def mask_xlsx(src: str, out: str, types: list[str], terms: list[str], progress: Progress | None = None) -> MaskResult:
    res = MaskResult(out)
    changed: dict[str, bytes] = {}
    with zipfile.ZipFile(src) as z:
        names = z.namelist()
        sheets = _sheet_names(z)
        sst_root = _xml(z.read("xl/sharedStrings.xml")) if "xl/sharedStrings.xml" in names else None
        sis = list(sst_root.iterchildren(S + "si")) if sst_root is not None else []
        si_text = ["".join(t.text or "" for t in si.iter(S + "t") if next(t.iterancestors(S + "rPh"), None) is None) for si in sis]
        si_done: dict[int, list[Hit]] = {}  # shared string → hits found in it (masked once, reported per cell)
        si_forced: dict[int, str] = {}
        sst_hit = False

        sheet_parts = [n for n in names if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n)]
        sheet_parts.sort(key=lambda n: int(re.search(r"(\d+)\.xml", n).group(1)))  # type: ignore[union-attr]
        for k, name in enumerate(sheet_parts):
            _check(progress, "mask", 0.1 + 0.7 * k / max(1, len(sheet_parts)))
            sname = sheets.get(name, os.path.basename(name))
            root = _xml(z.read(name))
            hit = False

            def cell_text(c) -> str:
                t = c.get("t")
                if t == "s":
                    v = c.find(S + "v")
                    try:
                        return si_text[int(v.text)] if v is not None else ""
                    except (ValueError, IndexError):
                        return ""
                if t == "inlineStr":
                    return "".join(x.text or "" for x in c.iter(S + "t"))
                v = c.find(S + "v")
                return v.text or "" if v is not None else ""

            # a form sheet has its labels down a column ("姓名 | 王小明"); a list has a header row
            all_rows = list(root.iter(S + "row"))
            firsts = [next(iter(r.iter(S + "c")), None) for r in all_rows[:60]]
            firsts = [c for c in firsts if c is not None and cell_text(c).strip()]
            form_sheet = sum(1 for c in firsts if pii.column_type(cell_text(c), types)) >= max(2, len(firsts) / 2)
            # header row: the first of the top five rows naming a kind of personal data
            col_kind: dict[int, str] = {}
            head_row = None
            for row in [] if form_sheet else all_rows[:5]:
                kinds = {}
                for c in row.iter(S + "c"):
                    kind = pii.column_type(cell_text(c), types)
                    if kind:
                        kinds[_col_index(c.get("r", "A1"))] = kind
                if kinds:
                    col_kind, head_row = kinds, int(row.get("r", "0") or 0)
                    break

            prev_kind: tuple[int, int, str | None] = (0, 0, None)  # (row, column, kind) of the cell before
            for c in root.iter(S + "c"):
                ref = c.get("r", "")
                t = c.get("t")
                row_no = int(re.sub(r"\D", "", ref) or 0)
                col_no = _col_index(ref) if ref else 0
                forced = col_kind.get(col_no) if ref and head_row and row_no > head_row else None
                own_kind = pii.column_type(cell_text(c), types)
                if (forced is None and own_kind is None and prev_kind[2] and prev_kind[0] == row_no
                        and prev_kind[1] == col_no - 1 and row_no != head_row):
                    forced = prev_kind[2]  # a form sheet: "姓名" | 王小明
                prev_kind = (row_no, col_no, own_kind)
                loc = f"{sname}!{ref}"
                if t == "s":
                    v = c.find(S + "v")
                    try:
                        idx = int(v.text) if v is not None else -1
                    except ValueError:
                        idx = -1
                    if not 0 <= idx < len(sis):
                        continue
                    text = si_text[idx]
                    collect = _RUN.get().collect
                    if collect is not None:
                        if text.strip():
                            collect.append(Unit(text, "", loc, "text", forced))
                        continue
                    forced = _forced(forced)
                    if idx not in si_done:
                        hits = _hits(text, types, terms)
                        span = pii.forced_span(forced, text) if forced else None
                        if span:
                            whole = Hit(forced, span[0], span[1], text[span[0] : span[1]])
                            hits = sorted([h for h in hits if h.end <= whole.start or h.start >= whole.end] + [whole], key=lambda h: h.start)
                            si_forced[idx] = forced
                        si_done[idx] = hits
                        if hits:
                            _si_pieces(sis[idx]).mask([(h.start, h.end) for h in hits])
                            sst_hit = True
                    elif forced and idx not in si_forced and pii.forced_span(forced, text) and not si_done[idx]:
                        span = pii.forced_span(forced, text)
                        whole = Hit(forced, span[0], span[1], text[span[0] : span[1]])  # type: ignore[index]
                        si_done[idx] = [whole]
                        si_forced[idx] = forced
                        _si_pieces(sis[idx]).mask([(whole.start, whole.end)])
                        sst_hit = True
                    hits = si_done[idx]
                    for f in _found_from(hits, text, "", loc, "text"):
                        fs = pii.forced_span(f.type, text) if si_forced.get(idx) == f.type else None
                        if fs and f.method == "text" and f.text == text[fs[0] : fs[1]]:
                            f.method = "表格欄位"
                        res.found.append(f)
                elif t == "inlineStr":
                    p = _Pieces()
                    for x in c.iter(S + "t"):
                        p.add(x)
                    f = _apply(p, types, terms, "", loc, "text", forced)
                    if f:
                        res.found.extend(f)
                        hit = True
                else:
                    v = c.find(S + "v")
                    fx = c.find(S + "f")
                    if fx is not None and fx.text:  # string literals inside a formula
                        p = _Pieces()
                        p.add(fx)
                        f = _apply(p, types, terms, "", loc + "（公式）", "formula")
                        if f:
                            res.found.extend(f)
                            hit = True
                    if v is None or not v.text:
                        continue
                    if t in ("str", "e"):  # a formula's text result
                        p = _Pieces()
                        p.add(v)
                        f = _apply(p, types, terms, "", loc, "text", forced)
                        if f:
                            res.found.extend(f)
                            hit = True
                    elif t in (None, "n"):
                        # a number: only a card number (or a custom term) can be told from a number alone
                        if _RUN.get().collect is not None:
                            continue
                        forced = _forced(forced)
                        num = v.text
                        if re.fullmatch(r"\d+(?:\.0+)?", num):
                            num = num.split(".")[0]
                        hits = _hits(num, [x for x in types if x in ("card",)], terms)
                        if forced in ("mobile", "phone", "bank", "nhi", "passport", "id") and len(num) >= 7:
                            hits = [Hit(forced, 0, len(num), num)]
                        if hits:
                            masked = pii.mask_text(num, hits)
                            # numbers cannot hold "*": the cell becomes text
                            for child in list(c):
                                if child.tag in (S + "v", S + "is"):
                                    c.remove(child)
                            c.set("t", "inlineStr")
                            is_ = etree.SubElement(c, S + "is")
                            etree.SubElement(is_, S + "t").text = masked
                            for f in _found_from(hits, num, "", loc, "number"):
                                if forced and f.type == forced:
                                    f.method = "表格欄位"
                                res.found.append(f)
                            hit = True
            # header / footer printed on every page
            for hf in root.iter(S + "oddHeader", S + "oddFooter", S + "evenHeader", S + "evenFooter", S + "firstHeader", S + "firstFooter"):
                p = _Pieces()
                p.add(hf)
                f = _apply(p, types, terms, "", f"{sname} 頁首／頁尾", "text")
                if f:
                    res.found.extend(f)
                    hit = True
            if hit:
                changed[name] = _dump(root)
        if sst_hit and sst_root is not None:
            changed["xl/sharedStrings.xml"] = _dump(sst_root)

        # everything else that keeps text: comments, drawings, charts, pivot caches
        _check(progress, "mask", 0.85)
        for name in names:
            if name in changed or not name.endswith(".xml"):
                continue
            kind = None
            if re.fullmatch(r"xl/comments\d*\.xml", name) or name.startswith("xl/threadedComments/"):
                kind = "註解"
            elif name.startswith("xl/drawings/") and not name.startswith("xl/drawings/_rels"):
                kind = "圖形文字"
            elif name.startswith("xl/charts/"):
                kind = "圖表"
            elif name.startswith("xl/pivotCache/"):
                kind = "樞紐分析快取"
            if kind is None:
                continue
            root = _xml(z.read(name))
            hit = False
            if kind == "樞紐分析快取":
                for el in root.iter():
                    if isinstance(el.tag, str) and el.tag.endswith("}s") and el.get("v"):
                        p = _Pieces()
                        p.add(el, "v")
                        f = _apply(p, types, terms, "", f"{kind}（{os.path.basename(name)}）", "cache")
                        if f:
                            res.found.extend(f)
                            hit = True
            else:
                # one "paragraph" per element holding text runs
                containers: dict[Any, list] = {}
                for t in root.iter():
                    if not isinstance(t.tag, str):
                        continue
                    if t.tag in (S + "t", A + "t", C + "v"):
                        owner = t
                        if t.tag != C + "v":  # a comment's or a text box's runs read as one text
                            owner = next((a for a in t.iterancestors() if a.tag in (S + "text", A + "p")), t)
                        containers.setdefault(owner, []).append(t)
                    elif t.tag.endswith("}text") and t.text and len(t) == 0:  # threaded comment
                        containers.setdefault(t, []).append(t)
                for owner, ts in containers.items():
                    p = _Pieces()
                    for t in ts:
                        p.add(t)
                    f = _apply(p, types, terms, "", f"{kind}（{os.path.basename(name)}）", "text")
                    if f:
                        res.found.extend(f)
                        hit = True
            if hit:
                changed[name] = _dump(root)
        _mask_rels(z, "xl/", changed, types, terms, res.found)
        _mask_core_props(z, changed, types, terms, res.found)
        res.pages = len(sheet_parts)
    if _RUN.get().collect is not None:
        return res
    _rewrite_zip(src, out, changed)
    return res


# ====================================================================================
# PDF
# ====================================================================================
def _char_boxes_from_block(b) -> list[tuple[float, float]]:
    """(left, right) in display pt for every character of a text-layer block."""
    if b.char_x and len(b.char_x) == len(b.text):
        return list(b.char_x)
    spans: list[tuple[float, float]] = []
    runs = [r for r in b.runs if r.text] or []
    if runs and sum(len(r.text) for r in runs) == len(b.text) and all(r.x1 > r.x0 for r in runs):
        for r in runs:
            spans.extend(_spread(r.text, r.x0, r.x1))
        return spans
    return _spread(b.text, b.bounds.x, b.bounds.x + b.bounds.w)


def _spread(text: str, x0: float, x1: float) -> list[tuple[float, float]]:
    weights = [2.0 if pii._wide(c) else 1.0 for c in text] or [1.0]
    total = sum(weights)
    out, x = [], x0
    for w in weights:
        nx = x + (x1 - x0) * w / total
        out.append((x, nx))
        x = nx
    return out


def _line_char_boxes(line, scale: float) -> list[tuple[float, float]]:
    """(left, right) in display pt for every character of an OCR line, from its word boxes."""
    text = line.text
    boxes: list[tuple[float, float] | None] = [None] * len(text)
    cur = 0
    for w in line.words or []:
        wt = w.text
        if not wt:
            continue
        at = text.find(wt, cur)
        if at < 0:
            continue
        for i, (a, b) in enumerate(_spread(wt, w.x / scale, (w.x + w.w) / scale)):
            boxes[at + i] = (a, b)
        cur = at + len(wt)
    if any(b is None for b in boxes):
        whole = _spread(text, line.x / scale, (line.x + line.w) / scale)
        boxes = [b if b is not None else whole[i] for i, b in enumerate(boxes)]
    return boxes  # type: ignore[return-value]


@dataclass
class _Line:
    text: str
    chars: list[tuple[float, float]]
    top: float
    height: float
    method: str


@dataclass
class _Page:
    lines: list[_Line]
    text: str
    owners: list[tuple[int, int] | None]


def _pdf_pages(session, src: str, ocr: str, notes: list[str], progress: Progress | None) -> tuple[int, dict[int, _Page]]:
    """The text of every page with a box for every character; scanned pages through OCR.

    Kept on the session (by path, modification time and OCR setting) so the masking pass
    after a review does not read the scans a second time.
    """
    from .pdfio import PdfDoc
    from .textlayer import build_blocks, read_glyphs

    key = (os.path.abspath(src), os.path.getmtime(src), ocr)
    cache = getattr(session, "_mask_pdf_cache", None)
    if cache is None:
        cache = session._mask_pdf_cache = {}
    if key in cache:
        n, pages, old_notes = cache[key]
        notes.extend(old_notes)
        return n, pages
    my_notes: list[str] = []
    pages: dict[int, _Page] = {}
    doc = PdfDoc(src)
    try:
        n = doc.page_count
        scale = 300 / 72.0
        for page in range(1, n + 1):
            _check(progress, "scan", 0.05 + 0.6 * (page - 1) / n)
            glyphs, stats = read_glyphs(doc, page)
            lines: list[_Line] = []
            if stats.kind == "visible":
                for b in build_blocks(glyphs, page):
                    lines.append(_Line(b.text, _char_boxes_from_block(b), b.bounds.y, b.bounds.h, "text"))
            elif ocr != "off":
                rgb = doc.render(page, scale)
                engine = session._ocr_engine("auto", None, scale)
                engine.dpi = 300.0
                try:
                    ocr_lines = engine.recognize_page(rgb)
                except Exception as ex:  # one bad page must not stop a folder
                    my_notes.append(f"第 {page} 頁無法辨識（{type(ex).__name__}），未遮碼。")
                    continue
                from .scanpage import cjk_punctuation

                for l in ocr_lines:
                    if not l.text.strip():
                        continue
                    t = cjk_punctuation(l.text)
                    if len(t) != len(l.text):
                        t = l.text
                    lines.append(_Line(t, _line_char_boxes(l, scale), l.y / scale, l.h / scale, "ocr"))
            else:
                my_notes.append(f"第 {page} 頁是掃描頁，未啟用 OCR，未檢查。")
                continue
            if not lines:
                continue
            # reading order, joined with line breaks so labels on one line find values on the next
            lines.sort(key=lambda l: (round((l.top + l.height / 2) / max(4.0, l.height * 0.6)), l.chars[0][0] if l.chars else 0))
            text_parts: list[str] = []
            owners: list[tuple[int, int] | None] = []
            for li, l in enumerate(lines):
                if text_parts:
                    text_parts.append("\n")
                    owners.append(None)
                text_parts.append(l.text)
                owners.extend((li, ci) for ci in range(len(l.text)))
            pages[page] = _Page(lines, "".join(text_parts), owners)
    finally:
        doc.close()
    if len(cache) > 50:
        cache.clear()
    cache[key] = (n, pages, my_notes)
    notes.extend(my_notes)
    return n, pages


def mask_pdf(session, src: str, out: str, types: list[str], terms: list[str], ocr: str = "auto",
             progress: Progress | None = None) -> MaskResult:
    """``session`` lends its OCR engine and fonts; its open document is left alone."""
    from .erase import Erase
    from .geometry import Rect
    from .pdfio import PdfDoc
    from .writer import write_edits

    res = MaskResult(out)
    n, pages = _pdf_pages(session, src, ocr, res.notes, progress)
    res.pages = n
    collect = _RUN.get().collect
    if collect is not None:
        for page, pg in pages.items():
            method = "ocr" if any(l.method == "ocr" for l in pg.lines) else "text"
            collect.append(Unit(pg.text, str(page), f"第 {page} 頁", method))
        _scrub_pdf_extras(src, types, terms, res)
        return res

    erases: list[Erase] = []
    expected: dict[int, list[str]] = {}
    for page, pg in pages.items():
        lines, text, owners = pg.lines, pg.text, pg.owners
        hits = _hits(text, types, terms)
        for h in hits:
            per_line: dict[int, list[int]] = {}
            for i in range(h.start, h.end):
                o = owners[i]
                if o is not None and not text[i].isspace():
                    per_line.setdefault(o[0], []).append(o[1])
            method = "ocr" if any(lines[li].method == "ocr" for li in per_line) else "text"
            for li, cis in per_line.items():
                l = lines[li]
                x0 = min(l.chars[c][0] for c in cis)
                x1 = max(l.chars[c][1] for c in cis)
                pad_x = (0.25 if l.method == "ocr" else 0.08) * l.height
                pad_y = 0.08 * l.height
                erases.append(Erase(page, Rect(x0 - pad_x, l.top - pad_y, x1 - x0 + 2 * pad_x, l.height + 2 * pad_y), "color", (0, 0, 0)))
            f = Found(h.type, str(page), f"第 {page} 頁", h.text, pii.context(text, h, hits), method)
            if h.source:
                f.method = h.source
            res.found.append(f)
            expected.setdefault(page, []).append(h.text)

    _check(progress, "write", 0.7)
    if erases:
        doc = PdfDoc(src)
        try:
            report = write_edits(src, [], out, fonts=session.fonts, doc=doc, erases=erases, erase_glyphs=True)
        finally:
            doc.close()
        if report.whole_runs:
            res.notes.append(f"有 {report.whole_runs} 段文字的字型無法逐字定位，已整段移除（黑框外的同段文字也會消失）。")
    else:
        import shutil

        shutil.copyfile(src, out)

    _check(progress, "verify", 0.85)
    _scrub_pdf_extras(out, types, terms, res)
    _verify_pdf(out, expected, erases, res)
    return res


def _squash(s: str) -> str:
    return re.sub(r"\s+", "", pii.fold(s)).lower()


def _page_texts(path: str) -> list[str]:
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(path)
    try:
        out = []
        for i in range(len(pdf)):
            tp = pdf[i].get_textpage()
            out.append(tp.get_text_range())
            tp.close()
        return out
    finally:
        pdf.close()


def _verify_pdf(out: str, expected: dict[int, list[str]], erases, res: MaskResult) -> None:
    """Reads the output back; a masked value still extractable is removed the blunt way."""
    if not expected:
        return
    import pikepdf

    from .pdfio import PdfDoc
    from .redact import redact_page

    def leftovers() -> dict[int, list[str]]:
        texts = _page_texts(out)
        left: dict[int, list[str]] = {}
        for page, vals in expected.items():
            t = _squash(texts[page - 1]) if page - 1 < len(texts) else ""
            for v in vals:
                sv = _squash(v)
                if len(sv) >= 3 and sv in t:
                    left.setdefault(page, []).append(v)
        return left

    left = leftovers()
    if not left:
        return
    doc = PdfDoc(out)
    try:
        geoms = {p: doc.pages[p - 1].geometry for p in left}
    finally:
        doc.close()
    tmp = out + ".tmp"
    with pikepdf.open(out) as pdf:
        for page, _vals in left.items():
            regions = []
            for e in erases:
                if e.page == page:
                    ur = geoms[page].display_rect_to_user(e.rect)
                    regions.append((ur.left, ur.bottom, ur.right, ur.top))
            redact_page(pdf, pdf.pages[page - 1], regions)
        pdf.save(tmp)
    os.replace(tmp, out)
    pages = ", ".join(str(p) for p in sorted(left))
    res.notes.append(f"第 {pages} 頁有個資無法逐字移除，已改為整段移除該行文字。")
    still = leftovers()
    for page, vals in still.items():
        for f in res.found:
            if f.page == str(page) and f.text in vals:
                f.note = "警告：輸出檔仍可擷取到此內容，請人工確認"
    if still:
        res.notes.append("警告：仍有個資可從輸出檔擷取，請人工檢查（見紀錄中的警告列）。")


def _scrub_pdf_extras(path: str, types, terms, res: MaskResult) -> None:
    """Form-field values, annotation texts and document information."""
    import pikepdf

    def masked(s: str, location: str, method: str, page: str = "") -> str | None:
        collect = _RUN.get().collect
        if collect is not None:
            if s.strip():
                collect.append(Unit(s, page, location, method))
            return None
        hits = _hits(s, types, terms)
        if not hits:
            return None
        res.found.extend(_found_from(hits, s, page, location, method))
        return pii.mask_text(s, hits)

    changed = False
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        for pno, page in enumerate(pdf.pages, start=1):
            for annot in page.obj.get("/Annots", []) or []:
                try:
                    for key in ("/Contents", "/V", "/RC", "/TU"):
                        v = annot.get(key)
                        if isinstance(v, pikepdf.String):
                            new = masked(str(v), f"第 {pno} 頁" + ("表單欄位" if key == "/V" else "註解"),
                                         "form" if key == "/V" else "annotation", str(pno))
                            if new is not None:
                                annot[key] = pikepdf.String(new)
                                if key == "/V" and "/AP" in annot:
                                    del annot["/AP"]  # the old appearance still shows the value
                                changed = True
                except Exception:
                    continue
        if "/AcroForm" in pdf.Root and changed:
            pdf.Root.AcroForm.NeedAppearances = True
        info = pdf.docinfo
        for key in list(info.keys()):
            v = info.get(key)
            if isinstance(v, pikepdf.String):
                new = masked(str(v), "文件摘要資訊", "metadata")
                if new is not None:
                    info[key] = pikepdf.String(new)
                    changed = True
                    if "/Metadata" in pdf.Root:
                        del pdf.Root["/Metadata"]  # the XMP copy of the same fields
        if changed:
            pdf.save(path)


# ====================================================================================
def _dispatch(session, src: str, out: str, types, terms, ocr, progress) -> MaskResult:
    ext = os.path.splitext(src)[1].lower()
    try:
        if ext in PDF_EXTS:
            return mask_pdf(session, src, out, types, terms, ocr, progress)
        if ext in WORD_EXTS:
            return mask_docx(src, out, types, terms, progress)
        if ext in EXCEL_EXTS:
            return mask_xlsx(src, out, types, terms, progress)
    except zipfile.BadZipFile as ex:
        raise MaskError(f"檔案損壞或不是 Office 2007 以後的格式：{os.path.basename(src)}") from ex
    raise MaskError(f"不支援的檔案格式：{ext or os.path.basename(src)}")


def mask_file(session, src: str, out: str, types: list[str] | None = None, terms: list[str] | None = None,
              ocr: str = "auto", progress: Progress | None = None, names: dict[str, str] | None = None,
              given_only: bool = False) -> MaskResult:
    """Writes the masked copy. ``names``: the confirmed names (name → source) from a review;
    None detects names on the spot."""
    types = list(pii.DEFAULT_TYPES if types is None else types)
    terms = [t for t in (terms or []) if t.strip()]
    if os.path.abspath(src) == os.path.abspath(out):
        raise MaskError("輸出檔不能與原始檔相同。")
    os.makedirs(os.path.dirname(os.path.abspath(out)) or ".", exist_ok=True)
    token = _RUN.set(_Run(names=dict(names) if names is not None else None, given_only=given_only))
    try:
        return _dispatch(session, src, out, types, terms, ocr, progress)
    finally:
        _RUN.reset(token)


# ====================================================================================
# Review: scan a batch, then count the names everywhere
# ====================================================================================
def _units_store(session) -> dict[str, list[Unit]]:
    store = getattr(session, "_mask_units", None)
    if store is None:
        store = session._mask_units = {}
    return store


def scan_file(session, src: str, types: list[str] | None = None, terms: list[str] | None = None,
              ocr: str = "auto", progress: Progress | None = None) -> dict[str, Any]:
    """Reads ``src`` without writing anything: the name candidates in it, and how many of
    the other kinds of personal data. The text is kept for :func:`count_names`."""
    from . import names as nm

    types = list(pii.DEFAULT_TYPES if types is None else types)
    terms = [t for t in (terms or []) if t.strip()]
    units: list[Unit] = []
    token = _RUN.set(_Run(collect=units))
    try:
        res = _dispatch(session, src, "", types, terms, ocr, progress)
    finally:
        _RUN.reset(token)
    _units_store(session)[os.path.abspath(src)] = units

    cands: dict[str, dict[str, Any]] = {}

    def offer(name: str, source: str, sc: float, level: str) -> None:
        name = re.sub(r"[ \u3000]", "", name) if not re.search(r"[A-Za-z]", name) else name.strip()
        if len(name) < 2:
            return
        old = cands.get(name)
        rank = {"high": 1, "medium": 0}
        if old is None or (rank[level], sc) > (rank[old["level"]], old["score"]):
            cands[name] = {"name": name, "source": source, "score": round(sc, 3), "level": level}

    others: dict[str, int] = {}
    other_types = [t for t in types if t != "name"]
    for u in units:
        if "name" in types:
            for h in nm.find_names(pii.fold(u.text)):
                offer(h.name, h.source, h.score, h.level)
            if u.forced == "name":
                span = pii.forced_span("name", u.text)
                if span:
                    v = u.text[span[0] : span[1]].strip()
                    offer(v, "表格姓名欄", max(nm.score(re.sub(r"\s", "", v)), 0.5), "high")
        for h in pii.find(u.text, other_types, terms):
            others[h.type] = others.get(h.type, 0) + 1
    return {
        "pages": res.pages, "names": sorted(cands.values(), key=lambda c: (c["level"] != "high", -c["score"])),
        "counts": others, "notes": res.notes,
    }


def count_names(session, paths: list[str], names: list[str], contexts: int = 6) -> dict[str, Any]:
    """Where each name appears in the scanned files: counts per file and a few lines of context."""
    from . import names as nm

    store = _units_store(session)
    out: dict[str, Any] = {}
    for name in names:
        entry = {"count": 0, "files": {}, "contexts": []}
        for path in paths:
            units = store.get(os.path.abspath(path))
            if not units:
                continue
            k = 0
            for u in units:
                t = pii.fold(u.text)
                for s, e, _n, _src in nm.find_known(t, {name: ""}):
                    k += 1
                    if len(entry["contexts"]) < contexts:
                        a, b = max(0, s - 18), min(len(t), e + 18)
                        snippet = (("…" if a else "") + u.text[a:s] + "【" + u.text[s:e] + "】" + u.text[e:b] + ("…" if b < len(t) else ""))
                        entry["contexts"].append({"path": path, "page": u.page, "location": u.location,
                                                  "context": re.sub(r"\s+", " ", snippet)})
            if k:
                entry["files"][path] = k
                entry["count"] += k
        out[name] = entry
    return {"names": out}


def forget(session, paths: list[str] | None = None) -> None:
    """Drops the text kept from scans (it is personal data; keep it no longer than the review)."""
    store = _units_store(session)
    if paths is None:
        store.clear()
        getattr(session, "_mask_pdf_cache", {}).clear()
        return
    for p in paths:
        store.pop(os.path.abspath(p), None)
    cache = getattr(session, "_mask_pdf_cache", {})
    for key in [k for k in cache if k[0] in {os.path.abspath(p) for p in paths}]:
        del cache[key]

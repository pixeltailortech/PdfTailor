"""The engine commands of SheetTailor (SHEETTAILOR.md 5.2): tableScan, tableNormalize, tableEdit,
tableVerify, tableChartOptions, tableMerge, tableMaskPreview, tableExport (tableBatch is in
sheet.batch)."""

from __future__ import annotations

import os
import time
from typing import Any

import numpy as np

from .. import imagetext
from ..ocr.base import OcrUnavailable
from ..ocr.tesseract import TesseractOcr
from ..pdfio import PdfDoc, PdfOpenError
from ..service import Cancelled, EngineError, Progress, Session
from . import chart as charts
from . import edit, maskcells, merge, normalize, pdf, scan, textout, verify, xlsxout
from .model import SheetTable


class _Tesseract:
    """Tesseract in the shape the table reader expects (PP-OCR is missing or unusable)."""

    two_models = False

    def __init__(self, engine: TesseractOcr):
        self.engine = engine

    def detect(self, rgb: np.ndarray):
        return [(l.x, l.y, l.x + l.w, l.y + l.h) for l in self.engine.recognize_page(rgb)]

    def read_line(self, rgb: np.ndarray, careful: bool = False) -> tuple[str, float]:
        text, conf = self.engine.recognize_crop(rgb)
        return text, (conf if conf >= 0 else 50.0)


def _engine(session: Session):
    try:
        engine = session._ocr_engine("auto", None, 1.0)
    except OcrUnavailable as ex:
        raise EngineError(str(ex)) from ex
    return _Tesseract(engine) if isinstance(engine, TesseractOcr) else engine


def _roc(value: Any) -> str:
    return "ad" if value == "ad" else "keep"


def _open_pdf(path: str) -> PdfDoc:
    try:
        return PdfDoc(path)
    except PdfOpenError as ex:
        if "密碼" in str(ex):  # PdfDoc words this for the PDF editor
            raise EngineError("這份 PDF 有密碼保護，請先解除密碼再使用。") from ex
        raise


def pdf_info(path: str) -> dict[str, Any]:
    """The pages of a PDF (size in points, as shown), for the page picker."""
    doc = _open_pdf(path)
    try:
        pages = [{"page": i, "width": p.pdfium_size[0], "height": p.pdfium_size[1]}
                 for i, p in enumerate(doc.pages, start=1)]
    finally:
        doc.close()
    return {"pageCount": len(pages), "pages": pages}


def pdf_render(session: Session, path: str, pages: list[Any], dpi: float = 36,
               progress: Progress | None = None) -> dict[str, Any]:
    """Pictures of the asked pages. The file is closed again, so it is never left locked."""
    dpi = min(max(float(dpi), 12.0), 200.0)
    want = [int(p) for p in pages]
    doc = _open_pdf(path)
    try:
        bad = [p for p in want if not 1 <= p <= doc.page_count]
        if bad:
            raise EngineError(f"沒有第 {bad[0]} 頁（這份 PDF 共 {doc.page_count} 頁）。")
        images = []
        for i, p in enumerate(want):
            if progress is not None and progress(f"頁 {p}", i / len(want)) is False:
                raise Cancelled()
            out = session._tmp(f"table-view{p}", ".png")
            width, height = doc.render_png(p, dpi / 72.0, out)
            images.append({"page": p, "path": out, "width": width, "height": height, "dpi": dpi})
    finally:
        doc.close()
    if progress is not None:
        progress("done", 1.0)
    return {"images": images}


def table_scan(session: Session, source: dict[str, Any], quality: str = "auto", roc_date: str = "keep",
               progress: Progress | None = None) -> dict[str, Any]:
    """Finds and reads the tables of a picture file or of one PDF page. Needs no open PDF."""
    from PIL import Image

    def step(stage: str, f: float) -> None:
        if progress is not None and progress(stage, f) is False:
            raise Cancelled()

    t0 = time.time()
    kind, path = str(source.get("kind", "image")), str(source.get("path") or "")
    if not os.path.isfile(path):
        raise EngineError(f"找不到檔案：{path}")
    quality = "max" if quality == "max" else "auto"
    tables: list[SheetTable] = []
    images: list[str] = []
    if kind == "pdf":
        page = int(source.get("page", 1))
        rect = [float(v) for v in source["rect"]] if source.get("rect") else None
        doc = _open_pdf(path)
        try:
            if not 1 <= page <= doc.page_count:
                raise EngineError(f"沒有第 {page} 頁（這份 PDF 共 {doc.page_count} 頁）。")
            try:
                rgb, scale, tables = pdf.page_tables(doc, page, rect, lambda: _engine(session), quality, step)
            except ValueError as ex:
                raise EngineError(str(ex)) from ex
        finally:
            doc.close()
        shown = session._tmp(f"table-page{page}", ".png")
        Image.fromarray(rgb).save(shown, compress_level=1)
        images = [shown]
        for t in tables:
            t.image, t.scale = shown, scale
            t.source = {"kind": "pdf", "path": path, "page": page, **({"rect": rect} if rect else {})}
    elif kind == "image":
        step("load", 0.0)
        try:
            frames = imagetext.load_frames(path)
        except ValueError as ex:
            raise EngineError(str(ex)) from ex
        images = imagetext.display_images(path, frames, lambda i: session._tmp(f"table{i}", ".png"))
        engine = _engine(session)
        for i, rgb in enumerate(frames):
            found = scan.picture_tables(rgb, engine, quality, step, i / len(frames), (i + 1) / len(frames))
            for t in found:
                t.image = images[i]
                t.source = {"kind": "image", "path": path, "page": i + 1}
            tables.extend(found)
    else:
        raise EngineError(f"不支援的來源種類：{kind}")
    for i, t in enumerate(tables, start=1):
        t.id = f"t{i}"
        normalize.normalize(t, _roc(roc_date))
    step("done", 1.0)
    return {"tables": [t.to_json() for t in tables], "image": images[0], "elapsed": round(time.time() - t0, 2)}


def _parse(data: Any) -> SheetTable:
    try:
        return SheetTable.from_json(data)
    except (KeyError, TypeError, ValueError, AttributeError) as ex:
        raise EngineError(f"表格資料格式錯誤：{ex}") from ex


def _load(data: Any, roc_date: str) -> SheetTable:
    table = _parse(data)
    head = 0
    while head < table.rows and table.role(head) == "header":
        head += 1
    table.header_rows = head
    return normalize.normalize(table, _roc(roc_date))


def table_normalize(table: dict[str, Any], roc_date: str = "keep") -> dict[str, Any]:
    """The table again after the user edited cells or changed the role of rows. No OCR."""
    return {"table": _load(table, roc_date).to_json()}


def table_edit(data: Any, op: str, args: dict[str, Any], roc_date: str = "keep") -> dict[str, Any]:
    """The table again after a change of shape (rows, columns, merged cells, row roles). No OCR."""
    table = _parse(data)
    try:
        edit.apply(table, op, args)
    except edit.EditError as ex:
        raise EngineError(str(ex)) from ex
    except (TypeError, ValueError) as ex:
        raise EngineError(f"表格修改的參數不正確：{ex}") from ex
    return {"table": normalize.normalize(table, _roc(roc_date)).to_json()}


def table_merge(tables: Any, drop_repeated_header: bool = True, keep_page_subtotal: bool = True,
                maps: Any = None, roc_date: str = "keep") -> dict[str, Any]:
    """Several tables as one (功能 6). Tables whose columns do not line up come back as conflicts."""
    if not isinstance(tables, list) or not tables:
        raise EngineError("沒有可合併的表格。")
    loaded = [_load(t, "keep") for t in tables]
    try:
        table, conflicts, notes = merge.merge(loaded, bool(drop_repeated_header), bool(keep_page_subtotal), maps)
    except merge.MergeError as ex:
        raise EngineError(str(ex)) from ex
    return {"table": normalize.normalize(table, _roc(roc_date)).to_json(), "conflicts": conflicts, "notes": notes}


def table_verify(table: dict[str, Any]) -> dict[str, Any]:
    """Whether the total rows of a table add up (功能 5)."""
    return verify.verify(_load(table, "keep"))


def table_chart_options(table: dict[str, Any], label_col: Any = None, value_cols: Any = None) -> dict[str, Any]:
    """What a chart of this table could look like, and why not when it cannot (功能 9)."""
    loaded = _load(table, "keep")
    try:
        return charts.options(loaded, None if label_col is None else int(label_col),
                              None if value_cols is None else [int(v) for v in value_cols])
    except (TypeError, ValueError) as ex:
        raise EngineError(f"圖表的參數不正確：{ex}") from ex


def _chart(loaded: list[SheetTable], request: Any) -> dict[str, Any]:
    try:
        index = int(request.get("table", 0))
        if not 0 <= index < len(loaded):
            raise EngineError("圖表指定的表格不存在。")
        return {**charts.choose(loaded[index], request), "table": index}
    except charts.ChartError as ex:
        raise EngineError(f"圖表無法產生：{ex}") from ex
    except (AttributeError, TypeError, ValueError) as ex:
        raise EngineError(f"圖表的參數不正確：{ex}") from ex


def _mask(data: Any) -> "maskcells.Mask | None":
    try:
        return maskcells.request(data)
    except maskcells.MaskError as ex:
        raise EngineError(str(ex)) from ex


def table_mask_preview(table: dict[str, Any], mask: Any, roc_date: str = "keep") -> dict[str, Any]:
    """What an output would mask in a table (功能 8): places and kinds, nothing of the content."""
    masking = _mask(mask)
    if masking is None:
        raise EngineError("沒有指定個資遮碼的設定。")
    loaded = _load(table, roc_date)
    _copy, records = maskcells.apply(loaded, masking)
    cells: dict[tuple[int, int], list[str]] = {}
    other = []
    for place, kind in records:
        if place[0] == "cell":
            cells.setdefault((place[1], place[2]), []).append(kind)
        else:
            other.append(place)
    return {"cells": [{"r": r, "c": c, "types": kinds} for (r, c), kinds in sorted(cells.items())],
            "title": ("title",) in other, "meta": sorted({p[1] for p in other if p[0] == "meta"}),
            "count": maskcells.places(loaded, records)}


def table_export(tables: list[dict[str, Any]], fmt: str, out: str | None = None, roc_date: str = "keep",
                 mask: Any = None, chart: Any = None, mode: Any = None,
                 source_column: Any = False) -> dict[str, Any]:
    if not tables:
        raise EngineError("沒有可輸出的表格。")
    # an option that would be silently ignored is refused: a file believed masked must be masked
    masking = _mask(mask)
    if chart and fmt != "xlsx":
        raise EngineError("只有 xlsx 檔案可以附圖表。")
    if source_column and fmt != "xlsx":
        raise EngineError("只有 xlsx 檔案可以加「來源」欄。")
    if mode not in (None, "", "sheets", "append"):
        raise EngineError(f"不認得的輸出方式：{mode}")
    if fmt not in ("tsv", "csv", "xlsx"):
        raise EngineError("這個版本的引擎還不支援這種輸出格式（目前可用：xlsx、csv、tsv）。")
    loaded = [_load(t, roc_date) for t in tables]
    if mode == "append" and len(loaded) > 1:
        try:
            joined, conflicts, _notes = merge.merge(loaded)
        except merge.MergeError as ex:
            raise EngineError(str(ex)) from ex
        if conflicts:  # nothing is left out of a file without the user knowing
            names = "、".join(c["label"] for c in conflicts)
            raise EngineError(f"欄位對不上，請先在「接續合併」處理：{names}")
        loaded = [normalize.normalize(joined, _roc(roc_date))]
    originals, records = loaded, None
    if masking:  # only the copy that goes out is masked
        done = [maskcells.apply(t, masking) for t in loaded]
        loaded, records = [t for t, _r in done], [r for _t, r in done]

    def counted(result: dict[str, Any]) -> dict[str, Any]:
        if records is not None:
            result["masked"] = sum(maskcells.places(t, r, cells_only=fmt != "xlsx")
                                   for t, r in zip(loaded, records))
        return result

    if fmt == "tsv" and not out:
        return counted({"tsv": textout.tsv(loaded), "html": textout.html(loaded)})
    if not out:
        raise EngineError("沒有指定輸出檔案。")
    try:
        if fmt == "xlsx":
            try:
                picked = _chart(loaded, chart) if chart else None
            except EngineError as ex:
                raise EngineError(f"遮碼後無法附圖表：{ex}" if masking else str(ex)) from ex
            if source_column:  # added after the chart was chosen: it goes last, so columns keep their numbers
                loaded = [merge.with_source_column(t, i) for i, t in enumerate(loaded, start=1)]
                if records is not None:
                    for before, after, found in zip(originals, loaded, records):
                        found += maskcells.source_records(before, after, masking)
            xlsxout.write(loaded, out, picked, masked=records if masking and masking.log else None)
        else:
            text = textout.csv_text(loaded) if fmt == "csv" else textout.tsv(loaded)
            with open(out, "w", encoding="utf-8-sig", newline="") as f:
                f.write(text)
    except OSError as ex:
        raise EngineError(f"無法寫入檔案（可能正被其他程式開啟）：{os.path.basename(out)}（{ex.strerror}）") from ex
    return counted({"out": out})

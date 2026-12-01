"""Tables of a PDF page: from its text layer when it has a visible one, else by OCR."""

from __future__ import annotations

import statistics
from typing import Callable

import cv2
import numpy as np

from ..docstruct import group_rows
from ..pdfio import PdfDoc
from ..textlayer import Glyph, build_blocks, read_glyphs
from . import grid as gridmod
from . import scan
from .cells import join_lines
from .model import SheetTable

TEXT_DPI = 200  # render used to find the rules of a page that has its own text
SCAN_DPI = 250  # render that is read by OCR

Box = tuple[float, float, float, float]


class TextPage:
    """A page as pixels, with its words from the text layer (see scan.Picture)."""

    def __init__(self, rgb: np.ndarray, glyphs: list[Glyph], page: int, scale: float, dx: float, dy: float):
        self.rgb, self.glyphs, self.page, self.scale = rgb, glyphs, page, scale
        self.dx, self.dy = dx, dy  # where the picture starts, in page pixels
        self.boxes: list[Box] = []
        h_px, w_px = rgb.shape[:2]
        for b in build_blocks(glyphs, page):
            r = b.bounds
            pad = 0.2 * r.h * scale  # the grid search expects boxes as generous as the OCR detector's
            box = (r.x * scale - dx - pad, r.y * scale - dy - pad, r.right * scale - dx + pad, r.bottom * scale - dy + pad)
            if 0 <= (box[0] + box[2]) / 2 <= w_px and 0 <= (box[1] + box[3]) / 2 <= h_px:
                self.boxes.append(box)
        heights = [b[3] - b[1] for b in self.boxes]
        self.box_h = float(statistics.median(heights)) if heights else 20.0

    def cell(self, rect: Box) -> tuple[list[str], float]:
        x0, y0 = (rect[0] + self.dx) / self.scale, (rect[1] + self.dy) / self.scale
        x1, y1 = (rect[2] + self.dx) / self.scale, (rect[3] + self.dy) / self.scale
        inside = [g for g in self.glyphs if x0 <= g.box.cx < x1 and y0 <= g.box.cy < y1]
        return [" ".join(b.text for b in row) for row in group_rows(build_blocks(inside, self.page))], 100.0

    def line(self, box: Box) -> tuple[str, float]:
        lines, conf = self.cell(box)
        return join_lines(lines), conf


def _skew(rgb: np.ndarray) -> float:
    """The small angle (degrees) that makes the page's rows level, by the sharpness of its row profile."""
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    f = min(1.0, 1000.0 / max(gray.shape))
    small = cv2.resize(gray, None, fx=f, fy=f, interpolation=cv2.INTER_AREA)
    ink = (cv2.adaptiveThreshold(small, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 25, 15) > 0)
    ink = ink.astype(np.float32)
    h, w = ink.shape
    best, angle = -1.0, 0.0
    for a in np.arange(-3.0, 3.01, 0.1):
        m = cv2.getRotationMatrix2D((w / 2, h / 2), float(a), 1.0)
        profile = cv2.warpAffine(ink, m, (w, h), flags=cv2.INTER_LINEAR).sum(axis=1)
        score = float(np.square(np.diff(profile)).sum())
        if score > best:
            best, angle = score, float(a)
    return angle


def _deskew(rgb: np.ndarray) -> tuple[np.ndarray, np.ndarray | None]:
    """The level page and the matrix that turned it (None when it was level already)."""
    angle = _skew(rgb)
    if abs(angle) < 0.15:
        return rgb, None
    h, w = rgb.shape[:2]
    m = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
    return cv2.warpAffine(rgb, m, (w, h), flags=cv2.INTER_CUBIC, borderValue=(255, 255, 255)), m


def _follow(rect: list[float] | None, turn: np.ndarray | None, scale: float) -> list[float] | None:
    """Where a rectangle drawn on the page as it was shown lies on the levelled page.

    It moves with its centre and keeps its size: drawn around a tilted table, it already has
    room for the level one, and growing it would take in the lines above and below.
    """
    if not rect or turn is None:
        return rect
    x, y, w, h = rect
    cx, cy = turn @ ((x + w / 2) * scale, (y + h / 2) * scale, 1.0)
    return [float(cx) / scale - w / 2, float(cy) / scale - h / 2, w, h]


def _cut(rgb: np.ndarray, rect: list[float] | None, scale: float) -> tuple[np.ndarray, int, int]:
    """The part of the page inside ``rect`` (points, top-left origin) and where it starts."""
    if not rect:
        return rgb, 0, 0
    H, W = rgb.shape[:2]
    x0, y0 = max(0, int(rect[0] * scale)), max(0, int(rect[1] * scale))
    x1, y1 = min(W, int(np.ceil((rect[0] + rect[2]) * scale))), min(H, int(np.ceil((rect[1] + rect[3]) * scale)))
    if x1 - x0 < 20 or y1 - y0 < 20:
        raise ValueError("框選範圍太小，請框住整張表格。")
    return np.ascontiguousarray(rgb[y0:y1, x0:x1]), x0, y0


def page_tables(doc: PdfDoc, page: int, rect: list[float] | None, engine: Callable[[], object], quality: str,
                step: scan.Step) -> tuple[np.ndarray, float, list[SheetTable]]:
    """(picture of the whole page, pixels per point, tables in that picture's pixels).

    ``engine`` is only called for a page that has to be read by OCR.
    """
    step("render", 0.0)
    glyphs, stats = read_glyphs(doc, page)
    if stats.kind == "visible":
        scale = TEXT_DPI / 72.0
        rgb = doc.render(page, scale)
        part, dx, dy = _cut(rgb, rect, scale)
        text = TextPage(part, glyphs, page, scale, dx, dy)
        step("grid", 0.2)
        grids, rejected = gridmod.find_tables(part, text.boxes)
        tables = scan.page_tables(text, grids, rejected, step, 0.3, 1.0)
    else:
        scale = SCAN_DPI / 72.0
        rgb, turn = _deskew(doc.render(page, scale))
        part, dx, dy = _cut(rgb, _follow(rect, turn, scale), scale)
        tables = scan.picture_tables(part, engine(), quality, step, 0.1, 1.0)
    scan.shift(tables, dx, dy)
    return rgb, scale, tables

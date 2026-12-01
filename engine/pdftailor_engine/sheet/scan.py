"""Pictures and PDF pages → tables (SHEETTAILOR.md 5.3).

Both sources end up as a picture of a page plus a way of getting the words in a rectangle
of it: OCR for screenshots and scans, the text layer for a real PDF. Everything after
that — grid, merged cells, borderless tables, title, header, totals — is the same code.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass
from typing import Callable

import numpy as np

from .. import imagetext
from ..docstruct import _cells_from_grid, detect_text_tables, group_rows
from ..geometry import Rect
from ..models import Block, TextStyle
from ..ocr.rapid import is_traditional_page, to_traditional
from ..pii import fold
from ..tables import Grid
from . import grid as gridmod
from .cells import Reader, big5, join_lines, runs
from .model import SheetCell, SheetTable
from .normalize import LOW_CONF, parse
from .structure import Above, analyze, drop_top_rows

Box = tuple[float, float, float, float]
Step = Callable[[str, float], None]  # raises when the caller wants to stop

PRINT_SHARE = 0.8  # height of the print itself relative to the detector's generous box


class Picture:
    """A page as pixels, with its words from OCR."""

    def __init__(self, rgb: np.ndarray, boxes: list[Box], reader: Reader):
        self.rgb = rgb
        self.boxes = boxes
        self.reader = reader
        heights = [b[3] - b[1] for b in boxes]
        self.box_h = float(statistics.median(heights)) if heights else 20.0
        self.th = PRINT_SHARE * self.box_h

    def cell(self, rect: Box) -> tuple[list[str], float]:
        """The lines written in a cell of the table."""
        return self.reader.cell_lines(self.rgb, rect, self.th)

    def line(self, box: Box) -> tuple[str, float]:
        return self.reader.cell(self.rgb, box, PRINT_SHARE * (box[3] - box[1]), inset=0)


def _centre_in(box: Box, area: Box, slack: float = 2.0) -> bool:
    x, y = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    return area[0] - slack <= x <= area[2] + slack and area[1] - slack <= y <= area[3] + slack


def _area(g: Grid) -> Box:
    return (g.xs[0], g.ys[0], g.xs[-1], g.ys[-1])


def _segments(rgb: np.ndarray, box: Box) -> list[Box]:
    """A detector box cut where a wide blank shows it holds two columns' text."""
    H, W = rgb.shape[:2]
    x0, y0 = max(0, int(box[0])), max(0, int(box[1]))
    x1, y1 = min(W, int(np.ceil(box[2]))), min(H, int(np.ceil(box[3])))
    if x1 - x0 < 4 or y1 - y0 < 4:
        return []
    h = y1 - y0
    on = gridmod.ink(rgb[y0:y1, x0:x1]).any(axis=0)
    inked = runs(on)
    if not inked:
        return [box]
    parts = [list(inked[0])]
    for a, b in inked[1:]:
        if a - parts[-1][1] > 1.0 * h:
            parts.append([a, b])
        else:
            parts[-1][1] = b
    if len(parts) == 1:
        return [box]
    pad = 0.15 * h
    return [(x0 + a - pad, box[1], x0 + b + pad, box[3]) for a, b in parts]


# --------------------------------------------------------------------------- ruled tables
def _ruled(page, g: Grid, step: Callable[[], None]) -> SheetTable:
    t = SheetTable(ruled=True, rows=g.rows, cols=g.cols,
                   bounds=[g.xs[0], g.ys[0], g.xs[-1] - g.xs[0], g.ys[-1] - g.ys[0]])
    for r, c, rs, cs in _cells_from_grid(g):
        rect = (g.xs[c], g.ys[r], g.xs[c + cs], g.ys[r + rs])
        step()
        lines, conf = page.cell(rect)
        t.cells.append(SheetCell(r, c, rs, cs, raw=join_lines(lines), conf=conf, lines=lines if len(lines) > 1 else [],
                                 box=[rect[0], rect[1], rect[2] - rect[0], rect[3] - rect[1]]))
    return t


# --------------------------------------------------------------------------- borderless tables
@dataclass
class _Piece:
    box: Box
    text: str
    conf: float


def _borderless(pieces: list[_Piece], need_rows: int) -> list[tuple[SheetTable, list[_Piece]]]:
    """Tables told apart by alignment alone, from the words outside every ruled grid."""
    blocks = []
    for i, p in enumerate(pieces):
        x0, y0, x1, y1 = p.box
        blocks.append(Block(id=i, page=1, text=p.text, bounds=Rect.from_bounds(x0, y0, x1, y1), source="ocr",
                            style=TextStyle(size=PRINT_SHARE * (y1 - y0))))
    rows = group_rows(blocks)
    out = []
    for first, last, table in detect_text_tables(rows):
        mine = [pieces[b.id] for row in rows[first:last + 1] for b in row]
        xs = [table.bounds.x]
        for w in table.col_w:
            xs.append(xs[-1] + w)
        n_rows, n_cols = len(table.row_h), len(table.col_w)
        if n_rows < need_rows or n_cols < 2:
            continue
        # row boundaries half-way between neighbouring rows of print
        tops, bottoms = [], []
        y = table.bounds.y
        for h in table.row_h:
            tops.append(y)
            y += h
            bottoms.append(y)
        grid_rows: list[list[_Piece]] = [[] for _ in range(n_rows)]
        for p in mine:
            cy = (p.box[1] + p.box[3]) / 2
            ri = max((k for k in range(n_rows) if tops[k] <= cy + 0.25 * (p.box[3] - p.box[1])), default=0)
            grid_rows[ri].append(p)
        gap = [max(0.0, tops[k + 1] - max((p.box[3] for p in grid_rows[k]), default=tops[k + 1])) for k in range(n_rows - 1)]
        ys = [table.bounds.y] + [tops[k + 1] - gap[k] / 2 for k in range(n_rows - 1)] + [table.bounds.bottom]
        t = SheetTable(ruled=False, rows=n_rows, cols=n_cols,
                       bounds=[xs[0], ys[0], xs[-1] - xs[0], ys[-1] - ys[0]])
        taken: set[int] = set()
        for cell in sorted(table.cells, key=lambda c: (c.r, c.c)):
            left, right = xs[cell.c], xs[min(n_cols, cell.c + cell.cs)]
            inside = [p for k, p in enumerate(grid_rows[cell.r])
                      if id(p) not in taken and left - 2 <= p.box[0] + 0.5 * min(20, p.box[2] - p.box[0]) < right + 2]
            taken.update(id(p) for p in inside)
            text = ""
            for p in sorted(inside, key=lambda p: (p.box[1], p.box[0])):
                text = imagetext.join_text(text, p.text) if text else p.text
            t.cells.append(SheetCell(cell.r, cell.c, cell.rs, cell.cs, raw=text,
                                     conf=min((p.conf for p in inside), default=100.0),
                                     box=[left, ys[cell.r], right - left, ys[cell.r + 1] - ys[cell.r]]))
        filled = sum(1 for c in t.cells if c.raw)
        if filled >= 0.5 * len(t.cells):
            out.append((t, mine))
    return out


# --------------------------------------------------------------------------- spreadsheet chrome
def _strip_sheet_chrome(t: SheetTable) -> list[SheetTable]:
    """A screenshot of Excel itself: the A B C… and 1 2 3… headings are not the table.

    With them gone, what is separated by empty rows or columns is returned as separate tables.
    A screenshot that leaves out the row numbers loses its row of column letters only.
    """
    if t.rows < 3 or t.cols < 3:
        return [t]
    at = {(c.r, c.c): c for c in t.cells}

    def run(values: list[str], key: Callable[[str], int | None]) -> bool:
        seq = [key(fold(v).strip()) for v in values]
        steps = sum(1 for i, (a, b) in enumerate(zip(seq, seq[1:])) if a is not None and b == a + 1)
        return steps >= max(2, 0.6 * (len(values) - 1))

    def letter(s: str) -> int | None:
        return ord(s) - ord("A") if len(s) == 1 and "A" <= s <= "Z" else None

    if any(c.rs > 1 or c.cs > 1 for c in t.cells):
        _drop_letter_row(t, run, letter)
        return [t]
    letters = run([at[0, c].raw for c in range(1, t.cols)], letter)
    numbers = run([at[r, 0].raw for r in range(1, t.rows)], lambda s: int(s) if s.isdigit() and len(s) < 6 else None)
    if not (letters and numbers):
        _drop_letter_row(t, run, letter)
        return [t]

    def split(rows: list[int], cols: list[int]) -> list[tuple[list[int], list[int]]]:
        def groups(items: list[int], used: Callable[[int], bool]) -> list[list[int]]:
            out: list[list[int]] = [[]]
            for i in items:
                if used(i):
                    out[-1].append(i)
                elif out[-1]:
                    out.append([])
            return [g for g in out if g]

        cg = groups(cols, lambda c: any(at[r, c].raw for r in rows))
        if len(cg) > 1:
            return [part for g in cg for part in split(rows, g)]
        if not cg:
            return []
        rg = groups(rows, lambda r: any(at[r, c].raw for c in cg[0]))
        if len(rg) > 1:
            return [part for g in rg for part in split(g, cg[0])]
        return [(rg[0], cg[0])] if rg else []

    out = []
    for rows, cols in split(list(range(1, t.rows)), list(range(1, t.cols))):
        if len(rows) * len(cols) < 2:
            continue
        part = SheetTable(ruled=t.ruled, rows=len(rows), cols=len(cols))
        for i, r in enumerate(rows):
            for j, c in enumerate(cols):
                old = at[r, c]
                part.cells.append(SheetCell(i, j, raw=old.raw, conf=old.conf, box=old.box, lines=old.lines))
        a, b = at[rows[0], cols[0]].box, at[rows[-1], cols[-1]].box
        part.bounds = [a[0], a[1], b[0] + b[2] - a[0], b[1] + b[3] - a[1]]
        out.append(part)
    return out or [t]


def _drop_letter_row(t: SheetTable, run: Callable, letter: Callable) -> None:
    """``B | C | D | E | F`` over a row of names: the column letters of a spreadsheet.

    Asked for strictly, as nothing else tells them from headings: five columns or more, every
    one a single character, most of them in alphabetical steps, and names right underneath.
    """
    first = sorted((c for c in t.cells if c.r == 0), key=lambda c: c.c)
    if t.cols < 5 or len(first) != t.cols or any(c.rs > 1 or len(fold(c.raw).strip()) > 1 for c in first):
        return
    if not run([c.raw for c in first], letter):
        return
    names = [c.raw for c in t.cells if c.r == 1 and c.raw.strip()]
    if len(names) < 0.6 * t.cols or sum(parse(v).kind != "text" for v in names) > 0.3 * len(names):
        return
    drop_top_rows(t, 1)
    x, y, w, h = t.bounds
    top = min(c.box[1] for c in t.cells if c.r == 0)
    t.bounds = [x, top, w, y + h - top]


# --------------------------------------------------------------------------- lines above a table
def _above_boxes(boxes: list[Box], table: Box, others: list[Box], th: float) -> list[list[Box]]:
    """Detector boxes in the band above a table (and below whatever table precedes it), by line."""
    x0, y0, x1, _y1 = table
    floor = max([o[3] for o in others if o[3] <= y0 + 2 and min(o[2], x1) > max(o[0], x0)], default=0.0)
    near = [b for b in boxes
            if max(floor - 2, y0 - 10 * th) <= b[1] and (b[1] + b[3]) / 2 < y0
            and min(b[2], x1) - max(b[0], x0) > 0.5 * (b[2] - b[0])]
    lines: list[list[Box]] = []
    for b in sorted(near, key=lambda b: (b[1] + b[3]) / 2):
        last = lines[-1] if lines else None
        if last and abs((b[1] + b[3]) / 2 - (last[0][1] + last[0][3]) / 2) < 0.5 * min(b[3] - b[1], last[0][3] - last[0][1]):
            last.append(b)
        else:
            lines.append([b])
    return [sorted(line, key=lambda b: b[0]) for line in lines]


# --------------------------------------------------------------------------- a page
def page_tables(page, grids: list[Grid], rejected: list[Box], step: Step, lo: float, hi: float) -> list[SheetTable]:
    """Every table of a page: ruled ones from ``grids``, borderless ones from the other words."""
    total = sum(len(_cells_from_grid(g)) for g in grids) or 1
    done = 0

    def tick() -> None:
        nonlocal done
        done += 1
        step("ocr", lo + (hi - lo) * 0.85 * min(1.0, done / total))

    ruled: list[SheetTable] = []
    for g in grids:
        for t in _strip_sheet_chrome(_ruled(page, g, tick)):
            if any(c.raw for c in t.cells):
                ruled.append(t)
    areas = [_area(g) for g in grids]
    # a tall frame that is no table is a chart or a picture: its labels are not one either
    frames = [a for a in rejected if a[3] - a[1] >= 4 * page.box_h]
    outside = [b for b in page.boxes
               if not any(_centre_in(b, a) for a in areas) and not any(_centre_in(b, a) for a in frames)]
    read: dict[Box, _Piece] = {}

    def piece(b: Box) -> _Piece:
        if b not in read:
            step("ocr", lo + (hi - lo) * 0.9)
            text, conf = page.line(b)
            read[b] = _Piece(b, text, conf)
        return read[b]

    segments = [s for b in outside for s in _segments(page.rgb, b)]
    pieces = []
    if len(segments) >= 4:
        pieces = [p for p in (piece(s) for s in segments) if p.text]
    loose = _borderless(pieces, 3 if ruled else 2)
    used = [p.box for _t, mine in loose for p in mine]
    tables = ruled + [t for t, _mine in loose]

    spans = [(t.bounds[0], t.bounds[1], t.bounds[0] + t.bounds[2], t.bounds[1] + t.bounds[3]) for t in tables]
    # a heading often sits on a coloured banner, which the grid search rejected as a frame
    free = [b for b in page.boxes if not any(_centre_in(b, a) for a in areas)
            and not any(_centre_in(u, b, 0) for u in used) and not any(_centre_in(b, a) for a in spans)]
    for t, span in zip(tables, spans):
        above = []
        for line in _above_boxes(free, span, [s for s in spans if s != span], page.box_h):
            texts = [piece(b).text for b in line]
            text = " ".join(x for x in texts if x)
            if text:
                above.append(Above(text, line[0][0], min(b[1] for b in line), line[-1][2], max(b[3] for b in line)))
        analyze(t, above, page.box_h)
    tables.sort(key=lambda t: (t.bounds[1], t.bounds[0]))
    return tables


def traditional(tables: list[SheetTable]) -> None:
    """On a traditional-Chinese page a stray simplified character is the model's slip (see ocr.rapid).

    Characters with a known traditional form are put right; others a traditional page would
    not use (鹏 for 鵬) cannot be, so their cell is marked for a look.
    """
    texts = [c.raw for t in tables for c in t.cells] + [t.title for t in tables]
    if not is_traditional_page(texts):
        return
    for t in tables:
        t.title = to_traditional(t.title)
        t.meta = [{"key": to_traditional(m["key"]), "value": to_traditional(m["value"])} for m in t.meta]
        for c in t.cells:
            c.raw = to_traditional(c.raw)
            if not big5(c.raw):
                c.conf = min(c.conf, LOW_CONF - 1)


def shift(tables: list[SheetTable], dx: float, dy: float) -> None:
    """Moves tables read from a cut-out back onto the whole picture."""
    for t in tables:
        t.bounds = [t.bounds[0] + dx, t.bounds[1] + dy, t.bounds[2], t.bounds[3]]
        for c in t.cells:
            c.box = [c.box[0] + dx, c.box[1] + dy, c.box[2], c.box[3]]


def picture_tables(rgb: np.ndarray, engine, quality: str, step: Step, lo: float = 0.0, hi: float = 1.0) -> list[SheetTable]:
    """Tables of a screenshot, a photo-free scan or a rendered scanned page.

    ``engine`` offers ``detect``, ``read_line`` and ``two_models`` (see ocr.rapid).
    """
    step("detect", lo)
    prep = imagetext.prepare(rgb)
    k = 1.0 / prep.scale
    boxes = [((x0 - prep.pad) * k, (y0 - prep.pad) * k, (x1 - prep.pad) * k, (y1 - prep.pad) * k)
             for x0, y0, x1, y1 in engine.detect(prep.rgb)]
    step("grid", lo + (hi - lo) * 0.1)
    grids, rejected = gridmod.find_tables(rgb, boxes)
    page = Picture(rgb, boxes, Reader(engine.read_line, engine.two_models, quality))
    tables = page_tables(page, grids, rejected, step, lo + (hi - lo) * 0.12, hi)
    traditional(tables)
    return tables

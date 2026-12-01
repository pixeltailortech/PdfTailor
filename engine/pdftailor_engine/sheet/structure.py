"""Which rows of a grid are the title, the notes above the table, the header and the totals."""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..pii import fold
from .model import SheetCell, SheetTable
from .normalize import parse, total_role

_LABELS = re.compile(r"(單位|部門|日期|月份|期間|年度|製表|填表|幣別|編號|姓名|職稱)[:：]?")


@dataclass
class Above:
    """A line of text printed above the table."""

    text: str
    x0: float
    y0: float
    x1: float
    y1: float


def _row(table: SheetTable, r: int) -> list[SheetCell]:
    return sorted((c for c in table.cells if c.r == r), key=lambda c: c.c)


def drop_top_rows(table: SheetTable, n: int) -> None:
    kept = []
    for c in table.cells:
        if c.r + c.rs <= n:
            continue
        if c.r < n:
            c.rs -= n - c.r
            c.r = n
        c.r -= n
        kept.append(c)
    table.cells = kept
    table.rows -= n


def _take_title(table: SheetTable) -> None:
    """A first row that is one cell across the whole table is its title."""
    while table.rows > 1 and table.cols > 1:
        filled = [c for c in _row(table, 0) if c.raw.strip()]
        if len(filled) != 1 or filled[0].cs < 0.8 * table.cols or filled[0].rs != 1:
            break
        if table.title:
            break
        table.title = filled[0].raw.strip()
        drop_top_rows(table, 1)


def _summary(texts: list[str]) -> str | None:
    """"total" or "subtotal" when the row sums up others: it starts with that word, or has the
    word beside figures. A column that is merely named Total, among other names, does not count.
    """
    found = [total_role(t) for t in texts]
    if not any(found) or not (found[0] or any(parse(t).kind in ("number", "percent", "lost") for t in texts)):
        return None
    return "total" if "total" in found else "subtotal"


def _looks_like_header(table: SheetTable, r: int) -> bool:
    filled = [c for c in _row(table, r) if c.raw.strip()]
    if len(filled) < 2 or sum(c.cs for c in filled) < 0.6 * table.cols:
        return False
    texts = [fold(c.raw).strip() for c in filled]
    if any(":" in t for t in texts) or _summary(texts):
        return False
    figures = sum(1 for t in texts if parse(t).kind in ("number", "percent", "date", "lost"))
    if figures > 0.3 * len(filled) and not any(c.rs > 1 for c in filled):
        return False
    return True


def _pairs(cells: list[SheetCell]) -> list[dict[str, str]]:
    """``部門：| 行銷一部 | 單位 | 元`` → label and value pairs."""
    texts = [c.raw.strip() for c in cells if c.raw.strip()]
    out: list[dict[str, str]] = []
    i = 0
    while i < len(texts):
        t = texts[i]
        inline = re.fullmatch(r"([^:：]{1,12})[:：]\s*([^:：]+)", t)
        if inline:
            out.append({"key": inline[1].strip(), "value": inline[2].strip()})
        elif (t.endswith((":", "：")) or _LABELS.fullmatch(t)) and i + 1 < len(texts) \
                and not texts[i + 1].endswith((":", "：")):
            out.append({"key": t.rstrip(":： "), "value": texts[i + 1]})
            i += 1
        else:
            out.append({"key": "", "value": t})
        i += 1
    return out


def _meta_like(cells: list[SheetCell]) -> bool:
    texts = [c.raw.strip() for c in cells if c.raw.strip()]
    return not texts or any(":" in fold(t) or _LABELS.fullmatch(t) for t in texts) or len(texts) <= 1


def _find_header(table: SheetTable) -> None:
    """Sets ``header_rows``; rows of notes above the header move to ``meta``."""
    table.header_rows = 0
    for r in range(min(5, max(0, table.rows - 1))):
        if not _looks_like_header(table, r):
            continue
        deepest = max((c.r + c.rs for c in _row(table, r) if c.raw.strip()), default=r + 1)
        if table.rows - deepest < 1 or (table.rows - r < 3):
            return
        # a row of group headings above the header (merged cells, no labels) belongs to it
        start = r
        while start > 0 and not _meta_like(_row(table, start - 1)) and any(c.cs > 1 for c in _row(table, start - 1)):
            start -= 1
        if start > 0 and not all(_meta_like(_row(table, i)) for i in range(start)):
            return
        for i in range(start):
            table.meta.extend(_pairs(_row(table, i)))
        drop_top_rows(table, start)
        table.header_rows = deepest - start
        return


def _above_title(table: SheetTable, above: list[Above], text_h: float) -> None:
    """The heading printed above the grid, and the other lines between it and the table."""
    x, y, w, _h = table.bounds
    near = [a for a in above
            if y - 10 * text_h <= a.y0 and a.y1 <= y + 0.5 * text_h
            and min(a.x1, x + w) - max(a.x0, x) > 0.5 * (a.x1 - a.x0)]
    if not near:
        return
    near.sort(key=lambda a: (a.y0, a.x0))
    if table.title:
        return
    height = lambda a: a.y1 - a.y0  # noqa: E731
    # the closest line set larger than the table's print is its caption — unless it is a
    # bracketed subtitle or a row of form labels, which describe the table rather than name it
    names = [a for a in near if not fold(a.text).lstrip().startswith("(") and ":" not in fold(a.text)] or near
    big = [a for a in names if height(a) >= 1.15 * text_h]
    title = max(big, key=lambda a: a.y1) if big else max(names, key=height)
    table.title = title.text.strip()
    table.meta = [{"key": "", "value": a.text.strip()}
                  for a in near if a.y0 > title.y0 and a.text.strip()] + table.meta


def analyze(table: SheetTable, above: list[Above] | None = None, text_h: float = 20.0) -> SheetTable:
    """Reads the roles of the rows from what was recognised (``raw``)."""
    _take_title(table)
    _find_header(table)
    if above:
        _above_title(table, above, text_h)
    roles = []
    for r in range(table.rows):
        if r < table.header_rows:
            roles.append("header")
            continue
        roles.append(_summary([fold(c.raw).strip() for c in _row(table, r) if c.raw.strip()]) or "data")
    table.row_roles = roles
    return table

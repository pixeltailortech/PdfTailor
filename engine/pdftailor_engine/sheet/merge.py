"""Putting the tables of several pictures or pages together (SHEETTAILOR.md 功能 6).

The first table decides the columns. A header printed again on a following page is left out,
as are "continued" rows; page subtotals stay (marked as subtotals) unless the user wants
them gone. Whenever the columns do not line up, nothing is guessed: the table is reported
back as a conflict and joins only once the user has said which column goes where.
"""

from __future__ import annotations

import os
import re
from dataclasses import replace
from difflib import SequenceMatcher
from typing import Any

from . import edit
from .chart import column_title
from .model import SheetCell, SheetTable
from .normalize import parse

HEADER_ALIKE = 0.85
NEW = "new"  # in a column map: this column is added to the combined table

_CARRY = re.compile(r"(承上頁?|承前頁|接上頁|接前頁|續上頁|續前頁|上頁結轉|轉下頁|接下頁|續下頁|過次頁|續次頁|"
                    r"續上表|接上表|接下表|續表|表續)(合計|小計|金額|餘額|累計)?")
_PAGE_SUM = re.compile(r"本頁(小計|合計|總計|累計|計)|頁小計|分頁(小計|合計)")
_BRACKETS = "()[]【】〔〕「」"
_DASHES = {"", "-", "−", "—", "–"}
_VALUES = ("number", "percent", "date", "lost")


class MergeError(ValueError):
    """The request cannot be carried out; the message is for the user."""


def _plain(text: str) -> str:
    from ..pii import fold

    return re.sub(r"\s+", "", fold(text)).lower()


def label_of(table: SheetTable, number: int = 1) -> str:
    """Where a table came from, in a few words: the label it was given, else file name and page."""
    source = table.source or {}
    if given := str(source.get("label") or "").strip():
        return given
    path = str(source.get("path") or "")
    if not path:
        return f"第 {number} 張"
    name = os.path.basename(path.replace("\\", "/"))
    page = int(source.get("page") or 1)
    return f"{name} p{page}" if source.get("kind") == "pdf" or page > 1 else name


def _covering(table: SheetTable) -> dict[tuple[int, int], SheetCell]:
    return {(r, c): cell for cell in table.cells
            for r in range(cell.r, cell.r + cell.rs) for c in range(cell.c, cell.c + cell.cs)}


def _line(grid: dict, r: int, columns: list[int]) -> str:
    return "|".join(_plain(grid[r, c].source()) if (r, c) in grid else "" for c in columns)


def alike(a: str, b: str) -> bool:
    """Whether two header rows say the same thing, allowing for the odd misread character."""
    if not a.replace("|", "") or not b.replace("|", ""):
        return False
    return SequenceMatcher(None, a, b, autojunk=False).ratio() >= HEADER_ALIKE


def _words(table: SheetTable, r: int) -> list[str]:
    """What the written cells of a row say, figures and dashes left out."""
    out = []
    for cell in table.cells:
        if cell.r == r:
            text = cell.source().strip()
            if text not in _DASHES and parse(text).kind not in _VALUES:
                out.append(_plain(text))
    return out


def is_carried(table: SheetTable, r: int) -> bool:
    """A row that only says the table goes on: 承上頁, 續表, (續), 轉下頁…"""
    words = _words(table, r)
    if not words:
        return False
    alone = sum(1 for c in table.cells if c.r == r and c.source().strip()) == 1
    for word in words:
        inner = word.strip(_BRACKETS)
        if inner == "續" and (inner != word or alone):
            continue
        if not _CARRY.fullmatch(inner):
            return False
    return True


def is_page_sum(table: SheetTable, r: int) -> bool:
    return any(len(w) <= 10 and _PAGE_SUM.search(w) for w in _words(table, r))


def tidy_rows(table: SheetTable, keep_page_subtotal: bool = True) -> int:
    """Leaves out "continued" rows and deals with page subtotals. Returns how many rows went."""
    gone = 0
    for r in range(table.rows - 1, -1, -1):
        if is_carried(table, r) or (not keep_page_subtotal and is_page_sum(table, r)):
            edit.drop_row(table, r)
            gone += 1
        elif is_page_sum(table, r):
            roles = [table.role(i) for i in range(table.rows)]
            roles[r] = "subtotal"
            table.row_roles = roles
    return gone


def _headings(table: SheetTable) -> int:
    n = 0
    while n < table.rows and table.role(n) == "header":
        n += 1
    return n


def titles(table: SheetTable) -> list[str]:
    return [_plain(column_title(table, c)) if _headings(table) else "" for c in range(table.cols)]


def _sample(table: SheetTable, c: int) -> str:
    grid = _covering(table)
    for r in range(table.rows):
        if table.role(r) == "data" and (r, c) in grid and (text := grid[r, c].source().strip()):
            return text.replace("\n", " ")[:30]
    return ""


def describe(table: SheetTable) -> list[dict[str, Any]]:
    """The columns of a table, for the screen where the user says which goes where."""
    return [{"index": c, "title": column_title(table, c) if _headings(table) else f"第 {c + 1} 欄",
             "sample": _sample(table, c)} for c in range(table.cols)]


def _moved(base: list[str], mine: list[str]) -> int:
    """How many columns carry a name the first table has in another place."""
    return sum(1 for i, name in enumerate(mine) if name and name != (base[i] if i < len(base) else "") and name in base)


def column_map(base: SheetTable, width: int, table: SheetTable, given: Any = None) -> tuple[list | None, str]:
    """(where each column of ``table`` goes, "") or (None, why the user has to decide).

    ``width``: the number of columns of the first table; ``base`` may have grown past it.
    """
    if given is not None:
        if not isinstance(given, list) or len(given) != table.cols:
            raise MergeError("欄位對應的欄數和表格不一致。")
        used: set[int] = set()
        out = []
        for target in given:
            if target is None or target == NEW:
                out.append(target)
                continue
            if isinstance(target, bool) or not isinstance(target, int) or not 0 <= target < base.cols:
                raise MergeError("欄位對應指到不存在的欄。")
            if target in used:
                raise MergeError("有兩個欄位對到總表的同一欄。")
            used.add(target)
            out.append(target)
        if all(t is None for t in out):
            raise MergeError("欄位對應裡所有欄位都不匯入。")
        return out, ""
    mine, theirs = titles(table), titles(base)
    if table.cols == base.cols and base.cols != width and all(mine) and mine == theirs:
        return list(range(base.cols)), ""
    if table.cols != width:
        return None, f"欄數不同（{table.cols} 欄，總表 {width} 欄）"
    if _moved(theirs[:width], mine) >= 2:
        return None, "欄位順序和第一張不同"
    return list(range(width)), ""


def suggestion(base: SheetTable, table: SheetTable) -> list[int | None]:
    """Only columns whose names are written exactly alike (and only once) are filled in."""
    mine, theirs = titles(table), titles(base)
    return [theirs.index(n) if n and theirs.count(n) == 1 and mine.count(n) == 1 else None for n in mine]


def repeated_header(base: SheetTable, table: SheetTable, mapping: list) -> int:
    """How many rows at the top of ``table`` are the first table's header printed again."""
    head = _headings(base)
    if not head:
        return 0
    old = {t: c for c, t in enumerate(mapping) if isinstance(t, int)}  # total column -> table column
    columns = sorted(old)
    if not columns:
        return 0
    ours, theirs = _covering(base), _covering(table)
    wanted = [_line(ours, r, columns) for r in range(head)]
    count = 0
    while count < min(head, table.rows):
        line = _line(theirs, count, [old[t] for t in columns])
        if not any(alike(line, w) for w in wanted):
            break
        count += 1
    return count


def _add_column(base: SheetTable, title: str) -> int:
    c = base.cols
    base.cols += 1
    head = _headings(base)
    if head:
        base.cells.append(SheetCell(0, c, head, 1, raw=title, text=title, value=title, kind="text"))
    edit._tidy(base)
    return c


def _own_pages(table: SheetTable, number: int) -> tuple[list[dict[str, Any]], list[int]]:
    if table.pages:
        return [dict(p) for p in table.pages], [table.page_of(r) for r in range(table.rows)]
    page = {"label": label_of(table, number), "image": table.image, "scale": table.scale,
            "bounds": list(table.bounds)}
    return [page], [0] * table.rows


def append(base: SheetTable, table: SheetTable, mapping: list, drop_header: bool, number: int) -> list[str]:
    """Puts the rows of ``table`` under those of ``base``. Returns notes for the user."""
    notes: list[str] = []
    name = label_of(table, number)
    pages, own = _own_pages(table, number)
    table.pages, table.row_pages = pages, own
    headings = [column_title(table, c) if _headings(table) else f"第 {c + 1} 欄" for c in range(table.cols)]
    skip = repeated_header(base, table, mapping) if drop_header else 0
    for _ in range(skip):
        edit.drop_row(table, 0)
    roles = [table.role(r) for r in range(table.rows)]
    if drop_header:
        odd = sum(1 for role in roles if role == "header")
        if odd:  # not the same header: it may be data, so it stays, as data
            roles = ["data" if role == "header" else role for role in roles]
            notes.append(f"{name}：開頭 {odd} 列和第一張的表頭不一樣，已當成資料列保留，請確認。")
    targets = [_add_column(base, headings[c]) if t == NEW else t for c, t in enumerate(mapping)]
    left = [headings[c] for c, t in enumerate(targets) if t is None]
    if left:
        notes.append(f"{name}：沒有匯入的欄位：{'、'.join(left)}。")

    offset, first_page = base.rows, len(base.pages)
    for cell in table.cells:
        to = [targets[c] for c in range(cell.c, min(cell.c + cell.cs, table.cols)) if targets[c] is not None]
        if not to:
            continue
        wide = len(to) if to == list(range(to[0], to[0] + len(to))) else 1
        base.cells.append(replace(cell, r=cell.r + offset, c=to[0], cs=wide, flags=list(cell.flags),
                                  box=list(cell.box), lines=list(cell.lines)))
    base.pages += table.pages
    base.row_pages += [first_page + i if i >= 0 else -1 for i in (table.page_of(r) for r in range(table.rows))]
    base.row_roles = [base.role(r) for r in range(base.rows)] + roles
    base.rows += table.rows
    edit._tidy(base)
    return notes


def start(table: SheetTable, number: int = 1) -> SheetTable:
    """The first table, ready to have others put under it."""
    pages, own = _own_pages(table, number)
    source = {"kind": "merge", "path": str((table.source or {}).get("path") or "")}
    return replace(table, id="m1", source=source, pages=pages, row_pages=own, meta=list(table.meta),
                   row_roles=[table.role(r) for r in range(table.rows)])


def merge(tables: list[SheetTable], drop_header: bool = True, keep_page_subtotal: bool = True,
          maps: Any = None) -> tuple[SheetTable, list[dict[str, Any]], list[str]]:
    """(the combined table, the tables that need a column map, notes). The tables are used up."""
    if not tables:
        raise MergeError("沒有可合併的表格。")
    if maps is not None and not isinstance(maps, list):
        raise MergeError("欄位對應的格式不正確。")
    notes: list[str] = []
    for i, table in enumerate(tables, start=1):
        gone = tidy_rows(table, keep_page_subtotal)
        if gone:
            notes.append(f"{label_of(table, i)}：移除了 {gone} 列接續／本頁小計列。")
    base = start(tables[0])
    width = base.cols
    conflicts: list[dict[str, Any]] = []
    for i, table in enumerate(tables[1:], start=2):
        if not table.rows:
            continue
        given = maps[i - 1] if maps is not None and i - 1 < len(maps) else None
        mapping, why = column_map(base, width, table, given)
        if mapping is None:
            conflicts.append({"index": i - 1, "label": label_of(table, i), "reason": why,
                              "columns": describe(table), "base": describe(base),
                              "suggest": suggestion(base, table)})
            continue
        notes += append(base, table, mapping, drop_header, i)
    if not base.rows:
        raise MergeError("合併後沒有任何資料列。")
    return base, conflicts, notes


def with_source_column(table: SheetTable, number: int = 1) -> SheetTable:
    """The table with one more column saying where each row came from (xlsx, on request)."""
    c = table.cols
    head = _headings(table)
    cells = list(table.cells)
    if head:
        cells.append(SheetCell(0, c, head, 1, raw="來源", text="來源", value="來源", kind="text"))
    for r in range(head, table.rows):
        if table.pages:
            i = table.page_of(r)
            text = str(table.pages[i].get("label") or "") if i >= 0 else ""
        else:
            text = label_of(table, number)
        cells.append(SheetCell(r, c, raw=text, text=text, value=text, kind="text" if text else "empty"))
    columns = [*table.columns, {"index": c, "kind": "text", "decimals": 0, "dateOrder": ""}]
    return replace(table, cols=c + 1, cells=sorted(cells, key=lambda x: (x.r, x.c)), columns=columns)

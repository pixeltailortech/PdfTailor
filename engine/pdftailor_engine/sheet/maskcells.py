"""個資遮碼 for the tables that are written out (SHEETTAILOR.md 功能 8).

What a column holds is judged by its header (:func:`pii.column_type`); in a form ("姓名 |
王小明") by the label to the left; everything else by the content (:func:`pii.find`) and the
user's own list of words. Whatever is found is masked in full. Only the copy that goes out
is masked: the table being edited keeps its values. What is reported back about the masking
is the kind and the place, never what was there.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Any

from .. import pii
from .merge import label_of
from .model import SheetCell, SheetTable

LOG_NAME = "遮碼紀錄"
# written under a personal-data heading, these say there is nothing there
_NOT_VALUES = {"無", "同上", "-", "−", "–", "—", "－", "N/A", "n/a", "NA", "略", "免填", "不詳", "合計", "小計", "總計",
               # words that name a field: a form's next label, standing where a value could
               "職位", "職稱", "職務", "部門", "單位", "日期", "編號", "性別", "備註"}
_SUMS = ("total", "subtotal")
_NAME_BREAKS = re.compile(r"[^\n、，,/／;；]+")
_LINES = re.compile(r"[^\n]+")

# a place in a table: ("title",), ("meta", index) or ("cell", row, column)
Place = tuple
Record = tuple[Place, str]  # where, and the kind of personal data (a key of pii.TYPES)


class MaskError(ValueError):
    """The request cannot be carried out; the message is for the user."""


@dataclass(frozen=True)
class Mask:
    types: tuple[str, ...]
    terms: tuple[str, ...] = ()
    log: bool = False  # xlsx: add a sheet listing kinds and places


def request(data: Any) -> Mask | None:
    """The ``mask`` argument of a command; None when no masking is asked for. A request that
    would mask nothing is refused: a file believed masked must be masked."""
    if data is None or data is False or data == "":
        return None
    if not isinstance(data, dict):
        raise MaskError("個資遮碼的設定格式不正確。")
    types = data.get("types")
    terms = data.get("terms") or []
    if types is None:
        types = pii.DEFAULT_TYPES
    if not isinstance(types, list) or not isinstance(terms, list):
        raise MaskError("個資遮碼的設定格式不正確。")
    unknown = [str(t) for t in types if t not in pii.TYPES]
    if unknown:
        raise MaskError(f"不認得的遮碼類型：{'、'.join(unknown)}")
    words = tuple(dict.fromkeys(str(t).strip() for t in terms if str(t).strip()))
    kinds = tuple(t for t in types if t != "custom")
    if not kinds and not words:
        raise MaskError("請至少選一種遮碼類型，或填入要遮的姓名／關鍵字。")
    return Mask(kinds, words, bool(data.get("log")))


# --------------------------------------------------------------------------- one piece of text
def _find(text: str, mask: Mask) -> list[pii.Hit]:
    """Personal data in a text, also where a line break inside the cell cuts it in two."""
    if not text.strip():
        return []
    hits = pii.find(text, list(mask.types), list(mask.terms))
    if "\n" not in text:
        return hits
    at = [i for i, ch in enumerate(text) if ch != "\n"]
    joined = "".join(text[i] for i in at)
    for h in pii.find(joined, list(mask.types), list(mask.terms)):
        a, b = at[h.start], at[h.end - 1] + 1
        hits.append(pii.Hit(h.type, a, b, text[a:b], h.source))
    return hits


def _forced(kind: str, text: str) -> list[pii.Hit]:
    """What to mask in a cell that its heading or label says is of ``kind``."""
    out = []
    for m in (_NAME_BREAKS if kind == "name" else _LINES).finditer(text):
        part = m.group()
        if part.strip() in _NOT_VALUES or not part.strip():
            continue
        span = pii.forced_span(kind, part)
        if kind == "name":
            # the heading says it is a name: all of it goes, misread or unusual, except a remark
            # in brackets after it ("王大明（業務）")
            whole = len(part) - len(part.lstrip()), len(part.rstrip())
            if span is None or part[span[1]:].strip()[:1] not in ("", "（", "(", "［", "[", "【"):
                span = whole
        elif span is None:  # too short to be a number or an address
            continue
        a, b = m.start() + span[0], m.start() + span[1]
        out.append(pii.Hit(kind, a, b, text[a:b], "表格欄位"))
    return out


def _masked(text: str, mask: Mask, kind: str | None = None) -> tuple[str, list[str]]:
    """The text with personal data masked, and the kinds found (empty: nothing changed)."""
    forced = _forced(kind, text) if kind else []
    hits = forced + [h for h in _find(text, mask)
                     if not any(h.start >= f.start and h.end <= f.end for f in forced)]
    if not hits:
        return text, []
    hits.sort(key=lambda h: h.start)
    return pii.mask_text(text, hits), list(dict.fromkeys(h.type for h in hits))


def plain(text: str, mask: Mask) -> tuple[str, list[str]]:
    """Free text (a file name, a message): only what its content gives away."""
    return _masked(text, mask)


# --------------------------------------------------------------------------- one table
def _covering(table: SheetTable) -> dict[tuple[int, int], SheetCell]:
    return {(r, c): cell for cell in table.cells
            for r in range(cell.r, cell.r + cell.rs) for c in range(cell.c, cell.c + cell.cs)}


def column_kinds(table: SheetTable, mask: Mask) -> dict[tuple[int, int], str]:
    """For each cell, by (row, column): the kind its column heading or its label gives it."""
    types = list(mask.types)
    grid = _covering(table)

    def kind_of(cell: SheetCell | None) -> str | None:
        return None if cell is None else pii.column_type(cell.text.replace("\n", ""), types)

    # a form has its labels down the first column; a list has them across its header
    first = [grid.get((r, 0)) for r in range(table.rows) if table.role(r) != "ignore"]
    labelled = sum(1 for cell in first if kind_of(cell))
    form = table.cols > 1 and bool(labelled) and labelled >= max(2, len(first) / 2)

    columns: dict[int, tuple[int, str]] = {}  # column -> (heading row, kind)
    if not form:
        heads = [r for r in range(table.rows) if table.role(r) == "header"] or list(range(min(3, table.rows - 1)))
        for r in heads:
            for c in range(table.cols):
                if kind := kind_of(grid.get((r, c))):
                    columns[c] = (r, kind)

    out: dict[tuple[int, int], str] = {}
    for cell in table.cells:
        role = table.role(cell.r)
        if kind_of(cell) or (not form and role in ("header", *_SUMS)):
            continue  # a heading or a label itself, or a row that sums others up
        found = None
        under = [columns.get(c) for c in range(cell.c, cell.c + cell.cs)]
        # a note running across columns of different kinds is not a value of any of them
        if all(x is not None and cell.r > x[0] for x in under) and len({x[1] for x in under}) == 1:
            found = under[0][1]
        if found is None and cell.c > 0:
            left = grid.get((cell.r, cell.c - 1))
            if left is not None and left is not cell:
                found = kind_of(left)
        if found:
            out[cell.r, cell.c] = found
    return out


def apply(table: SheetTable, mask: Mask) -> tuple[SheetTable, list[Record]]:
    """A masked copy of the table, and where masking took place. The table itself is untouched."""
    kinds = column_kinds(table, mask)
    records: list[Record] = []
    cells = []
    for cell in table.cells:
        text, found = ("", []) if cell.kind in ("empty", "lost") else _masked(cell.text, mask,
                                                                               kinds.get((cell.r, cell.c)))
        if not found:
            cells.append(replace(cell, flags=list(cell.flags)))
            continue
        # nothing of the original may travel with the copy: not what was read, typed or computed
        cells.append(SheetCell(cell.r, cell.c, cell.rs, cell.cs, raw=text, text=text, value=text, kind="text",
                               conf=cell.conf, flags=[], box=list(cell.box)))
        records += [(("cell", cell.r, cell.c), k) for k in found]

    title, found = _masked(table.title, mask)
    records += [(("title",), k) for k in found]
    meta = []
    for i, item in enumerate(table.meta):
        key, value = str(item.get("key") or ""), str(item.get("value") or "")
        line = f"{key}：{value}" if key else value
        start = len(line) - len(value)
        kind = pii.column_type(key, list(mask.types)) if key else None
        forced = [pii.Hit(h.type, h.start + start, h.end + start, h.text, h.source)
                  for h in (_forced(kind, value) if kind else [])]
        hits = forced + [h for h in _find(line, mask)
                         if not any(h.start >= f.start and h.end <= f.end for f in forced)]
        shown = pii.mask_text(line, hits)
        meta.append({**item, "key": shown[:len(key)], "value": shown[start:]})
        records += [(("meta", i), k) for k in dict.fromkeys(h.type for h in hits)]

    # file names say where rows came from (the 來源 column), and may name a person
    source = dict(table.source or {})
    if source.get("label") or source.get("path"):
        label = label_of(table)
        shown, found = plain(label, mask)
        if found:
            source = {**source, "label": shown}
    pages = []
    for page in table.pages:
        shown, found = plain(str(page.get("label") or ""), mask)
        pages.append({**page, "label": shown} if found else dict(page))
    return replace(table, title=title, meta=meta, cells=cells, source=source, pages=pages), records


def source_records(before: SheetTable, after: SheetTable, mask: Mask) -> list[Record]:
    """For the 来源 column added to a masked table: its cells whose file name was masked.
    ``before`` is the table as it was, ``after`` the masked one with the column added."""
    out: list[Record] = []
    labels: dict[str, list[str]] = {}
    for label in [label_of(before)] + [str(p.get("label") or "") for p in before.pages]:
        shown, found = plain(label, mask)
        if found:
            labels.setdefault(shown, []).extend(found)
    for cell in after.cells:
        if cell.c == after.cols - 1 and cell.text in labels:
            out += [(("cell", cell.r, cell.c), k) for k in dict.fromkeys(labels[cell.text])]
    return out


def places(table: SheetTable, records: list[Record], cells_only: bool = False) -> int:
    """How many places that are written out were masked."""
    shown = {r for r in range(table.rows) if table.role(r) != "ignore"}
    at = {(x.r, x.c): x for x in table.cells}
    seen = set()
    for place, _kind in records:
        if place[0] != "cell":
            if not cells_only:
                seen.add(place)
        else:
            cell = at.get((place[1], place[2]))
            if cell is None or any(r in shown for r in range(cell.r, cell.r + cell.rs)):
                seen.add(place)
    return len(seen)

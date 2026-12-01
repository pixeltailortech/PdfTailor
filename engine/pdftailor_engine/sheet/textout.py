"""Tables as TSV, CSV and the HTML Excel pastes with its merged cells."""

from __future__ import annotations

import csv
import io
from html import escape

from .model import SheetCell, SheetTable
from .normalize import parse

_DATE_FORMAT = r"yyyy\/mm\/dd"


def cell_text(cell: SheetCell) -> str:
    return cell.text


def _guard(cell: SheetCell) -> str:
    """Recognised text must never be taken for a formula when the file is opened in Excel."""
    t = cell_text(cell)
    if cell.kind == "text" and len(t) > 1 and (t[0] in "=@\t\r" or t[0] in "+-" and parse(t).kind == "text"):
        return "'" + t
    return t


def layout(table: SheetTable) -> list[tuple[int, list[SheetCell | None]]]:
    """(source row, one entry per column) for every row that is written out.

    A merged cell appears once, at its top-left (or the first row of it that is written);
    the places it covers are None.
    """
    shown = [r for r in range(table.rows) if table.role(r) != "ignore"]
    grid: dict[int, list[SheetCell | None]] = {r: [None] * table.cols for r in shown}
    for cell in table.cells:
        rows = [r for r in range(cell.r, cell.r + cell.rs) if r in grid]
        if rows and cell.c < table.cols:
            grid[rows[0]][cell.c] = cell
    return [(r, grid[r]) for r in shown]


def _rows(table: SheetTable) -> list[list[str]]:
    return [["" if c is None else _guard(c) for c in cells] for _r, cells in layout(table)]


def _delimited(tables: list[SheetTable], delimiter: str) -> str:
    out = io.StringIO()
    writer = csv.writer(out, delimiter=delimiter, lineterminator="\r\n")
    for i, table in enumerate(tables):
        if i:
            writer.writerow([])
        writer.writerows(_rows(table))
    return out.getvalue()


def tsv(tables: list[SheetTable]) -> str:
    return _delimited(tables, "\t")


def csv_text(tables: list[SheetTable]) -> str:
    return _delimited(tables, ",")


def _excel_format(cell: SheetCell) -> str:
    """The ``mso-number-format`` that makes a pasted cell the type it is."""
    if cell.kind in ("number", "percent"):
        digits = "0" + ("\\." + "0" * cell.decimals if cell.decimals else "")
        return digits + "%" if cell.kind == "percent" else "\\#\\,\\#\\#" + digits
    if cell.kind == "date":
        return _DATE_FORMAT
    return "\\@"  # text: 00123 and long account numbers stay as written


def html(tables: list[SheetTable]) -> str:
    parts = []
    for table in tables:
        shown = {r for r, _cells in layout(table)}
        parts.append('<table border="1" style="border-collapse:collapse">')
        for r, cells in layout(table):
            tag = "th" if table.role(r) == "header" else "td"
            # places inside a merged cell, on this row, get no element of their own
            covered = {c for x in table.cells if x.r <= r < x.r + x.rs for c in range(x.c, x.c + x.cs)}
            parts.append("<tr>")
            for c in range(table.cols):
                cell = cells[c]
                if cell is None:
                    if c not in covered:
                        parts.append(f"<{tag}></{tag}>")
                    continue
                attrs = ""
                if cell.cs > 1:
                    attrs += f' colspan="{cell.cs}"'
                span = sum(1 for k in range(cell.r, cell.r + cell.rs) if k in shown)
                if span > 1:
                    attrs += f' rowspan="{span}"'
                attrs += f" style='mso-number-format:\"{_excel_format(cell)}\"'"
                # a line break stays inside its cell instead of starting a new row
                text = escape(cell_text(cell)).replace("\n", '<br style="mso-data-placement:same-cell;" />')
                parts.append(f"<{tag}{attrs}>{text}</{tag}>")
            parts.append("</tr>")
        parts.append("</table>")
    return "".join(parts)

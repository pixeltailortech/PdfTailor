"""Do the totals of a table add up? (SHEETTAILOR.md 功能 5)

A row whose role is ``total`` or ``subtotal`` is compared, column by column, with the data
rows above it. A figure that is wrong because it was misread shows up here, so nothing is
guessed: a column holding a lost or unreadable figure is reported as "cannot be checked".

Percentages are left alone — the figure under a column of rates is as often an average as a
sum, and calling a correct sheet wrong is worse than saying nothing.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from .model import SheetCell, SheetTable
from .normalize import total_role

_DASHES = {"-", "−", "—", "–", "－"}  # how a sheet writes "nothing"
_DOUBT = {"low", "ambiguous"}


def _figure(cell: SheetCell) -> Decimal | None:
    """The number a cell adds to a sum; None when it cannot be known."""
    if cell.kind == "empty":
        return Decimal(0)
    if cell.kind == "number" and isinstance(cell.value, (int, float)) and not isinstance(cell.value, bool):
        return Decimal(repr(cell.value))
    if cell.kind == "text" and cell.text.strip() in _DASHES:
        return Decimal(0)
    return None


def _shown(value: Decimal, places: int) -> str:
    return f"{value:,.{places}f}"


def _column(table: SheetTable, c: int) -> list[tuple[int, str, SheetCell]]:
    """(row, role, cell) for the cells of one column, top to bottom, ignored and header rows left out."""
    out = []
    for cell in table.cells:
        role = table.role(cell.r)
        if cell.c == c and cell.cs == 1 and role in ("data", "total", "subtotal"):
            out.append((cell.r, role, cell))
    return sorted(out, key=lambda x: x[0])


def _check(table: SheetTable, cell: SheetCell, groups: list[list[SheetCell]]) -> dict[str, Any] | None:
    """One total cell against the ways of adding up what is above it (any one matching is enough).

    ``groups[0]`` is the one the message reports when none does and no other comes closer.
    """
    groups = [g for g in groups if g]
    if not groups:
        return None
    result: dict[str, Any] = {"row": cell.r, "col": cell.c, "sum": None, "total": None, "ok": None,
                              "message": "", "suspects": []}
    total = _figure(cell)
    if total is None:
        result["message"] = ("合計格原圖資料遺失，無法驗算" if cell.kind == "lost"
                             else "合計格不是可辨識的數字，無法驗算")
        result["suspects"] = [[cell.r, cell.c]]
        return result
    tried: list[tuple[Decimal, Decimal, list[SheetCell], int]] = []  # difference, sum, cells, decimals
    unknown: SheetCell | None = None
    for group in groups:
        figures = [_figure(x) for x in group]
        bad = next((x for x, f in zip(group, figures) if f is None), None)
        if bad is not None:
            unknown = unknown or bad
            continue
        added = sum(figures, Decimal(0))
        places = max((x.decimals for x in [cell, *group] if x.kind == "number"), default=0)
        # whole figures must agree exactly; rounded ones may each be off by half a last place
        room = Decimal(5).scaleb(-places - 1) * len(group) if places else Decimal(0)
        diff = abs(added - total)
        tried.append((diff, added, group, places))
        if diff <= room:
            result.update(sum=float(added), total=float(total), ok=True)
            return result
    if not tried:
        what = "原圖資料遺失" if unknown.kind == "lost" else "不是可辨識的數字"
        result["message"] = f"第 {unknown.r + 1} 列{what}，無法驗算"
        result["suspects"] = [[unknown.r, unknown.c]]
        return result
    diff, added, group, places = min(tried, key=lambda t: t[0])
    result.update(sum=float(added), total=float(total), ok=False,
                  message=f"加總 {_shown(added, places)} ≠ 合計 {_shown(total, places)}（差 {_shown(diff, places)}）",
                  suspects=[[x.r, x.c] for x in [*group, cell] if _DOUBT & set(x.flags)])
    return result


def column_checks(table: SheetTable, c: int) -> list[dict[str, Any]]:
    checks = []
    every: list[SheetCell] = []  # all data cells so far
    segment: list[SheetCell] = []  # data cells since the last subtotal or total row
    loose: list[SheetCell] = []  # data cells since the last total that no subtotal covers
    subtotals: list[SheetCell] = []  # subtotals since the last total
    last_total: SheetCell | None = None
    since_total: list[SheetCell] = []  # data cells since the last total
    for _r, role, cell in _column(table, c):
        if role == "data":
            for group in (every, segment, loose, since_total):
                group.append(cell)
            continue
        # an empty total (a unit price, a rate) is not something to check, and "合計" is a label
        wanted = cell.kind != "empty" and not total_role(cell.text)
        if role == "subtotal":
            if wanted:
                if found := _check(table, cell, [segment]):
                    checks.append(found)
                subtotals.append(cell)
                loose = [x for x in loose if x not in segment]
            segment = []
        elif wanted:
            groups = [every]
            if subtotals:
                groups.append([*subtotals, *loose])
            if last_total is not None:
                groups.append([last_total, *since_total])
            if found := _check(table, cell, groups):
                checks.append(found)
            last_total = cell
            segment, loose, subtotals, since_total = [], [], [], []
    return checks


def verify(table: SheetTable) -> dict[str, Any]:
    """Every check, and the line for the status bar. ``table`` has been normalised."""
    checks: list[dict[str, Any]] = []
    matched = wrong = unsure = 0
    for column in table.columns:
        if column.get("kind") != "number":
            continue
        mine = column_checks(table, int(column["index"]))
        if not mine:
            continue
        if any(x["ok"] is False for x in mine):
            wrong += 1
        elif any(x["ok"] is None for x in mine):
            unsure += 1
        else:
            matched += 1
        checks.extend(mine)
    parts = []
    if wrong:
        parts.append(f"✗ {wrong} 欄不符")
    if matched:
        parts.append(f"{'' if wrong else '✓ '}{matched} 欄相符")
    if unsure:
        parts.append(f"{unsure} 欄無法驗算")
    checks.sort(key=lambda x: (x["row"], x["col"]))
    return {"checks": checks, "matched": matched, "wrong": wrong, "unsure": unsure,
            "summary": "驗算 " + "，".join(parts) if parts else ""}
